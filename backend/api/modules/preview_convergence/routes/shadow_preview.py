"""HTTP entry points for shadow preview drafts.

Business rules live in ``ShadowPreviewService`` so Web and MCP share one
implementation.  Module-level handles are kept for existing diagnostics and
tests that instrument the convergence worker.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import get_current_user
from backend.api.dependencies.llm import get_llm_context
from backend.api.dependencies.ownership import require_owned_project
from backend.api.modules.preview_convergence.application.shadow_convergence import (
    PreviewShadowConvergenceService,
    build_project_snapshot,
    calculate_stable_snapshot_hash,
)
from backend.api.modules.preview_convergence.application.shadow_preview_service import (
    ShadowPreviewService,
)
from backend.api.modules.preview_convergence.schemas.shadow_preview import (
    PreviewShadowDraftResponse,
    PreviewShadowRegenerateRequest,
)
from backend.core.llm_context import LLMRequestContext
from backend.database.database import get_session
from backend.database.model import ProjectModel, UserModel

router = APIRouter(
    prefix="/api/projects/{project_id}/preview-shadow-drafts",
    tags=["preview-shadow"],
)

convergence_service = PreviewShadowConvergenceService()
shadow_service = ShadowPreviewService()


def _connection_id(http_request: Request | None) -> int | None:
    return getattr(getattr(http_request, "state", None), "oauth_connection_id", None)


@router.post("", response_model=PreviewShadowDraftResponse)
async def prepare_shadow_draft(
    project_id: str,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    llm_ctx: LLMRequestContext = Depends(get_llm_context),
    owned_project: ProjectModel = Depends(require_owned_project),
    http_request: Request = None,
):
    """
    Prepare preview draft. If converged, loads or generates real prototype.
    If unconverged, retrieves or spawns shadow convergence.
    """
    return await shadow_service.prepare(
        session,
        project_id=owned_project.id,
        branch_ref=branch,
        user_id=user.id,
        connection_id=_connection_id(http_request),
        llm_context=llm_ctx,
        convergence_service=convergence_service,
        snapshot_builder=build_project_snapshot,
        hash_calculator=calculate_stable_snapshot_hash,
        task_spawner=asyncio.create_task,
    )


@router.get("/active", response_model=PreviewShadowDraftResponse)
async def get_active_shadow_draft(
    project_id: str,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    owned_project: ProjectModel = Depends(require_owned_project),
):
    """Get the current active shadow draft for the project if one exists.
    Returns status=idle if no active draft exists.
    """
    return await shadow_service.get_active(
        session,
        project_id=owned_project.id,
        branch_ref=branch,
        user_id=user.id,
        convergence_service=convergence_service,
        snapshot_builder=build_project_snapshot,
        hash_calculator=calculate_stable_snapshot_hash,
    )


@router.get("/{draft_id}", response_model=PreviewShadowDraftResponse)
async def get_shadow_draft(
    project_id: str,
    draft_id: str,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    owned_project: ProjectModel = Depends(require_owned_project),
):
    """Get detailed shadow draft status and payload."""
    return await shadow_service.get_draft(
        session,
        project_id=owned_project.id,
        branch_ref=branch,
        user_id=user.id,
        draft_id=draft_id,
        convergence_service=convergence_service,
    )


@router.delete("/{draft_id}")
async def discard_shadow_draft(
    project_id: str,
    draft_id: str,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    owned_project: ProjectModel = Depends(require_owned_project),
):
    """Soft discard shadow draft."""
    await shadow_service.discard(
        session,
        project_id=owned_project.id,
        branch_ref=branch,
        user_id=user.id,
        draft_id=draft_id,
        convergence_service=convergence_service,
    )
    return {"message": "shadow_draft_discarded"}


@router.post("/{draft_id}/commit")
async def commit_shadow_draft(
    project_id: str,
    draft_id: str,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    owned_project: ProjectModel = Depends(require_owned_project),
):
    """Commit shadow draft transaction-safe write-back.

    目标工作区、授权、修订与回执由共同协议按草稿自身工作区解析，这里不再按
    query 分支重复校验，也不得把协议错误（428/409）改写成 500。
    """
    await shadow_service.commit(
        session,
        project_id=owned_project.id,
        draft_id=draft_id,
        convergence_service=convergence_service,
    )
    return {"message": "shadow_draft_committed"}


@router.post("/{draft_id}/regenerate", response_model=PreviewShadowDraftResponse)
async def regenerate_shadow_draft(
    project_id: str,
    draft_id: str,
    request: PreviewShadowRegenerateRequest,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    llm_ctx: LLMRequestContext = Depends(get_llm_context),
    owned_project: ProjectModel = Depends(require_owned_project),
    http_request: Request = None,
):
    """Force regenerate shadow convergence (e.g. following user adjustment request)."""
    return await shadow_service.regenerate(
        session,
        project_id=owned_project.id,
        branch_ref=branch,
        user_id=user.id,
        draft_id=draft_id,
        feedback=request.user_feedback,
        connection_id=_connection_id(http_request),
        llm_context=llm_ctx,
        convergence_service=convergence_service,
        snapshot_builder=build_project_snapshot,
        hash_calculator=calculate_stable_snapshot_hash,
        task_spawner=asyncio.create_task,
    )
