from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.errors import ApplicationError
from backend.api.dependencies.auth import get_current_user
from backend.api.dependencies.llm import get_llm_context, llm_context_manager
from backend.api.dependencies.ownership import (
    require_owned_generative_draft,
    require_owned_project as require_owned_project,
    require_project_member,
)
from backend.api.base_schema import DraftRegenerateRequest
from backend.api.modules.requirements_core.application.single_operations import (
    execute_typed_single_operation,
)
from backend.api.modules.requirements_core.application.operations import (
    apply_requirement_operations,
    stable_ref,
)
from backend.api.modules.requirements_core.scope.application.scope_generation_service import (
    ScopeGenerationRunInvalidated,
    ScopeGenerationService,
)
from backend.api.modules.requirements_core.scope.application.draft_commands import (
    ScopeDraftCreateAccess,
    confirm_scope_draft,
    create_scope_draft,
    discard_scope_draft,
    regenerate_scope_draft,
)
from backend.api.modules.requirements_core.scope.application.scope_service import ScopeService
from backend.api.modules.requirements_core.scope.schemas import (
    ScopeGenerationConfirmResponse,
    ScopeGenerationDraftCreateRequest,
    ScopeGenerationDraftDiscardResponse,
    ScopeGenerationDraftResponse,
    ScopeResponse,
    ScopeUpdateRequest,
)
from backend.api.dependencies.version_control import reject_commit_write
from backend.api.dependencies.version_control import map_branch_error
from backend.api.modules.version_control.public import resolve_branch_context
from backend.application.executor import ApplicationExecutor
from backend.database.database import get_session
from backend.database.model import (
    BranchWorkspaceModel,
    GenerativeDraftModel,
    ProjectModel,
    RequirementBranchModel,
    UserModel,
)

# 1. Feature-level Scope CRUD Router
router = APIRouter(
    prefix="/api/projects/{project_id}/features/{feature_id}/scope",
    tags=["scope"],
)

scope_service = ScopeService()

@router.put("", response_model=ScopeResponse)
async def update_feature_scope(
    project_id: str,
    feature_id: int,
    request: ScopeUpdateRequest,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    owned_project: ProjectModel = Depends(require_project_member),
    commit_guard: None = Depends(reject_commit_write),
):
    try:
        _branch_obj, ws_obj, perms = await session.run_sync(
            lambda s: resolve_branch_context(s, owned_project.id, branch, user.id)
        )
    except (ValueError, PermissionError) as error:
        raise map_branch_error(error)

    if not perms["can_write"]:
        raise HTTPException(
            status_code=403,
            detail="Branch is read-only or protected; main branch can only be evolved via Merge Requests"
        )

    try:
        return await execute_typed_single_operation(
            session,
            action="requirement.feature.scope.update",
            project_id=owned_project.id,
            project_public_id=project_id,
            workspace_id=ws_obj.id,
            body=request.model_dump(mode="json") if request else {},
            path={"project_id": project_id, "feature_id": feature_id},
            actor_user_id=user.id,
        )
    except ValueError as error:
        err_msg = str(error)
        if "optimistic_lock" in err_msg or "stale" in err_msg or "version_conflict" in err_msg:
            raise HTTPException(status_code=409, detail=err_msg)
        status = 404 if "not_found" in err_msg else 400
        raise HTTPException(
            status_code=status,
            detail=err_msg,
        )
    except HTTPException:
        raise
    except ApplicationError:
        raise
    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to update feature scope: {error}",
        )


# 2. Project-level Scope/Kano Router
project_scope_router = APIRouter(
    prefix="/api/projects/{project_id}/scope",
    tags=["project_scope"],
)

@project_scope_router.post("/skip_kano")
async def skip_kano(
    project_id: str,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    owned_project: ProjectModel = Depends(require_project_member),
    commit_guard: None = Depends(reject_commit_write),
):
    try:
        _branch_obj, ws_obj, perms = await session.run_sync(
            lambda s: resolve_branch_context(s, owned_project.id, branch, user.id)
        )
    except (ValueError, PermissionError) as error:
        raise map_branch_error(error)

    if not perms["can_write"]:
        raise HTTPException(
            status_code=403,
            detail="Branch is read-only or protected; main branch can only be evolved via Merge Requests"
        )

    try:
        ws_id = ws_obj.id
        return await scope_service.set_kano_status(
            project_id=owned_project.id,
            status="skipped",
            session=session,
            workspace_id=ws_id,
        )
    except ValueError as error:
        status = 404 if "not_found" in str(error) else 400
        raise HTTPException(
            status_code=status,
            detail=str(error),
        )
    except HTTPException:
        raise
    except ApplicationError:
        raise
    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to skip Kano analysis: {error}",
        )


@project_scope_router.post("/reset_kano")
async def reset_kano(
    project_id: str,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    owned_project: ProjectModel = Depends(require_project_member),
    commit_guard: None = Depends(reject_commit_write),
):
    try:
        _branch_obj, ws_obj, perms = await session.run_sync(
            lambda s: resolve_branch_context(s, owned_project.id, branch, user.id)
        )
    except (ValueError, PermissionError) as error:
        raise map_branch_error(error)

    if not perms["can_write"]:
        raise HTTPException(
            status_code=403,
            detail="Branch is read-only or protected; main branch can only be evolved via Merge Requests"
        )

    try:
        ws_id = ws_obj.id
        return await scope_service.set_kano_status(
            project_id=owned_project.id,
            status="missing",
            session=session,
            workspace_id=ws_id,
        )
    except ValueError as error:
        status = 404 if "not_found" in str(error) else 400
        raise HTTPException(
            status_code=status,
            detail=str(error),
        )
    except HTTPException:
        raise
    except ApplicationError:
        raise
    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to reset Kano analysis: {error}",
        )


# 3. Scope Generation Router
generation_router = APIRouter(
    prefix="/api/scope_generation_drafts",
    tags=["scope_generation"],
)

scope_generation_service = ScopeGenerationService()


async def _require_scope_draft_branch_write(
    draft: GenerativeDraftModel, user: UserModel, session: AsyncSession,
) -> None:
    """A draft may only be changed by a current writer of its own branch."""
    workspace_id = (draft.payload or {}).get("workspace_id")
    if workspace_id is None:
        raise HTTPException(status_code=400, detail="draft_workspace_missing")
    workspace = await session.get(BranchWorkspaceModel, int(workspace_id))
    if workspace is None or workspace.project_id != draft.project_id:
        raise HTTPException(status_code=404, detail="draft_not_found")
    branch = await session.get(RequirementBranchModel, workspace.branch_id)
    if branch is None:
        raise HTTPException(status_code=404, detail="draft_not_found")
    try:
        _branch, _workspace, perms = await session.run_sync(
            lambda s: resolve_branch_context(
                s, draft.project_id, branch.public_id, user.id
            )
        )
    except (ValueError, PermissionError) as error:
        raise map_branch_error(error)
    if not perms["can_write"]:
        raise HTTPException(
            status_code=403,
            detail="Branch is read-only or protected; main branch can only be evolved via Merge Requests",
        )

SCOPES_GENERATION_ERRORS = {
    "project_not_found",
    "empty_features",
    "empty_leaf_features",
    "empty_scopes",
    "duplicate_scope_feature",
    "scope_feature_mismatch",
    "invalid_feature_reference",
    "invalid_scope_status",
    "invalid_scope_payload",
    "invalid_skill_payload",
    "invalid_picture_base64",
}


@generation_router.post(
    "",
    response_model=ScopeGenerationDraftResponse,
)
async def create_scope_generation_draft(
    request: ScopeGenerationDraftCreateRequest,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    commit_guard: None = Depends(reject_commit_write),
    http_request: Request = None,
):
    owned_project = await require_project_member(request.project_id, user, session)
    branch_obj, ws_obj, perms = await session.run_sync(
        lambda s: resolve_branch_context(s, owned_project.id, branch, user.id)
    )
    if not perms["can_write"]:
        raise HTTPException(
            status_code=403,
            detail="Branch is read-only or protected; main branch can only be evolved via Merge Requests"
        )

    access = ScopeDraftCreateAccess(
        project=owned_project,
        branch=branch_obj,
        workspace=ws_obj,
        actor_user_id=user.id,
        delegation=session.info.get("delegation_scope"),
    )
    executor = ApplicationExecutor(session)
    async with llm_context_manager(user, session, project_id=owned_project.id):
        try:
            return await executor.execute(
                lambda: create_scope_draft(
                    session,
                    access=access,
                    commit_stage=executor.commit_stage,
                    service=scope_generation_service,
                    access_token=getattr(
                        getattr(http_request, "state", None),
                        "oauth_access_token",
                        None,
                    ),
                )
            )
        except ValueError as error:
            if str(error) in SCOPES_GENERATION_ERRORS:
                raise HTTPException(
                    status_code=400,
                    detail=str(error),
                )
            raise


@generation_router.post(
    "/{draft_id}/regenerate",
    response_model=ScopeGenerationDraftResponse,
)
async def regenerate_scope_generation_draft(
    request: DraftRegenerateRequest | None = None,
    branch: str | None = Query(None),
    draft: GenerativeDraftModel = Depends(require_owned_generative_draft),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    llm_ctx=Depends(get_llm_context),
    commit_guard: None = Depends(reject_commit_write),
    http_request: Request = None,
):
    user_feedback = request.user_feedback if request else None
    draft_id = draft.draft_id
    project_internal_id = draft.project_id
    executor = ApplicationExecutor(session)
    try:
        return await executor.execute(
            lambda: regenerate_scope_draft(
                session,
                actor_user_id=user.id,
                draft_id=draft_id,
                user_feedback=user_feedback,
                commit_stage=executor.commit_stage,
                branch_ref=branch,
                project_internal_id=project_internal_id,
                delegation=session.info.get("delegation_scope"),
                service=scope_generation_service,
                access_token=getattr(
                    getattr(http_request, "state", None),
                    "oauth_access_token",
                    None,
                ),
            )
        )
    except ScopeGenerationRunInvalidated:
        raise HTTPException(
            status_code=409,
            detail="generation_run_invalidated",
        )
    except ValueError as error:
        if str(error) == "draft_not_found":
            raise HTTPException(
                status_code=404,
                detail="draft_not_found",
            )
        if str(error) in SCOPES_GENERATION_ERRORS:
            raise HTTPException(
                status_code=400,
                detail=str(error),
            )
        raise


@generation_router.post(
    "/{draft_id}/confirm",
    response_model=ScopeGenerationConfirmResponse,
)
async def confirm_scope_generation_draft(
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    draft: GenerativeDraftModel = Depends(require_owned_generative_draft),
    session: AsyncSession = Depends(get_session),
    commit_guard: None = Depends(reject_commit_write),
):
    try:
        return await confirm_scope_draft(
            session,
            actor_user_id=user.id,
            draft_id=draft.draft_id,
            requested_branch_ref=branch,
            project_internal_id=draft.project_id,
            delegation=session.info.get("delegation_scope"),
            service=scope_generation_service,
        )
    except ValueError as error:
        err_msg = str(error)
        if "branch_drift_detected" in err_msg or "optimistic_lock" in err_msg:
            raise HTTPException(
                status_code=409,
                detail=err_msg,
            )
        if err_msg == "draft_not_found":
            raise HTTPException(
                status_code=404,
                detail="draft_not_found",
            )
        if err_msg in SCOPES_GENERATION_ERRORS or err_msg.startswith("draft_branch_mismatch"):
            raise HTTPException(
                status_code=400,
                detail=err_msg,
            )
        raise


@generation_router.delete(
    "/{draft_id}",
    response_model=ScopeGenerationDraftDiscardResponse,
)
async def discard_scope_generation_draft(
    branch: str | None = Query(None),
    draft: GenerativeDraftModel = Depends(require_owned_generative_draft),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    commit_guard: None = Depends(reject_commit_write),
):
    return await discard_scope_draft(
        session,
        actor_user_id=user.id,
        draft_id=draft.draft_id,
        branch_ref=branch,
        project_internal_id=draft.project_id,
        delegation=session.info.get("delegation_scope"),
        service=scope_generation_service,
    )
