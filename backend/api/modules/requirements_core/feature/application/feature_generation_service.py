import re
from uuid import uuid4

from sqlalchemy import select

from backend.core.generators.features_generator import (
    FeaturesGenerator,
    FeaturesGeneratorInput,
)
from backend.core.notifier import get_notifier
from backend.schemas import ActorNode

from backend.api.modules.requirements_core.generation_context import (
    load_generation_project_public_id,
)


class FeatureGenerationService:
    _feature_number_pattern = re.compile(
        r"^F\d{3}(?:-\d{3})*$"
    )

    def __init__(self):
        self._features_generator = FeaturesGenerator()

    @staticmethod
    def _get_parent_feature_number(
        feature_number: str,
    ) -> str | None:
        if "-" not in feature_number:
            return None

        return feature_number.rsplit("-", 1)[0]

    @staticmethod
    def _get_feature_position(
        feature_number: str,
    ) -> int:
        return int(feature_number.rsplit("-", 1)[-1].replace("F", ""))

    def _validate_feature_tree_by_number(
        self,
        features: list[dict],
    ) -> None:
        if len(features) == 0:
            raise ValueError("empty_features")

        feature_numbers = [
            feature["feature_number"]
            for feature in features
        ]

        feature_number_set = set(feature_numbers)

        if len(feature_number_set) != len(feature_numbers):
            raise ValueError("duplicate_feature_number")

        root_numbers = []

        for feature_number in feature_numbers:
            if self._feature_number_pattern.match(feature_number) is None:
                raise ValueError("invalid_feature_number_format")

            parent_number = self._get_parent_feature_number(
                feature_number
            )

            if parent_number is None:
                root_numbers.append(feature_number)
                continue

            if parent_number not in feature_number_set:
                raise ValueError("missing_parent_feature")

        if len(root_numbers) != 1:
            raise ValueError("invalid_root_feature_count")

    async def create_draft(
        self,
        project_id: int,
        owner_user_id: int,
        session,
        branch_name: str | None = None,
        head_commit_id: str | None = None,
        *,
        workspace_id: int,
    ) -> dict:
        draft_id = uuid4().hex

        draft_payload, response_payload = await self._generate_preview(
            project_id=project_id,
            user_feedback=None,
            session=session,
            workspace_id=workspace_id,
        )

        draft_payload["draft_id"] = draft_id
        draft_payload["branch_name"] = branch_name
        draft_payload["head_commit_id"] = head_commit_id
        response_payload["draft_id"] = draft_id
        response_payload["branch_name"] = branch_name
        response_payload["head_commit_id"] = head_commit_id

        from backend.api.modules.decision_workflow.public import GenerativeDraftStore
        await GenerativeDraftStore.save_draft(
            project_id=project_id,
            draft_id=draft_id,
            draft_type="feature",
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
            user_feedback=user_feedback,
            session=session,
                                                    workspace_id=draft["workspace_id"],
        )

        draft_payload["draft_id"] = draft_id
        draft_payload["branch_name"] = draft.get("branch_name")
        draft_payload["head_commit_id"] = draft.get("head_commit_id")
        response_payload["draft_id"] = draft_id
        response_payload["branch_name"] = draft.get("branch_name")
        response_payload["head_commit_id"] = draft.get("head_commit_id")

        from backend.api.modules.decision_workflow.public import GenerativeDraftStore
        await GenerativeDraftStore.save_draft(
            project_id=draft["project_id"],
            draft_id=draft_id,
            draft_type="feature",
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
        branch_name: str | None = None,
        head_commit_id: str | None = None,
        *,
        workspace_id: int,
    ) -> dict:
        draft = await self._get_draft(draft_id, owner_user_id, session)

        draft_branch = draft.get("branch_name")
        if draft_branch and branch_name and draft_branch != branch_name:
            raise ValueError(f"draft_branch_mismatch: Draft created on branch '{draft_branch}' cannot be confirmed on '{branch_name}'")

        draft_commit = draft.get("head_commit_id")
        if draft_commit and head_commit_id and draft_commit != head_commit_id:
            raise ValueError("branch_drift_detected: Branch head commit has advanced since draft creation")

        result = await self._persist_feature_generation_draft(
            draft=draft,
            session=session,
            workspace_id=workspace_id,
        )
        changed_targets = [
            ("feature", uid)
            for uid in result.get("feature_logical_uuids", [])
        ]
        await get_notifier().mark_stale(
            project_id=draft["project_id"],
            stages={"what", "how", "scope"},
            perception_kinds={
                "FEATURE",
                "SCENARIO",
                "ACCEPTANCE_CRITERION",
                "FLOW",
            },
            session=session,
            workspace_id=workspace_id,
            changed_targets=changed_targets,
        )
        result.pop("feature_logical_uuids", None)
        result["project_id"] = await load_generation_project_public_id(
            session, draft["project_id"]
        )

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
        user_feedback: str | None,
        session,
        workspace_id: int,
    ) -> tuple[dict, dict]:
        user_requirements, actor_nodes = await self._load_project_context(
            project_id=project_id,
            session=session,
            workspace_id=workspace_id,
        )

        raw = await self._features_generator.generate(
            FeaturesGeneratorInput(
                user_requirements=user_requirements,
                actors=actor_nodes,
                user_feedback=user_feedback,
            )
        )

        raw_features = raw.get("features", [])
        self._validate_feature_tree_by_number(raw_features)

        actor_id_set = {
            actor.actorId
            for actor in actor_nodes
        }
        actor_name_map = {
            actor.actorId: actor.actorName
            for actor in actor_nodes
        }

        features = []

        for raw_feature in raw_features:
            actor_ids = self._normalize_actor_ids(
                raw_feature.get("actor_ids", [])
            )

            for actor_id in actor_ids:
                if actor_id not in actor_id_set:
                    raise ValueError("invalid_actor_reference")

            features.append(
                {
                    "feature_number": raw_feature["feature_number"],
                    "feature_name": raw_feature["feature_name"],
                    "feature_description": raw_feature[
                        "feature_description"
                    ],
                    "actor_ids": actor_ids,
                }
            )

        draft_payload = {
            "project_id": project_id,
            "features": features,
        }

        response_payload = {
            "project_id": await load_generation_project_public_id(
                session, project_id
            ),
            "features": [
                {
                    "feature_name": feature["feature_name"],
                    "feature_description": feature[
                        "feature_description"
                    ],
                    "actor_names": [
                        actor_name_map[actor_id]
                        for actor_id in feature.get("actor_ids", [])
                    ],
                }
                for feature in features
            ],
        }

        return draft_payload, response_payload

    @staticmethod
    async def _load_project_context(
        project_id: int,
        session,
        workspace_id: int,
    ) -> tuple[str, list[ActorNode]]:
        from backend.database.model import ActorModel, BranchWorkspaceModel, ProjectModel

        workspace = await session.get(BranchWorkspaceModel, workspace_id)
        if workspace is None or workspace.project_id != project_id:
            raise ValueError("project_not_found")
        user_requirements = workspace.user_requirements

        actor_stmt = select(ActorModel).where(ActorModel.project_id == project_id)
        actor_stmt = actor_stmt.where(ActorModel.workspace_id == workspace_id)
        actor_result = await session.execute(actor_stmt)
        actor_models = actor_result.scalars().all()

        actor_nodes = [
            ActorNode(
                actorId=actor.id,
                actorName=actor.name,
                actorDescription=actor.description,
            )
            for actor in actor_models
        ]

        return user_requirements, actor_nodes

    @staticmethod
    def _normalize_actor_ids(raw_actor_ids) -> list[int]:
        if raw_actor_ids is None:
            return []

        actor_ids = []

        for raw_actor_id in raw_actor_ids:
            try:
                actor_ids.append(int(raw_actor_id))
            except (TypeError, ValueError) as error:
                raise ValueError("invalid_actor_reference") from error

        return actor_ids

    @staticmethod
    async def _load_project_for_feature_persistence(
        session,
        project_id: int,
    ):
        from backend.database.model import FeatureModel, ProjectModel

        result = await session.execute(
            select(ProjectModel).where(ProjectModel.id == project_id)
        )
        project = result.scalar_one_or_none()
        if project is None:
            raise ValueError("project_not_found")
        existing_result = await session.execute(
            select(FeatureModel.id).where(
                FeatureModel.project_id == project_id
            )
        )
        if existing_result.first() is not None:
            raise ValueError("features_already_exist")
        return project

    @staticmethod
    async def _persist_feature_generation_draft(
        draft: dict,
        session,
        workspace_id: int,
    ) -> dict:
        from backend.api.modules.requirements_core.application.operations import (
            apply_requirement_operations,
        )
        from backend.database.model import ActorModel

        project_id = draft["project_id"]
        features = draft["features"]
        service = FeatureGenerationService()
        service._validate_feature_tree_by_number(features)
        project = await FeatureGenerationService._load_project_for_feature_persistence(
            session,
            project_id,
        )

        actor_ids = {
            int(actor_id)
            for feature in features
            for actor_id in feature.get("actor_ids", [])
        }
        actor_uuids: dict[int, str] = {}
        if actor_ids:
            rows = await session.execute(
                select(ActorModel.id, ActorModel.logical_uuid).where(
                    ActorModel.id.in_(actor_ids),
                    ActorModel.project_id == project_id,
                    ActorModel.workspace_id == workspace_id,
                )
            )
            actor_uuids = {
                int(actor_id): str(logical_uuid)
                for actor_id, logical_uuid in rows.all()
            }
            if set(actor_uuids) != actor_ids:
                raise ValueError("invalid_actor_reference")

        operations: list[dict] = []
        for feature in sorted(features, key=lambda item: item["feature_number"]):
            number = feature["feature_number"]
            fields: dict = {
                "name": feature["feature_name"],
                "description": feature["feature_description"],
            }
            parent_number = service._get_parent_feature_number(number)
            if parent_number is not None:
                fields["parent"] = {
                    "kind": "feature",
                    "client_ref": f"feature:{parent_number}",
                }
                fields["position"] = service._get_feature_position(number)
            feature_actor_ids = feature.get("actor_ids", [])
            if feature_actor_ids:
                fields["actors"] = [
                    {"kind": "actor", "logical_uuid": actor_uuids[int(actor_id)]}
                    for actor_id in feature_actor_ids
                ]
            operations.append(
                {
                    "op": "create",
                    "kind": "feature",
                    "client_ref": f"feature:{number}",
                    "fields": fields,
                }
            )

        outcome = await apply_requirement_operations(
            session,
            project_id=project_id,
            workspace_id=workspace_id,
            operations=operations,
            confirmation_status="ai_assumption",
        )
        service._update_project_from_root(project, features)
        await session.flush()
        return {
            "project_id": project_id,
            "feature_count": len(features),
            "feature_logical_uuids": [
                outcome.refs[f"feature:{feature['feature_number']}"]["logical_uuid"]
                for feature in features
            ],
            "message": "features_created",
        }

    def _update_project_from_root(
        self,
        project,
        features: list[dict],
    ) -> None:
        root = self._find_root_feature(features)
        if not project.name.strip():
            project.name = root["feature_name"]
        if not project.description.strip():
            project.description = root["feature_description"]

    def _find_root_feature(
        self,
        features: list[dict],
    ) -> dict:
        self._validate_feature_tree_by_number(features)

        for feature in features:
            parent_number = self._get_parent_feature_number(
                feature["feature_number"]
            )

            if parent_number is None:
                return feature

        raise ValueError("invalid_root_feature_count")
