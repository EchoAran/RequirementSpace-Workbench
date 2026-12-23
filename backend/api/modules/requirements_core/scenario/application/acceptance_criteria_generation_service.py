import asyncio
from uuid import uuid4

from sqlalchemy import func, select

from backend.core.generators.acceptance_criteria_generator import (
    AcceptanceCriteriaGenerator,
    AcceptanceCriteriaGeneratorInput,
)
from backend.core.notifier import get_notifier
from backend.schemas import (
    ActorNode,
    FeatureNode,
    ScenarioNode,
)

from .acceptance_criteria_generation_context import (
    load_acceptance_criteria_generation_context,
)


class AcceptanceCriteriaGenerationService:
    def __init__(self):
        self._acceptance_criteria_generator = AcceptanceCriteriaGenerator()
        self._max_concurrency = 5
        self._generation_semaphores = {
            self._max_concurrency: asyncio.Semaphore(self._max_concurrency),
        }

    async def create_full_draft(
        self,
        project_id: int,
        owner_user_id: int,
        session,
        workspace_id: int,
    ) -> dict:
        return await self._create_draft_for_scenarios(
            project_id=project_id,
            scenario_ids=None,
            generation_mode="full",
            owner_user_id=owner_user_id,
            session=session,
            workspace_id=workspace_id,
        )

    async def create_single_draft(
        self,
        project_id: int,
        scenario_id: int,
        owner_user_id: int,
        session,
        workspace_id: int,
    ) -> dict:
        return await self._create_draft_for_scenarios(
            project_id=project_id,
            scenario_ids=[scenario_id],
            generation_mode="single",
            owner_user_id=owner_user_id,
            session=session,
            workspace_id=workspace_id,
        )

    async def create_batch_draft(
        self,
        project_id: int,
        scenario_ids: list[int],
        owner_user_id: int,
        session,
        workspace_id: int,
    ) -> dict:
        if not scenario_ids:
            raise ValueError("empty_scenarios")

        if len(set(scenario_ids)) != len(scenario_ids):
            raise ValueError("duplicate_scenario_id")

        return await self._create_draft_for_scenarios(
            project_id=project_id,
            scenario_ids=scenario_ids,
            generation_mode="batch",
            owner_user_id=owner_user_id,
            session=session,
            workspace_id=workspace_id,
        )

    async def generate_inline_acceptance_criteria(
        self,
        *,
        scenario_name: str,
        scenario_content: str,
        actor_name: str = "",
        actor_description: str = "",
        feature_name: str = "",
        feature_description: str = "",
        user_requirements: str = "",
        user_feedback: str | None = None,
    ) -> list[str]:
        """直接以结构化场景调用与工作区相同的生成/校验核心，不写业务表。"""
        actor = ActorNode(
            actorId=1,
            actorName=actor_name or "用户",
            actorDescription=actor_description or "",
        )
        feature = FeatureNode(
            featureId=1,
            featureName=feature_name or "功能",
            featureDescription=feature_description or "",
            actorIds=[actor.actorId],
        )
        scenario = ScenarioNode(
            scenarioId=1,
            scenarioName=scenario_name,
            scenarioContent=scenario_content,
            featureId=feature.featureId,
            actorId=actor.actorId,
        )
        raw = await self._generate_acceptance_criteria_for_pair(
            user_requirements=user_requirements,
            actor=actor,
            feature=feature,
            scenarios=[scenario],
            user_feedback=user_feedback,
            semaphore=asyncio.Semaphore(1),
        )
        validated = self._validate_generated_acceptance_criteria(
            raw, {scenario.scenarioId}
        )
        return validated[0]["acceptance_criteria"]

    async def _create_draft_for_scenarios(
        self,
        project_id: int,
        scenario_ids: list[int] | None,
        generation_mode: str,
        owner_user_id: int,
        session,
        workspace_id: int,
    ) -> dict:
        draft_id = uuid4().hex

        draft_payload, response_payload = await self._generate_preview(
            project_id=project_id,
            scenario_ids=scenario_ids,
            generation_mode=generation_mode,
            user_feedback=None,
            session=session,
            workspace_id=workspace_id,
        )

        draft_payload["draft_id"] = draft_id
        response_payload["draft_id"] = draft_id

        from backend.api.modules.decision_workflow.public import GenerativeDraftStore
        await GenerativeDraftStore.save_draft(
            project_id=project_id,
            draft_id=draft_id,
            draft_type="acceptance_criteria",
            payload=draft_payload,
            owner_user_id=owner_user_id,
            session=session,
        )

        return response_payload

    async def regenerate_draft(
        self,
        draft_id: str,
        owner_user_id: int,
        user_feedback: str | None,
        session,
    ) -> dict:
        draft = await self._get_draft(draft_id, owner_user_id, session)

        draft_payload, response_payload = await self._generate_preview(
            project_id=draft["project_id"],
            scenario_ids=draft["scenario_ids"],
            generation_mode=draft.get("generation_mode", "batch"),
            user_feedback=user_feedback,
            session=session,
                                                    workspace_id=draft["workspace_id"],
        )

        draft_payload["draft_id"] = draft_id
        response_payload["draft_id"] = draft_id

        from backend.api.modules.decision_workflow.public import GenerativeDraftStore
        await GenerativeDraftStore.save_draft(
            project_id=draft["project_id"],
            draft_id=draft_id,
            draft_type="acceptance_criteria",
            payload=draft_payload,
            owner_user_id=owner_user_id,
            session=session,
        )

        return response_payload

    async def confirm_draft(
        self,
        draft_id: str,
        owner_user_id: int,
        session,
        workspace_id: int,
    ) -> dict:
        draft = await self._get_draft(draft_id, owner_user_id, session)

        result = await self._persist_acceptance_criteria_generation_draft(
            draft=draft,
            session=session,
            workspace_id=workspace_id,
        )
        changed_targets = [
            ("acceptance_criterion", uid)
            for uid in result.get("ac_logical_uuids", [])
        ]
        await get_notifier().mark_stale(
            project_id=draft["project_id"],
            stages={"what"},
            perception_kinds={"ACCEPTANCE_CRITERION"},
            session=session,
            workspace_id=workspace_id,
            changed_targets=changed_targets,
        )
        result.pop("ac_logical_uuids", None)

        from backend.api.modules.decision_workflow.public import GenerativeDraftStore
        await GenerativeDraftStore.delete_draft(draft_id, owner_user_id, session)

        return result

    async def discard_draft(
        self,
        draft_id: str,
        owner_user_id: int,
    ) -> dict:
        from backend.api.modules.decision_workflow.public import GenerativeDraftStore
        await GenerativeDraftStore.discard_draft_locally(draft_id, owner_user_id)

        return {
            "draft_id": draft_id,
            "message": "draft_discarded",
        }

    async def create_and_persist_for_scenarios(
        self,
        project_id: int,
        scenario_ids: list[int],
        session,
        workspace_id: int,
        *,
        append: bool = False,
    ) -> dict:
        draft_payload, _ = await self._generate_preview(
            project_id=project_id,
            scenario_ids=scenario_ids,
            generation_mode="batch",
            user_feedback=None,
            session=session,
            workspace_id=workspace_id,
            allow_existing_criteria=append,
        )

        result = await self._persist_acceptance_criteria_generation_draft(
            draft=draft_payload,
            session=session,
            workspace_id=workspace_id,
            append=append,
        )
        changed_targets = [
            ("acceptance_criterion", uid)
            for uid in result.get("ac_logical_uuids", [])
        ]
        await get_notifier().mark_stale(
            project_id=project_id,
            stages={"what"},
            perception_kinds={"ACCEPTANCE_CRITERION"},
            session=session,
            workspace_id=workspace_id,
            changed_targets=changed_targets,
        )
        result.pop("ac_logical_uuids", None)

        return result

    async def _get_draft(
        self,
        draft_id: str,
        owner_user_id: int,
        session,
    ) -> dict:
        from backend.api.modules.decision_workflow.public import GenerativeDraftStore
        return await GenerativeDraftStore.get_draft(draft_id, owner_user_id, session)

    async def _generate_preview(
        self,
        project_id: int,
        scenario_ids: list[int] | None,
        generation_mode: str,
        user_feedback: str | None,
        session,
        workspace_id: int,
        *,
        allow_existing_criteria: bool = False,
    ) -> tuple[dict, dict]:
        (
            user_requirements,
            actor_node_map,
            feature_node_map,
            scenario_nodes,
        ) = await self._load_generation_context(
            project_id=project_id,
            scenario_ids=scenario_ids,
            session=session,
            workspace_id=workspace_id,
            allow_existing_criteria=allow_existing_criteria,
        )

        generated_acceptance_criteria = (
            await self._generate_acceptance_criteria_concurrently(
                user_requirements=user_requirements,
                actor_node_map=actor_node_map,
                feature_node_map=feature_node_map,
                scenario_nodes=scenario_nodes,
                user_feedback=user_feedback,
            )
        )

        if not generated_acceptance_criteria:
            raise ValueError("empty_acceptance_criteria")

        scenario_name_map = {
            scenario.scenarioId: scenario.scenarioName
            for scenario in scenario_nodes
        }

        draft_payload = {
            "project_id": project_id,
            "workspace_id": workspace_id,
            "generation_mode": generation_mode,
            "scenario_ids": [
                scenario.scenarioId
                for scenario in scenario_nodes
            ],
            "scenario_acceptance_criteria": generated_acceptance_criteria,
        }

        response_payload = {
            "project_id": await self._project_public_id(session, project_id),
            "scenario_acceptance_criteria": [
                {
                    "scenario_id": item["scenario_id"],
                    "scenario_name": scenario_name_map[item["scenario_id"]],
                    "acceptance_criteria": item["acceptance_criteria"],
                }
                for item in generated_acceptance_criteria
            ],
        }

        return draft_payload, response_payload

    @staticmethod
    async def _load_generation_context(
        project_id: int,
        scenario_ids: list[int] | None,
        session,
        workspace_id: int,
        *,
        allow_existing_criteria: bool = False,
    ) -> tuple[
        str,
        dict[int, ActorNode],
        dict[int, FeatureNode],
        list[ScenarioNode],
    ]:
        return await load_acceptance_criteria_generation_context(
            project_id,
            scenario_ids,
            session,
            workspace_id=workspace_id,
            allow_existing_criteria=allow_existing_criteria,
        )

    @staticmethod
    def _group_scenarios_by_pair(
        scenario_nodes: list[ScenarioNode],
    ) -> dict[tuple[int, int], list[ScenarioNode]]:
        scenarios_by_pair = {}
        for scenario in scenario_nodes:
            scenarios_by_pair.setdefault(
                (scenario.featureId, scenario.actorId),
                [],
            ).append(scenario)
        return scenarios_by_pair

    async def _generate_acceptance_criteria_for_pair(
        self,
        *,
        user_requirements: str,
        actor: ActorNode,
        feature: FeatureNode,
        scenarios: list[ScenarioNode],
        user_feedback: str | None,
        semaphore: asyncio.Semaphore,
    ) -> list[dict]:
        async with semaphore:
            raw = await self._acceptance_criteria_generator.generate(
                AcceptanceCriteriaGeneratorInput(
                    user_requirements=user_requirements,
                    actor=actor,
                    feature=feature,
                    scenarios=scenarios,
                    user_feedback=user_feedback,
                )
            )
        if not isinstance(raw, dict):
            raise ValueError("invalid_acceptance_criteria_payload")
        items = raw.get("scenario_acceptance_criteria", [])
        if not isinstance(items, list):
            raise ValueError("invalid_acceptance_criteria_payload")
        return items

    async def _generate_acceptance_criteria_concurrently(
        self,
        user_requirements: str,
        actor_node_map: dict[int, ActorNode],
        feature_node_map: dict[int, FeatureNode],
        scenario_nodes: list[ScenarioNode],
        user_feedback: str | None = None,
        max_concurrency: int | None = None,
        semaphore: asyncio.Semaphore | None = None,
    ) -> list[dict]:
        concurrency = max_concurrency or self._max_concurrency
        if semaphore is None:
            semaphore = self._generation_semaphores.setdefault(
                concurrency,
                asyncio.Semaphore(concurrency),
            )

        scenarios_by_pair = self._group_scenarios_by_pair(scenario_nodes)
        target_scenario_id_set = {
            scenario.scenarioId
            for scenario in scenario_nodes
        }

        nested_results = await asyncio.gather(
            *[
                self._generate_acceptance_criteria_for_pair(
                    user_requirements=user_requirements,
                    actor=actor_node_map[actor_id],
                    feature=feature_node_map[feature_id],
                    scenarios=scenarios,
                    user_feedback=user_feedback,
                    semaphore=semaphore,
                )
                for (
                    feature_id,
                    actor_id,
                ), scenarios in scenarios_by_pair.items()
            ]
        )

        generated_acceptance_criteria = []

        for result in nested_results:
            generated_acceptance_criteria.extend(result)

        return self._validate_generated_acceptance_criteria(
            generated_acceptance_criteria,
            target_scenario_id_set,
        )

    @staticmethod
    def _validate_generated_acceptance_criteria(
        raw_items: list[dict],
        target_scenario_id_set: set[int],
    ) -> list[dict]:
        if not isinstance(raw_items, list):
            raise ValueError("invalid_acceptance_criteria_payload")

        if not raw_items:
            raise ValueError("empty_acceptance_criteria")

        scenario_ids = []

        for item in raw_items:
            if not isinstance(item, dict):
                raise ValueError("invalid_acceptance_criteria_payload")

            try:
                scenario_ids.append(int(item.get("scenario_id")))
            except (TypeError, ValueError):
                raise ValueError("invalid_scenario_reference")

        if len(set(scenario_ids)) != len(scenario_ids):
            raise ValueError("duplicate_scenario_id")

        if set(scenario_ids) != target_scenario_id_set:
            raise ValueError("invalid_scenario_reference")

        normalized_items = []

        for item in raw_items:
            scenario_id = int(item.get("scenario_id"))

            if scenario_id not in target_scenario_id_set:
                raise ValueError("invalid_scenario_reference")

            raw_criteria = item.get("acceptance_criteria", [])

            if not isinstance(raw_criteria, list) or not raw_criteria:
                raise ValueError("empty_acceptance_criteria")

            acceptance_criteria = []

            for criterion in raw_criteria:
                if not isinstance(criterion, str):
                    raise ValueError("invalid_acceptance_criteria_payload")

                criterion = criterion.strip()

                if not criterion:
                    raise ValueError("invalid_acceptance_criteria_payload")

                acceptance_criteria.append(criterion)

            normalized_items.append(
                {
                    "scenario_id": scenario_id,
                    "acceptance_criteria": acceptance_criteria,
                }
            )

        return normalized_items

    @staticmethod
    async def _persist_acceptance_criteria_generation_draft(
        draft: dict,
        session,
        workspace_id: int,
        *,
        append: bool = False,
    ) -> dict:
        from backend.api.modules.requirements_core.application.operations import (
            apply_requirement_operations,
        )
        from backend.database.model import ScenarioAcceptanceCriterionModel, ScenarioModel

        project_id = draft["project_id"]
        scenario_ids = draft["scenario_ids"]

        stmt = (
            select(ScenarioAcceptanceCriterionModel.id)
            .join(ScenarioModel, ScenarioModel.id == ScenarioAcceptanceCriterionModel.scenario_id)
            .where(
                ScenarioAcceptanceCriterionModel.scenario_id.in_(scenario_ids),
                ScenarioModel.workspace_id == workspace_id,
            )
        )
        existing_positions: dict[int, int] = {}
        if append:
            # 场景确认可显式追加生成验收标准：同场景已有标准时从最大位置之后续排。
            rows = await session.execute(
                select(
                    ScenarioAcceptanceCriterionModel.scenario_id,
                    func.max(ScenarioAcceptanceCriterionModel.position),
                )
                .join(
                    ScenarioModel,
                    ScenarioModel.id == ScenarioAcceptanceCriterionModel.scenario_id,
                )
                .where(
                    ScenarioAcceptanceCriterionModel.scenario_id.in_(scenario_ids),
                    ScenarioModel.workspace_id == workspace_id,
                )
                .group_by(ScenarioAcceptanceCriterionModel.scenario_id)
            )
            existing_positions = {
                int(scenario_id): int(top or 0) for scenario_id, top in rows.all()
            }
        elif (await session.execute(stmt)).first() is not None:
            raise ValueError("acceptance_criteria_already_exist")

        scenario_uuids = dict(
            (
                await session.execute(
                    select(ScenarioModel.id, ScenarioModel.logical_uuid).where(
                        ScenarioModel.id.in_(scenario_ids),
                        ScenarioModel.workspace_id == workspace_id,
                    )
                )
            ).all()
        )
        missing = set(scenario_ids) - set(scenario_uuids)
        if missing:
            raise ValueError("scenario_not_found")

        operations: list[dict] = []
        for item in draft["scenario_acceptance_criteria"]:
            start_position = existing_positions.get(item["scenario_id"], 0) + 1
            for position, criterion in enumerate(
                item["acceptance_criteria"], start=start_position
            ):
                operations.append(
                    {
                        "op": "create",
                        "kind": "acceptance_criterion",
                        "fields": {
                            "content": criterion,
                            "position": position,
                            "scenario": {
                                "kind": "scenario",
                                "logical_uuid": scenario_uuids[item["scenario_id"]],
                            },
                        },
                    }
                )

        outcome = await apply_requirement_operations(
            session,
            project_id=project_id,
            workspace_id=workspace_id,
            operations=operations,
            confirmation_status="ai_assumption",
        )

        return {
            # 对外结果使用项目 public_id：草稿载荷保存的是写库用的主键。
            "project_id": await AcceptanceCriteriaGenerationService._project_public_id(
                session, project_id
            ),
            "acceptance_criterion_count": len(operations),
            "ac_logical_uuids": [
                item["logical_uuid"] for item in outcome.affected
            ],
            "message": "acceptance_criteria_created",
        }

    @staticmethod
    async def _project_public_id(session, project_id: int) -> str:
        from backend.database.model import ProjectModel

        public_id = await session.scalar(
            select(ProjectModel.public_id).where(ProjectModel.id == project_id)
        )
        if public_id is None:
            raise ValueError("project_not_found")
        return str(public_id)
