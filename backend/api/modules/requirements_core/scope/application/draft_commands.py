"""Shared scope draft commands for HTTP and MCP.

The caller's actual principal, delegation, project membership/role, draft
ownership, target workspace/branch and branch write permission are resolved
here, never inferred from ``draft.owner_user_id``.  Model publication
revalidates the same access against fresh database state.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.access import (
    ensure_project_role,
    load_principal,
    require_project_member,
    resolve_branch_access,
)
from backend.application.errors import ApplicationError
from backend.application.operations import (
    OperationState,
    WRITE_BASIS_USER,
    attach_operation,
    compute_request_hash,
)
from backend.database.model import (
    BranchWorkspaceModel,
    ProjectModel,
    RequirementBranchModel,
)

from .scope_generation_service import (
    ScopeGenerationRunInvalidated,
    ScopeGenerationService,
)

_UNSET = object()


@dataclass(frozen=True)
class ScopeDraftCreateAccess:
    project: ProjectModel
    branch: RequirementBranchModel
    workspace: BranchWorkspaceModel
    actor_user_id: int
    delegation: Any


@dataclass(frozen=True)
class ScopeDraftAccess:
    draft: Any
    project: ProjectModel
    branch: RequirementBranchModel
    workspace: BranchWorkspaceModel
    actor_user_id: int
    delegation: Any
    payload: dict


def _delegation(session, delegation):
    return session.info.get("delegation_scope") if delegation is _UNSET else delegation


def _is_memory_database(session) -> bool:
    bind = getattr(session, "bind", None)
    database = getattr(getattr(bind, "url", None), "database", None)
    return database in (None, "", ":memory:")


async def authorize_scope_draft_create(
    session,
    *,
    actor_user_id: int,
    project_ref: str,
    branch_ref: str | None,
    delegation=_UNSET,
) -> ScopeDraftCreateAccess:
    resolved_delegation = _delegation(session, delegation)
    await load_principal(session, actor_user_id)
    project_access = await require_project_member(
        session,
        project_ref,
        actor_user_id,
        delegation=resolved_delegation,
    )
    ensure_project_role(project_access, ["editor"])
    branch_access = await resolve_branch_access(
        session,
        project_access.project.id,
        branch_ref,
        actor_user_id,
        require_write=True,
        read_only_detail="branch_read_only",
    )
    return ScopeDraftCreateAccess(
        project=project_access.project,
        branch=branch_access.branch,
        workspace=branch_access.workspace,
        actor_user_id=actor_user_id,
        delegation=resolved_delegation,
    )


async def authorize_scope_draft_access(
    session,
    *,
    actor_user_id: int,
    draft_id: str,
    delegation=_UNSET,
    project_internal_id: int | None = None,
    requested_branch_ref: str | None = None,
) -> ScopeDraftAccess:
    from backend.api.modules.decision_workflow.public import GenerativeDraftStore

    resolved_delegation = _delegation(session, delegation)
    await load_principal(session, actor_user_id)
    record = await GenerativeDraftStore.get_record(draft_id, session)
    if record is None:
        raise ApplicationError("draft_not_found", 404, detail="draft_not_found")
    if record.draft_type != "scope":
        raise ApplicationError("draft_type_mismatch", 400, detail="draft_type_mismatch")
    if project_internal_id is not None and record.project_id != project_internal_id:
        raise ApplicationError("draft_not_found", 404, detail="draft_not_found")
    if record.project_id is None:
        raise ApplicationError("draft_not_found", 404, detail="draft_not_found")
    project = await session.get(ProjectModel, record.project_id)
    if project is None or project.public_id is None:
        raise ApplicationError("draft_not_found", 404, detail="draft_not_found")
    project_access = await require_project_member(
        session,
        project.public_id,
        actor_user_id,
        delegation=resolved_delegation,
    )
    ensure_project_role(project_access, ["editor"])
    if record.owner_user_id != actor_user_id:
        raise ApplicationError("draft_not_owned", 403, detail="draft_not_owned")

    payload = dict(record.payload or {})
    workspace_id = payload.get("workspace_id")
    if workspace_id is None:
        raise ApplicationError("draft_workspace_missing", 400, detail="draft_workspace_missing")
    workspace = await session.get(BranchWorkspaceModel, int(workspace_id))
    if workspace is None or workspace.project_id != project.id:
        raise ApplicationError("draft_not_found", 404, detail="draft_not_found")
    branch = await session.get(RequirementBranchModel, workspace.branch_id)
    if branch is None or branch.project_id != project.id:
        raise ApplicationError("draft_not_found", 404, detail="draft_not_found")

    branch_access = await resolve_branch_access(
        session,
        project.id,
        branch.public_id,
        actor_user_id,
        require_write=True,
        read_only_detail="branch_read_only",
    )
    if branch_access.branch.id != branch.id or branch_access.workspace.id != workspace.id:
        raise ApplicationError("draft_not_found", 404, detail="draft_not_found")

    if requested_branch_ref not in (None, ""):
        requested = await resolve_branch_access(
            session,
            project.id,
            requested_branch_ref,
            actor_user_id,
            require_write=False,
        )
        if requested.branch.id != branch.id:
            raise ApplicationError(
                "draft_branch_mismatch",
                409,
                detail="draft_branch_mismatch",
            )

    return ScopeDraftAccess(
        draft=record,
        project=project,
        branch=branch,
        workspace=workspace,
        actor_user_id=actor_user_id,
        delegation=resolved_delegation,
        payload=payload,
    )


def _ensure_scope_draft_operation(
    session,
    *,
    action: str,
    access: ScopeDraftAccess | ScopeDraftCreateAccess,
) -> OperationState:
    existing = session.info.get("operation")
    if existing is not None:
        return existing
    definitions = {
        "create": ("POST", "post.create_scope_generation_draft"),
        "regenerate": ("POST", "post.regenerate_scope_generation_draft"),
        "discard": ("DELETE", "delete.discard_scope_generation_draft"),
    }
    method, operation_id = definitions[action]
    project = access.project
    branch = access.branch
    workspace = access.workspace
    resource_scope = f"project={project.public_id};branch={branch.public_id}"
    operation = OperationState(
        method=method,
        path=operation_id,
        operation_id=operation_id,
        resource_scope=resource_scope,
        scope_resolved=True,
        payload={},
        actor_user_id=access.actor_user_id,
        branch_ref=branch.public_id,
        scope_project_id=project.public_id,
        target_workspace_id=workspace.id,
        write_basis=WRITE_BASIS_USER,
    )
    operation.request_hash = compute_request_hash(
        operation_id,
        resource_scope,
        {},
        None,
    )
    return attach_operation(session, operation)


async def _recheck_token(session, access_token: str | None, actor_user_id: int) -> None:
    if not access_token:
        return
    from backend.api.modules.auth_account import public as auth_account_public

    try:
        authentication = await auth_account_public.resolve_bearer_token(
            session, access_token
        )
    except Exception as error:
        raise ApplicationError(
            "delegation_revoked", 403, detail="delegation_revoked"
        ) from error
    if authentication.user.id != actor_user_id or not authentication.user.is_active:
        raise ApplicationError(
            "delegation_revoked", 403, detail="delegation_revoked"
        )


async def _recheck_create_access(
    session, access: ScopeDraftCreateAccess, access_token: str | None = None,
) -> None:
    project_ref = access.project.public_id
    branch_ref = access.branch.public_id
    if _is_memory_database(session):
        session.expire_all()
        await _recheck_token(session, access_token, access.actor_user_id)
        await authorize_scope_draft_create(
            session,
            actor_user_id=access.actor_user_id,
            project_ref=project_ref,
            branch_ref=branch_ref,
            delegation=access.delegation,
        )
        return
    async with AsyncSession(bind=session.bind, expire_on_commit=False) as check:
        await _recheck_token(check, access_token, access.actor_user_id)
        await authorize_scope_draft_create(
            check,
            actor_user_id=access.actor_user_id,
            project_ref=project_ref,
            branch_ref=branch_ref,
            delegation=access.delegation,
        )


async def _recheck_draft_access(
    session,
    *,
    actor_user_id: int,
    draft_id: str,
    delegation,
    project_internal_id: int | None,
    branch_ref: str | None,
    access_token: str | None = None,
) -> None:
    try:
        if _is_memory_database(session):
            session.expire_all()
            await _recheck_token(session, access_token, actor_user_id)
            await authorize_scope_draft_access(
                session,
                actor_user_id=actor_user_id,
                draft_id=draft_id,
                delegation=delegation,
                project_internal_id=project_internal_id,
                requested_branch_ref=branch_ref,
            )
            return
        async with AsyncSession(bind=session.bind, expire_on_commit=False) as check:
            await _recheck_token(check, access_token, actor_user_id)
            await authorize_scope_draft_access(
                check,
                actor_user_id=actor_user_id,
                draft_id=draft_id,
                delegation=delegation,
                project_internal_id=project_internal_id,
                requested_branch_ref=branch_ref,
            )
    except ApplicationError as error:
        if error.code == "draft_not_found":
            raise ScopeGenerationRunInvalidated() from error
        raise


async def create_scope_draft(
    session,
    *,
    access: ScopeDraftCreateAccess,
    commit_stage,
    service: ScopeGenerationService | None = None,
    access_token: str | None = None,
) -> dict:
    _ensure_scope_draft_operation(session, action="create", access=access)
    authorize_publish = (
        lambda: _recheck_create_access(session, access, access_token)
    )
    return await (service or ScopeGenerationService()).create_draft(
        project_id=access.project.id,
        owner_user_id=access.actor_user_id,
        session=session,
        branch_name=access.branch.name,
        head_commit_id=access.branch.head_commit_id,
        workspace_id=access.workspace.id,
        commit_stage=commit_stage,
        authorize_publish=authorize_publish,
    )


async def regenerate_scope_draft(
    session,
    *,
    actor_user_id: int,
    draft_id: str,
    user_feedback: str | None,
    commit_stage,
    branch_ref: str | None = None,
    project_internal_id: int | None = None,
    delegation=_UNSET,
    service: ScopeGenerationService | None = None,
    access_token: str | None = None,
) -> dict:
    access = await authorize_scope_draft_access(
        session,
        actor_user_id=actor_user_id,
        draft_id=draft_id,
        delegation=delegation,
        project_internal_id=project_internal_id,
        requested_branch_ref=branch_ref,
    )
    _ensure_scope_draft_operation(session, action="regenerate", access=access)
    resolved_delegation = access.delegation

    async def authorize_publish() -> None:
        await _recheck_draft_access(
            session,
            actor_user_id=actor_user_id,
            draft_id=draft_id,
            delegation=resolved_delegation,
            project_internal_id=project_internal_id,
            branch_ref=branch_ref,
            access_token=access_token,
        )

    return await (service or ScopeGenerationService()).regenerate_draft(
        draft_id=draft_id,
        owner_user_id=actor_user_id,
        user_feedback=user_feedback,
        session=session,
        commit_stage=commit_stage,
        authorize_publish=authorize_publish,
    )


async def discard_scope_draft(
    session,
    *,
    actor_user_id: int,
    draft_id: str,
    branch_ref: str | None = None,
    project_internal_id: int | None = None,
    delegation=_UNSET,
    service: ScopeGenerationService | None = None,
) -> dict:
    access = await authorize_scope_draft_access(
        session,
        actor_user_id=actor_user_id,
        draft_id=draft_id,
        delegation=delegation,
        project_internal_id=project_internal_id,
        requested_branch_ref=branch_ref,
    )
    _ensure_scope_draft_operation(session, action="discard", access=access)
    return await (service or ScopeGenerationService()).discard_draft(
        draft_id=draft_id,
        owner_user_id=actor_user_id,
        session=session,
    )


async def confirm_scope_draft(
    session,
    *,
    actor_user_id: int,
    draft_id: str,
    requested_branch_ref: str | None = None,
    project_internal_id: int | None = None,
    delegation=_UNSET,
    service: ScopeGenerationService | None = None,
) -> dict:
    """Adopt one scope draft using current principal, source branch and HEAD.

    Branch identity/workspace comes from the draft's bound workspace, while the
    current HEAD is read again inside this operation transaction.  Current
    model revision and draft HEAD are independent checks.
    """
    try:
        access = await authorize_scope_draft_access(
            session,
            actor_user_id=actor_user_id,
            draft_id=draft_id,
            delegation=delegation,
            project_internal_id=project_internal_id,
            requested_branch_ref=requested_branch_ref,
        )
    except ApplicationError as error:
        if error.code == "draft_branch_mismatch":
            raise ApplicationError(
                "draft_branch_mismatch", 400, detail="draft_branch_mismatch"
            ) from error
        raise

    branch = (
        await session.execute(
            select(RequirementBranchModel)
            .where(RequirementBranchModel.id == access.branch.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    workspace = (
        await session.execute(
            select(BranchWorkspaceModel)
            .where(BranchWorkspaceModel.id == access.workspace.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if (
        branch is None
        or workspace is None
        or branch.project_id != access.project.id
        or workspace.project_id != access.project.id
        or workspace.branch_id != branch.id
    ):
        raise ApplicationError("draft_not_found", 404, detail="draft_not_found")

    current_head_id = branch.head_commit_id
    draft_head_id = access.payload.get("head_commit_id")
    if draft_head_id != current_head_id:
        raise ApplicationError(
            "branch_drift_detected", 409, detail="branch_drift_detected"
        )

    return await (service or ScopeGenerationService()).confirm_draft(
        draft_id=draft_id,
        owner_user_id=actor_user_id,
        session=session,
        branch_name=None,
        head_commit_id=current_head_id,
        workspace_id=workspace.id,
    )
