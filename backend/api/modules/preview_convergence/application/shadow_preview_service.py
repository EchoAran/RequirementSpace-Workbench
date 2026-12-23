"""Shared shadow-preview draft operations for Web and MCP entry points."""

from __future__ import annotations

import asyncio
import uuid

from sqlalchemy import select

from backend.api.modules.preview_convergence.application.shadow_convergence import (
    PreviewShadowConvergenceService,
    build_project_snapshot,
    calculate_stable_snapshot_hash,
)
from backend.api.modules.preview_convergence.ports import (
    get_prototype_generation_service,
)
from backend.api.modules.preview_convergence.schemas.prototype import (
    PrototypePreviewResponse,
)
from backend.api.modules.preview_convergence.schemas.shadow_preview import (
    PreviewShadowDraftResponse,
)
from backend.application.access import resolve_branch_access
from backend.application.errors import ApplicationError
from backend.core.llm_context import LLMRequestContext
from backend.database.model import (
    BranchWorkspaceModel,
    PreviewShadowDraftModel,
    RequirementBranchModel,
)


def build_shadow_draft_response(
    draft: PreviewShadowDraftModel,
    unready_gates: list[str],
    branch_name: str | None = None,
) -> PreviewShadowDraftResponse:
    preview_response = None
    if draft.prototype_preview_json:
        preview_response = PrototypePreviewResponse(**draft.prototype_preview_json)

    patch = draft.patch_json or {}
    shadow_summary = {
        "actors": len(patch.get("actors_added", [])),
        "features": len(patch.get("features_added", [])),
        "flows": len(patch.get("flows_added", [])),
        "scopes": len(patch.get("scopes_added", [])),
    }

    current_progress = None
    current_step_label = None
    error_message = draft.error_message
    if draft.status == "generating" and error_message:
        try:
            import json

            data = json.loads(error_message)
            if isinstance(data, dict):
                current_progress = data.get("progress")
                current_step_label = data.get("message")
                error_message = None
        except Exception:
            pass

    return PreviewShadowDraftResponse(
        source="shadow_project",
        draft_id=draft.draft_id,
        status=draft.status,
        unready_gates=unready_gates,
        shadow_summary=shadow_summary,
        prototype_preview=preview_response,
        shadow_snapshot_json=draft.shadow_snapshot_json,
        branch_name=branch_name,
        error_message=error_message,
        current_progress=current_progress,
        current_step_label=current_step_label,
    )


def unready_gate_names(gates: dict) -> list[str]:
    return [stage for stage in ("what", "how", "scope") if not gates[stage]]


class ShadowPreviewService:
    def __init__(self) -> None:
        self.convergence_service = PreviewShadowConvergenceService()
        self._background_tasks: set[asyncio.Task] = set()

    async def resolve_workspace(
        self,
        session,
        project_id: int,
        branch_ref: str | None,
        user_id: int,
        *,
        require_write: bool = False,
    ) -> int:
        access = await resolve_branch_access(
            session,
            project_id,
            branch_ref,
            user_id,
            require_write=require_write,
        )
        return access.workspace.id

    async def branch_name_for_workspace(self, session, workspace_id: int | None):
        if workspace_id is None:
            return None
        return await session.scalar(
            select(RequirementBranchModel.name)
            .join(
                BranchWorkspaceModel,
                BranchWorkspaceModel.branch_id == RequirementBranchModel.id,
            )
            .where(BranchWorkspaceModel.id == workspace_id)
        )

    async def find_matching_draft(
        self, session, *, project_id: int, workspace_id: int, snapshot_hash: str
    ):
        result = await session.execute(
            select(PreviewShadowDraftModel)
            .where(
                PreviewShadowDraftModel.project_id == project_id,
                PreviewShadowDraftModel.workspace_id == workspace_id,
                PreviewShadowDraftModel.status.in_(["generating", "ready"]),
                PreviewShadowDraftModel.base_snapshot_hash == snapshot_hash,
            )
            .order_by(PreviewShadowDraftModel.created_at.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def mark_active_drafts_stale(
        self, session, project_id: int, workspace_id: int
    ) -> None:
        result = await session.execute(
            select(PreviewShadowDraftModel).where(
                PreviewShadowDraftModel.project_id == project_id,
                PreviewShadowDraftModel.workspace_id == workspace_id,
                PreviewShadowDraftModel.status.in_(["generating", "ready"]),
            )
        )
        for draft in result.scalars().all():
            draft.status = "stale"
            draft.error_message = "stale_by_new_snapshot"
        await session.flush()

    async def create_draft(
        self,
        session,
        *,
        project_id: int,
        workspace_id: int,
        snapshot_hash: str,
        base_snapshot: dict,
        requested_by_user_id: int | None = None,
        requested_by_connection_id: int | None = None,
    ) -> PreviewShadowDraftModel:
        branch_row = (
            await session.execute(
                select(
                    RequirementBranchModel.public_id,
                    BranchWorkspaceModel.model_revision,
                )
                .join(
                    BranchWorkspaceModel,
                    BranchWorkspaceModel.branch_id == RequirementBranchModel.id,
                )
                .where(BranchWorkspaceModel.id == workspace_id)
            )
        ).first()
        if branch_row is not None:
            base_snapshot = dict(base_snapshot)
            base_snapshot["_read_ref"] = {
                "kind": "workspace",
                "read_kind": "workspace",
                "branch_ref": branch_row[0],
                "model_revision": branch_row[1],
            }
            base_snapshot["_model_revision"] = branch_row[1]
        base_snapshot["_requested_by_user_id"] = requested_by_user_id
        base_snapshot["_requested_by_connection_id"] = requested_by_connection_id
        draft = PreviewShadowDraftModel(
            project_id=project_id,
            workspace_id=workspace_id,
            draft_id=f"draft_{uuid.uuid4().hex[:12]}",
            status="generating",
            source="shadow_project",
            base_snapshot_hash=snapshot_hash,
            base_snapshot_json=base_snapshot,
        )
        session.add(draft)
        await session.commit()
        return draft

    def start_convergence(
        self,
        project_id: int,
        draft_id: str,
        llm_ctx: LLMRequestContext,
        *,
        convergence_service=None,
        task_spawner=None,
    ) -> None:
        service = convergence_service or self.convergence_service
        spawn = task_spawner or asyncio.create_task
        task = spawn(
            service.converge_shadow_snapshot_task(
                project_id,
                draft_id,
                api_url=llm_ctx.api_url,
                api_key=llm_ctx.api_key,
                model_name=llm_ctx.model_name,
                content_locale=llm_ctx.content_locale,
                content_locale_source=llm_ctx.content_locale_source,
            )
        )
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def get_or_generate_real_preview(
        self,
        project_id: int,
        session,
        *,
        branch_ref: str | None = None,
        requested_by_user_id: int | None = None,
        requested_by_connection_id: int | None = None,
        llm_context=None,
    ):
        service = get_prototype_generation_service()
        preview = await service.get_latest_preview(
            project_id=project_id,
            session=session,
            raise_if_missing=False,
            branch_ref=branch_ref,
        )
        if preview is None:
            preview = await service.start_generation(
                project_id=project_id,
                force_regenerate=True,
                branch_ref=branch_ref,
                requested_by_user_id=requested_by_user_id,
                requested_by_connection_id=requested_by_connection_id,
                llm_context=llm_context,
            )
        return preview

    async def prepare(
        self,
        session,
        *,
        project_id: int,
        branch_ref: str | None,
        user_id: int,
        connection_id: int | None,
        llm_context,
        convergence_service=None,
        snapshot_builder=build_project_snapshot,
        hash_calculator=calculate_stable_snapshot_hash,
        task_spawner=None,
    ) -> PreviewShadowDraftResponse:
        service = convergence_service or self.convergence_service
        ws_id = await self.resolve_workspace(
            session, project_id, branch_ref, user_id, require_write=True
        )
        gates = await service.gate_evaluator.evaluate_gates(
            project_id, session, workspace_id=ws_id
        )
        if gates["what"] and gates["how"] and gates["scope"]:
            try:
                preview = await self.get_or_generate_real_preview(
                    project_id,
                    session,
                    branch_ref=branch_ref,
                    requested_by_user_id=user_id,
                    requested_by_connection_id=connection_id,
                    llm_context=llm_context,
                )
                return PreviewShadowDraftResponse(
                    source="real_project",
                    status=preview.status,
                    prototype_preview=preview,
                )
            except Exception as error:
                raise ApplicationError(
                    "real_preview_failed", 500, str(error)
                ) from error

        unready_gates = unready_gate_names(gates)
        base_snapshot = await snapshot_builder(project_id, ws_id, session)
        current_hash = hash_calculator(base_snapshot)
        existing_draft = await self.find_matching_draft(
            session,
            project_id=project_id,
            workspace_id=ws_id,
            snapshot_hash=current_hash,
        )
        if existing_draft is not None:
            return build_shadow_draft_response(
                existing_draft,
                unready_gates,
                await self.branch_name_for_workspace(
                    session, existing_draft.workspace_id
                ),
            )
        await self.mark_active_drafts_stale(session, project_id, ws_id)
        new_draft = await self.create_draft(
            session,
            project_id=project_id,
            workspace_id=ws_id,
            snapshot_hash=current_hash,
            base_snapshot=base_snapshot,
            requested_by_user_id=user_id,
            requested_by_connection_id=connection_id,
        )
        self.start_convergence(
            project_id,
            new_draft.draft_id,
            llm_context,
            convergence_service=service,
            task_spawner=task_spawner,
        )
        return build_shadow_draft_response(
            new_draft,
            unready_gates,
            await self.branch_name_for_workspace(session, new_draft.workspace_id),
        )

    async def get_active(
        self,
        session,
        *,
        project_id: int,
        branch_ref: str | None,
        user_id: int,
        convergence_service=None,
        snapshot_builder=build_project_snapshot,
        hash_calculator=calculate_stable_snapshot_hash,
    ) -> PreviewShadowDraftResponse:
        service = convergence_service or self.convergence_service
        ws_id = await self.resolve_workspace(session, project_id, branch_ref, user_id)
        gates = await service.gate_evaluator.evaluate_gates(
            project_id, session, workspace_id=ws_id
        )
        unready_gates = unready_gate_names(gates)
        base_snapshot = await snapshot_builder(project_id, ws_id, session)
        current_hash = hash_calculator(base_snapshot)
        existing_draft = (
            await session.execute(
                select(PreviewShadowDraftModel)
                .where(
                    PreviewShadowDraftModel.project_id == project_id,
                    PreviewShadowDraftModel.workspace_id == ws_id,
                    PreviewShadowDraftModel.status.in_(
                        ["generating", "ready", "failed"]
                    ),
                    PreviewShadowDraftModel.base_snapshot_hash == current_hash,
                )
                .order_by(PreviewShadowDraftModel.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if existing_draft is not None:
            return build_shadow_draft_response(
                existing_draft,
                unready_gates,
                await self.branch_name_for_workspace(
                    session, existing_draft.workspace_id
                ),
            )
        return PreviewShadowDraftResponse(
            source="shadow_project", status="idle", unready_gates=unready_gates
        )

    async def get_draft(
        self,
        session,
        *,
        project_id: int,
        branch_ref: str | None,
        user_id: int,
        draft_id: str,
        convergence_service=None,
    ) -> PreviewShadowDraftResponse:
        service = convergence_service or self.convergence_service
        ws_id = await self.resolve_workspace(session, project_id, branch_ref, user_id)
        draft = (
            await session.execute(
                select(PreviewShadowDraftModel).where(
                    PreviewShadowDraftModel.project_id == project_id,
                    PreviewShadowDraftModel.workspace_id == ws_id,
                    PreviewShadowDraftModel.draft_id == draft_id,
                )
            )
        ).scalar_one_or_none()
        if not draft:
            raise ApplicationError("shadow_draft_not_found", 404)
        gates = await service.gate_evaluator.evaluate_gates(
            project_id, session, workspace_id=ws_id
        )
        return build_shadow_draft_response(
            draft,
            unready_gate_names(gates),
            await self.branch_name_for_workspace(session, draft.workspace_id),
        )

    async def discard(
        self,
        session,
        *,
        project_id: int,
        branch_ref: str | None,
        user_id: int,
        draft_id: str,
        convergence_service=None,
    ) -> None:
        service = convergence_service or self.convergence_service
        await self.resolve_workspace(
            session, project_id, branch_ref, user_id, require_write=True
        )
        try:
            await service.discard_shadow_draft(project_id, draft_id, session)
        except ValueError as error:
            raise ApplicationError("shadow_draft_not_found", 404, str(error)) from error

    async def commit(
        self, session, *, project_id: int, draft_id: str, convergence_service=None
    ) -> None:
        service = convergence_service or self.convergence_service
        try:
            await service.commit_shadow_draft(project_id, draft_id, session)
        except ApplicationError:
            raise
        except ValueError as error:
            if str(error) == "shadow_draft_conflict":
                raise ApplicationError("shadow_draft_conflict", 409) from error
            raise ApplicationError("invalid_shadow_draft", 400, str(error)) from error

    async def regenerate(
        self,
        session,
        *,
        project_id: int,
        branch_ref: str | None,
        user_id: int,
        draft_id: str,
        feedback: str | None,
        connection_id: int | None,
        llm_context,
        convergence_service=None,
        snapshot_builder=build_project_snapshot,
        hash_calculator=calculate_stable_snapshot_hash,
        task_spawner=None,
    ) -> PreviewShadowDraftResponse:
        service = convergence_service or self.convergence_service
        ws_id = await self.resolve_workspace(
            session, project_id, branch_ref, user_id, require_write=True
        )
        draft = (
            await session.execute(
                select(PreviewShadowDraftModel).where(
                    PreviewShadowDraftModel.project_id == project_id,
                    PreviewShadowDraftModel.workspace_id == ws_id,
                    PreviewShadowDraftModel.draft_id == draft_id,
                )
            )
        ).scalar_one_or_none()
        if not draft:
            raise ApplicationError("shadow_draft_not_found", 404)
        base_snapshot = await snapshot_builder(project_id, ws_id, session)
        current_hash = hash_calculator(base_snapshot)
        base_snapshot = dict(base_snapshot)
        base_snapshot["_requested_by_user_id"] = user_id
        base_snapshot["_requested_by_connection_id"] = connection_id
        draft.base_snapshot_json = base_snapshot
        draft.base_snapshot_hash = current_hash
        draft.status = "generating"
        draft.error_message = f"Regenerating draft with feedback: {feedback or ''}"
        await session.commit()
        self.start_convergence(
            project_id,
            draft_id,
            llm_context,
            convergence_service=service,
            task_spawner=task_spawner,
        )
        gates = await service.gate_evaluator.evaluate_gates(
            project_id, session, workspace_id=ws_id
        )
        return build_shadow_draft_response(
            draft,
            unready_gate_names(gates),
            await self.branch_name_for_workspace(session, draft.workspace_id),
        )
