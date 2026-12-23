from uuid import uuid4

from sqlalchemy import select

from backend.core.generators.actors_generator import (
    ActorsGenerator,
    ActorsGeneratorInput,
)
from backend.core.notifier import get_notifier

from backend.api.modules.requirements_core.generation_context import (
    load_generation_project_public_id,
)


class ActorGenerationService:
    def __init__(self):
        self._actors_generator = ActorsGenerator()

    async def generate_inline(
        self,
        *,
        user_requirements: str,
        user_feedback: str | None = None,
    ) -> dict:
        """零项目直接输入：只调用生成核心，不保存草稿或任何业务资源。"""
        raw = await self._actors_generator.generate(
            ActorsGeneratorInput(
                user_requirements=user_requirements,
                user_feedback=user_feedback,
            )
        )
        return {"actors": self._normalize_generated_actors(raw)}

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
            draft_type="actor",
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
            draft_type="actor",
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

        result = await self._persist_actor_generation_draft(
            draft=draft,
            session=session,
            workspace_id=workspace_id,
        )
        await get_notifier().mark_stale(
            project_id=draft["project_id"],
            stages={"what", "how"},
            perception_kinds={"ACTOR", "SCENARIO", "ACCEPTANCE_CRITERION"},
            session=session,
            workspace_id=workspace_id,
        )

        from backend.api.modules.decision_workflow.public import GenerativeDraftStore
        await GenerativeDraftStore.delete_draft(draft_id, owner_user_id, session)

        # 对外结果使用项目 public_id：草稿载荷保存的是写库用的主键。
        from backend.database.model import ProjectModel

        result["project_id"] = await session.scalar(
            select(ProjectModel.public_id).where(ProjectModel.id == draft["project_id"])
        )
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
        user_requirements = await self._load_user_requirements(
            project_id=project_id,
            session=session,
            workspace_id=workspace_id,
        )

        raw = await self._actors_generator.generate(
            ActorsGeneratorInput(
                user_requirements=user_requirements,
                user_feedback=user_feedback,
            )
        )

        actors = self._normalize_generated_actors(raw)

        draft_payload = {
            "project_id": project_id,
            "actors": actors,
        }

        response_payload = {
            "project_id": await load_generation_project_public_id(
                session, project_id
            ),
            "actors": actors,
        }

        return draft_payload, response_payload

    @staticmethod
    async def _load_user_requirements(
        project_id: int,
        session,
        workspace_id: int,
    ) -> str:
        from backend.database.model import BranchWorkspaceModel

        workspace = await session.get(BranchWorkspaceModel, workspace_id)
        if workspace is None or workspace.project_id != project_id:
            raise ValueError("project_not_found")
        return workspace.user_requirements

    @staticmethod
    def _normalize_generated_actors(raw: dict) -> list[dict]:
        raw_actors = raw.get("actors", [])

        if not raw_actors:
            raise ValueError("empty_actors")

        actors = []

        for item in raw_actors:
            actor_name = item.get("actor_name")
            actor_description = item.get("actor_description")

            if not actor_name or not actor_description:
                raise ValueError("invalid_actor_payload")

            actors.append(
                {
                    "actor_name": actor_name,
                    "actor_description": actor_description,
                }
            )

        return actors

    @staticmethod
    async def _persist_actor_generation_draft(
        draft: dict,
        session,
        workspace_id: int,
    ) -> dict:
        from backend.api.modules.requirements_core.application.generation_operations import (
            actor_draft_operations,
        )
        from backend.api.modules.requirements_core.application.operations import (
            apply_requirement_operations,
        )

        project_id = draft["project_id"]

        # 生成草稿确认按 append 语义追加参与者，既有参与者保持不动。
        await apply_requirement_operations(
            session,
            project_id=project_id,
            workspace_id=workspace_id,
            operations=actor_draft_operations(draft),
            confirmation_status="ai_assumption",
        )

        return {
            "project_id": project_id,
            "actor_count": len(draft["actors"]),
            "message": "actors_created",
        }
