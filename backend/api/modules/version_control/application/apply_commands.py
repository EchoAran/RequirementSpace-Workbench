"""Shared apply-and-commit command returning the public ApplyAndCommitResponse."""

from __future__ import annotations

import importlib

from sqlalchemy import select

from backend.api.modules.version_control.application import (
    branch_service,
    commit_service,
)
from backend.api.modules.version_control.application.errors import (
    BranchNotFoundError,
    ProtectedBranchError,
)
from backend.api.modules.version_control.schemas import (
    ApplyAndCommitRequest,
    ApplyAndCommitResponse,
    CommitCreateRequest,
)
from backend.core.actor_context import ActorContext
from backend.database.model import BranchWorkspaceModel


async def apply_and_commit_command(
    session,
    *,
    project_id: int,
    branch_ref: str | None,
    request: ApplyAndCommitRequest,
    user_id: int,
) -> ApplyAndCommitResponse:
    apply_requirement_operations = importlib.import_module(
        "backend.api.modules.requirements_core.public"
    ).apply_requirement_operations

    branch, workspace, permissions = await session.run_sync(
        lambda db: branch_service.resolve_branch_context(
            db, project_id, branch_ref, user_id
        )
    )
    if branch is None or workspace is None:
        raise BranchNotFoundError("branch_not_found")
    if not permissions.get("can_write", False):
        raise ProtectedBranchError("branch_protected")
    outcome = await apply_requirement_operations(
        session,
        project_id=project_id,
        workspace_id=workspace.id,
        operations=request.operations,
        actor=ActorContext.user(user_id),
    )
    commit = await session.run_sync(
        lambda db: commit_service.create_commit(
            db=db,
            project_id=project_id,
            branch_ref=branch_ref,
            req=CommitCreateRequest(
                message=request.message,
                expected_head_commit_id=request.expected_head_commit_id,
                expected_head_commit_public_id=request.expected_head_commit_public_id,
                # The applied operations own the revision CAS; the commit is
                # created against the revision produced by that same operation.
                expected_model_revision=outcome.revision,
            ),
            user_id=user_id,
        )
    )
    current_revision = await session.scalar(
        select(BranchWorkspaceModel.model_revision).where(
            BranchWorkspaceModel.id == workspace.id
        )
    )
    return ApplyAndCommitResponse(
        commit=commit,
        refs=outcome.refs,
        affected=outcome.affected,
        links=outcome.links,
        model_revision=int(current_revision or request.expected_model_revision),
    )


__all__ = ["apply_and_commit_command"]
