import asyncio
import re
from dataclasses import dataclass
from uuid import uuid4

from sqlalchemy import delete, insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.modules.project_lifecycle.ports import ActorFeaturePreviewGeneratorPort
from backend.core.generators.actors_generator import (
    ActorsGenerator,
    ActorsGeneratorInput,
)
from backend.core.generators.blank_project_generator import (
    BlankProjectGenerator,
    BlankProjectGeneratorInput,
)
from backend.core.generators.features_generator import (
    FeaturesGenerator,
    FeaturesGeneratorInput,
)
from backend.application.errors import ApplicationError
from backend.database.model import ConfirmationStatus
from backend.schemas import ActorNode

_feature_number_pattern = re.compile(r"^F\d{3}(?:-\d{3})*$")


@dataclass(frozen=True)
class ProjectCreationDraftAccess:
    project_id: int | None
    owner_user_id: int


def _get_parent_feature_number(feature_number: str) -> str | None:
    if "-" not in feature_number:
        return None
    return feature_number.rsplit("-", 1)[0]

def _get_feature_position(feature_number: str) -> int:
    return int(feature_number.rsplit("-", 1)[-1].replace("F", ""))

def _validate_feature_tree_by_number(features: list[dict]) -> None:
    if len(features) == 0:
        raise ValueError("empty_features")
    feature_numbers = [feature["feature_number"] for feature in features]
    feature_number_set = set(feature_numbers)
    if len(feature_number_set) != len(feature_numbers):
        raise ValueError("duplicate_feature_number")
    root_numbers = []
    for feature_number in feature_numbers:
        if _feature_number_pattern.match(feature_number) is None:
            raise ValueError("invalid_feature_number_format")
        parent_number = _get_parent_feature_number(feature_number)
        if parent_number is None:
            root_numbers.append(feature_number)
            continue
        if parent_number not in feature_number_set:
            raise ValueError("missing_parent_feature")
    if len(root_numbers) != 1:
        raise ValueError("invalid_root_feature_count")


class LocalActorFeaturePreviewGenerator(ActorFeaturePreviewGeneratorPort):
    def __init__(self):
        self._actors_generator = ActorsGenerator()
        self._features_generator = FeaturesGenerator()

    async def generate_actor_and_feature_previews(
        self,
        user_requirements: str,
        user_feedback: str | None,
        knowledge_context: str | None = None,
    ) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
        actors_raw = await self._actors_generator.generate(
            ActorsGeneratorInput(
                user_requirements=user_requirements,
                user_feedback=user_feedback,
                knowledge_context=knowledge_context,
            )
        )
        actor_previews_for_draft, actor_nodes = self._build_actor_previews(
            actors_raw["actors"]
        )

        features_raw = await self._features_generator.generate(
            FeaturesGeneratorInput(
                user_requirements=user_requirements,
                actors=actor_nodes,
                user_feedback=user_feedback,
                knowledge_context=knowledge_context,
            )
        )
        feature_previews_for_draft = self._build_feature_previews(
            features_raw["features"],
            actor_previews_for_draft,
        )
        actor_previews_for_response = self._build_actor_response_previews(
            actor_previews_for_draft
        )
        feature_previews_for_response = self._build_feature_response_previews(
            feature_previews_for_draft,
            actor_previews_for_draft,
        )
        return (
            actor_previews_for_draft,
            actor_previews_for_response,
            feature_previews_for_draft,
            feature_previews_for_response,
        )

    @staticmethod
    def _build_actor_previews(
        raw_actors: list[dict],
    ) -> tuple[list[dict], list[ActorNode]]:
        draft_previews = []
        actor_nodes = []
        for index, raw_actor in enumerate(raw_actors, start=1):
            actor_number = f"A{index:03d}"
            draft_previews.append(
                {
                    "actor_number": actor_number,
                    "actor_name": raw_actor["actor_name"],
                    "actor_description": raw_actor["actor_description"],
                }
            )
            actor_nodes.append(
                ActorNode(
                    actorId=index,
                    actorName=raw_actor["actor_name"],
                    actorDescription=raw_actor["actor_description"],
                )
            )
        return draft_previews, actor_nodes

    @staticmethod
    def _build_feature_previews(
        raw_features: list[dict],
        actor_previews: list[dict],
    ) -> list[dict]:
        _validate_feature_tree_by_number(raw_features)
        id_to_actor_number = {
            index: actor["actor_number"]
            for index, actor in enumerate(actor_previews, start=1)
        }
        return [
            {
                "feature_number": feature["feature_number"],
                "feature_name": feature["feature_name"],
                "feature_description": feature["feature_description"],
                "actor_numbers": [
                    id_to_actor_number[actor_id]
                    for actor_id in feature.get("actor_ids", [])
                ],
            }
            for feature in raw_features
        ]

    @staticmethod
    def _build_actor_response_previews(
        actor_previews: list[dict],
    ) -> list[dict]:
        return [
            {
                "actor_name": actor["actor_name"],
                "actor_description": actor["actor_description"],
            }
            for actor in actor_previews
        ]

    @staticmethod
    def _build_feature_response_previews(
        feature_previews: list[dict],
        actor_previews: list[dict],
    ) -> list[dict]:
        actor_number_to_name = {
            actor["actor_number"]: actor["actor_name"]
            for actor in actor_previews
        }
        return [
            {
                "feature_number": feature["feature_number"],
                "feature_name": feature["feature_name"],
                "feature_description": feature["feature_description"],
                "actor_names": [
                    actor_number_to_name[actor_number]
                    for actor_number in feature.get("actor_numbers", [])
                ],
            }
            for feature in feature_previews
        ]


class ProjectCreationService:
    def __init__(self, preview_generator: ActorFeaturePreviewGeneratorPort = None):
        self._preview_generator = preview_generator or LocalActorFeaturePreviewGenerator()
        self._blank_project_generator = BlankProjectGenerator()

    async def create_draft(
            self,
            user_requirements: str,
            owner_user_id: int,
            session,
            project_name: str | None = None,
            project_description: str | None = None,
            knowledge_workspace_id: str | None = None,
    ) -> dict:
        draft_id = uuid4().hex

        # 1. Retrieve knowledge base context if workspace is active and belongs to user
        knowledge_context = None
        from backend.core.config import KNOWLEDGE_BASE_ENABLED
        if knowledge_workspace_id and KNOWLEDGE_BASE_ENABLED:
            from backend.application.errors import ApplicationError
            from sqlalchemy import select

            from backend.database.model import KnowledgeWorkspaceModel

            ws_res = await session.execute(
                select(KnowledgeWorkspaceModel).where(KnowledgeWorkspaceModel.public_id == knowledge_workspace_id)
            )
            ws = ws_res.scalar_one_or_none()
            if not ws:
                raise ApplicationError("workspace_not_found", 404)
            if ws.owner_user_id != owner_user_id:
                raise ApplicationError("forbidden", 403)
            if ws.status != "active":
                raise ApplicationError("workspace_inactive", 400)

            # Construct combined query for context retrieval
            query_parts = [user_requirements]
            if project_name:
                query_parts.append(project_name)
            if project_description:
                query_parts.append(project_description)
            query_parts.append("生成项目名称、项目描述、参与者、功能树、业务边界")
            combined_query = " ".join(query_parts)

            from backend.services.knowledge.context_builder import KnowledgeContextBuilder
            knowledge_context = await KnowledgeContextBuilder.build(
                workspace_id=ws.id,
                purpose="project_creation",
                query=combined_query,
                token_budget=4000,
                session=session
            )

        draft_payload, response_payload = await self._generate_preview(
            user_requirements=user_requirements,
            project_name=project_name,
            project_description=project_description,
            user_feedback=None,
            knowledge_context=knowledge_context,
        )

        draft_payload["draft_id"] = draft_id
        draft_payload["knowledge_workspace_id"] = knowledge_workspace_id
        response_payload["draft_id"] = draft_id

        from backend.api.modules.decision_workflow.public import GenerativeDraftStore
        await GenerativeDraftStore.save_draft(
            project_id=None,
            draft_id=draft_id,
            draft_type="project_creation",
            payload=draft_payload,
            owner_user_id=owner_user_id,
            session=session,
        )

        return response_payload

    async def resolve_draft_access_for_user(
        self,
        draft_id: str,
        *,
        user_id: int,
        session,
        delegation=None,
    ) -> ProjectCreationDraftAccess:
        """Authorize draft ownership/project editor access."""
        from sqlalchemy import select

        from backend.api.modules.decision_workflow.public import GenerativeDraftStore
        from backend.application.access import (
            ensure_project_role,
            require_project_member,
        )
        from backend.database.model import ProjectModel

        record = await GenerativeDraftStore.get_record(draft_id, session)
        if record is None:
            raise ApplicationError("draft_not_found", 404)
        project_id = None
        if record.project_id is not None:
            project_public_id = await session.scalar(
                select(ProjectModel.public_id).where(
                    ProjectModel.id == record.project_id
                )
            )
            if project_public_id is None:
                raise ApplicationError("draft_not_found", 404)
            if delegation is None:
                access = await require_project_member(
                    session, project_public_id, user_id
                )
            else:
                access = await require_project_member(
                    session,
                    project_public_id,
                    user_id,
                    delegation=delegation,
                )
            ensure_project_role(access, ["editor"])
            project_id = record.project_id
        elif record.owner_user_id != user_id:
            raise ApplicationError("draft_not_found", 404)
        return ProjectCreationDraftAccess(
            project_id=project_id,
            owner_user_id=record.owner_user_id,
        )

    async def regenerate_draft_for_user(
        self,
        draft_id: str,
        *,
        user_id: int,
        user_feedback: str | None,
        session,
        delegation=None,
    ) -> dict:
        access = await self.resolve_draft_access_for_user(
            draft_id,
            user_id=user_id,
            session=session,
            delegation=delegation,
        )
        return await self.regenerate_draft(
            draft_id=draft_id,
            owner_user_id=access.owner_user_id,
            user_feedback=user_feedback,
            session=session,
        )

    async def regenerate_draft(
            self,
            draft_id: str,
            owner_user_id: int,
            user_feedback: str | None,
            session,
    ) -> dict:
        from backend.api.modules.project_lifecycle.application.creation_claim import (
            require_open_draft,
        )

        await require_open_draft(session, draft_id, owner_user_id)
        draft = await self._get_draft(draft_id, owner_user_id, session)
        knowledge_workspace_id = draft.get("knowledge_workspace_id")

        # Re-build knowledge context if workspace is active
        knowledge_context = None
        if knowledge_workspace_id:
            from sqlalchemy import select

            from backend.database.model import KnowledgeWorkspaceModel
            ws_res = await session.execute(
                select(KnowledgeWorkspaceModel).where(KnowledgeWorkspaceModel.public_id == knowledge_workspace_id)
            )
            ws = ws_res.scalar_one_or_none()
            if ws and ws.status == "active":
                query_parts = [draft["user_requirements"]]
                if user_feedback:
                    query_parts.append(user_feedback)
                query_parts.append("生成项目名称、项目描述、参与者、功能树、业务边界")
                combined_query = " ".join(query_parts)

                from backend.services.knowledge.context_builder import KnowledgeContextBuilder
                knowledge_context = await KnowledgeContextBuilder.build(
                    workspace_id=ws.id,
                    purpose="project_creation",
                    query=combined_query,
                    token_budget=4000,
                    session=session
                )

        draft_payload, response_payload = await self._generate_preview(
            user_requirements=draft["user_requirements"],
            project_name=(
                draft["project_preview"]["project_name"]
                if draft.get("project_name_provided")
                else None
            ),
            project_description=(
                draft["project_preview"]["project_description"]
                if draft.get("project_description_provided")
                else None
            ),
            user_feedback=user_feedback,
            knowledge_context=knowledge_context,
        )

        draft_payload["draft_id"] = draft_id
        draft_payload["knowledge_workspace_id"] = knowledge_workspace_id
        response_payload["draft_id"] = draft_id

        from backend.api.modules.decision_workflow.public import GenerativeDraftStore
        await GenerativeDraftStore.save_draft(
            project_id=None,
            draft_id=draft_id,
            draft_type="project_creation",
            payload=draft_payload,
            owner_user_id=owner_user_id,
            session=session,
        )

        return response_payload

    async def confirm_draft(
        self,
        draft_id: str,
        session,
    ) -> dict:
        """接受创建前草稿：初始化项目并把生成内容写入新的可编辑分支。

        草稿解析由原子认领约束：同一草稿最多落地一组资源，等价请求收敛到同一结果；
        终态保留在草稿行上，重复确认可判定，不再删除草稿。
        """
        from backend.api.modules.project_lifecycle.application.creation_claim import (
            RESOLUTION_ACCEPTED,
            claim_creation_draft,
            creation_resolution_hook,
            load_draft_payload,
            save_draft_payload,
        )
        from backend.api.modules.project_lifecycle.application.provision_service import (
            ProjectProvisionService,
            ProvisionProjectCommand,
            provision_actor,
            provision_result_payload,
        )
        from backend.application.operations import register_finalize_hook

        owner_user_id = provision_actor(session)
        resolution = await claim_creation_draft(
            session,
            draft_id,
            owner_user_id,
            kind=RESOLUTION_ACCEPTED,
            kind_conflict_code="draft_already_deferred",
        )
        if resolution is not None:
            return dict(resolution.result)

        draft = await load_draft_payload(session, draft_id, owner_user_id)
        project_preview = draft["project_preview"]
        knowledge_workspace_id = draft.get("knowledge_workspace_id")

        provisioned = await ProjectProvisionService().provision(
            ProvisionProjectCommand(
                name=project_preview["project_name"],
                description=project_preview["project_description"],
                initial_intent=draft["user_requirements"],
                knowledge_refs=(
                    (knowledge_workspace_id,) if knowledge_workspace_id else ()
                ),
                initial_payload={
                    "actors": draft.get("actors", []),
                    "features": draft.get("features", []),
                },
            ),
            session,
        )
        result = provision_result_payload(provisioned)
        draft["status"] = "resolved"
        draft["resolved_project_id"] = provisioned.project_public_id
        await save_draft_payload(session, draft_id, owner_user_id, draft)
        register_finalize_hook(
            session,
            creation_resolution_hook(
                draft_id,
                owner_user_id,
                kind=RESOLUTION_ACCEPTED,
                subject_id=None,
                result=result,
            ),
        )
        return result

    async def discard_draft(
        self,
        draft_id: str,
        owner_user_id: int,
        session: AsyncSession | None = None,
    ) -> dict:
        from backend.api.modules.decision_workflow.public import GenerativeDraftStore
        from backend.api.modules.project_lifecycle.application.creation_claim import (
            require_unresolved_draft,
        )

        # 已确认建项的草稿保留终态，不能再被丢弃。
        if session is not None:
            await require_unresolved_draft(session, draft_id, owner_user_id)
            await GenerativeDraftStore.discard_draft(session, draft_id, owner_user_id)
        else:
            await GenerativeDraftStore.discard_draft_locally(draft_id, owner_user_id)

        return {
            "draft_id": draft_id,
            "message": "draft_discarded",
        }

    async def _generate_preview(
            self,
            user_requirements: str,
            project_name: str | None = None,
            project_description: str | None = None,
            user_feedback: str | None = None,
            knowledge_context: str | None = None,
    ) -> tuple[dict, dict]:
        normalized_project_name = self._normalize_optional_text(
            project_name
        )
        normalized_project_description = self._normalize_optional_text(
            project_description
        )

        project_preview_task = asyncio.create_task(
            self._generate_project_preview(
                user_requirements=user_requirements,
                project_name=normalized_project_name,
                project_description=normalized_project_description,
                knowledge_context=knowledge_context,
            )
        )
        actor_feature_task = asyncio.create_task(
            self._preview_generator.generate_actor_and_feature_previews(
                user_requirements=user_requirements,
                user_feedback=user_feedback,
                knowledge_context=knowledge_context,
            )
        )

        (
            project_preview,
            (
                actor_previews_for_draft,
                actor_previews_for_response,
                feature_previews_for_draft,
                feature_previews_for_response,
            ),
        ) = await asyncio.gather(
            project_preview_task,
            actor_feature_task,
        )

        draft_payload = {
            "user_requirements": user_requirements,
            "project_preview": project_preview,
            "project_name_provided": normalized_project_name is not None,
            "project_description_provided": (
                normalized_project_description is not None
            ),
            "actors": actor_previews_for_draft,
            "features": feature_previews_for_draft,
        }

        response_payload = {
            "user_requirements": user_requirements,
            "project_preview": project_preview,
            "actors": actor_previews_for_response,
            "features": feature_previews_for_response,
        }

        return draft_payload, response_payload

    async def _generate_project_preview(
        self,
        user_requirements: str,
        project_name: str | None,
        project_description: str | None,
        knowledge_context: str | None = None,
    ) -> dict:
        if project_name is not None and project_description is not None:
            return {
                "project_name": project_name,
                "project_description": project_description,
            }

        raw = await self._blank_project_generator.generate(
            BlankProjectGeneratorInput(
                user_requirements=user_requirements,
                knowledge_context=knowledge_context,
            )
        )

        generated_project_name = raw.get("project_name")
        generated_project_description = raw.get("project_description")

        if not generated_project_name or not generated_project_description:
            raise ValueError("invalid_project_payload")

        return {
            "project_name": project_name or generated_project_name,
            "project_description": (
                project_description or generated_project_description
            ),
        }

    def _find_root_feature(
        self,
        features: list[dict],
    ) -> dict:
        _validate_feature_tree_by_number(features)

        for feature in features:
            parent_number = _get_parent_feature_number(
                feature["feature_number"]
            )

            if parent_number is None:
                return feature

        raise ValueError("invalid_root_feature_count")

    async def _get_draft(
        self,
        draft_id: str,
        owner_user_id: int,
        session,
    ) -> dict:
        from backend.api.modules.decision_workflow.public import GenerativeDraftStore
        return await GenerativeDraftStore.get_draft(draft_id, owner_user_id, session)

    @staticmethod
    def _normalize_optional_text(value: str | None) -> str | None:
        if value is None:
            return None

        value = value.strip()

        return value or None

    async def apply_creation_payload_to_workspace(
        self,
        *,
        payload: dict,
        project,
        workspace_id: int,
        session,
    ) -> None:
        """把创建前候选的生成内容写入指定工作区；项目元数据由初始化输入决定。

        生成内容编译成同一组类型化操作：参与者与功能树一次提交，功能按编号引用本批
        参与者，父子关系由组内临时引用解析。领域写入规则、审计与修订归属不变。
        """
        from backend.api.modules.requirements_core.public import (
            apply_requirement_operations,
            generation_payload_operations,
        )

        await apply_requirement_operations(
            session,
            project_id=project.id,
            workspace_id=workspace_id,
            operations=generation_payload_operations(payload),
            confirmation_status=ConfirmationStatus.AI_ASSUMPTION.value,
        )

    async def apply_creation_payload_to_existing_project(
        self,
        *,
        project_id: int,
        payload: dict,
        workspace_id: int,
        session,
    ):
        """把创建型候选替换进已有项目的显式工作区。

        目标分支与基础修订由命令提供；调用方必须已经按当前修订完成 CAS，这里不再自行
        选择默认工作区。替换范围限定该工作区自己的模型事实：项目元数据、其他分支与
        项目级派生物都不在本次写入范围内。
        """
        from backend.database.model import ProjectModel

        project = await session.get(ProjectModel, project_id)
        if project is None:
            raise ValueError("project_not_found")

        await self._clear_workspace_graph(project.id, workspace_id, session)
        await self.apply_creation_payload_to_workspace(
            payload=payload,
            project=project,
            workspace_id=workspace_id,
            session=session,
        )
        return project

    @staticmethod
    async def _clear_workspace_graph(
        project_id: int,
        workspace_id: int,
        session,
    ) -> None:
        """只清理显式目标工作区自己的模型事实。

        项目级派生物（原型、其他分支的 Gherkin）不属于本次替换范围：它们由各自
        分支的来源事实派生，随目标分支之外的数据保持原样。
        """
        from backend.database.model import (
            ActorModel,
            BusinessObjectModel,
            FeatureModel,
            FlowModel,
            ScenarioModel,
        )

        for model in (
            FlowModel,
            BusinessObjectModel,
            ScenarioModel,
            FeatureModel,
            ActorModel,
        ):
            await session.execute(
                delete(model).where(
                    model.project_id == project_id,
                    model.workspace_id == workspace_id,
                )
            )
        await session.flush()
