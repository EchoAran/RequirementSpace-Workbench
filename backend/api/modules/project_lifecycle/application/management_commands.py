"""Shared project-management commands for HTTP and MCP."""

from __future__ import annotations

from backend.application.access import ensure_project_role, require_project_member
from backend.application.errors import ApplicationError
from backend.api.modules.project_lifecycle.application.project_service import ProjectService


async def _member_access(
    session,
    *,
    project_public_id: str,
    user_id: int,
    delegation=None,
):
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
    return access


async def transition_project_stage_command(
    session,
    *,
    project_public_id: str,
    user_id: int,
    action: str,
    force: bool = False,
    branch_ref: str | None = None,
    delegation=None,
):
    """Authorize editor+ then run the shared stage transition command."""
    access = await _member_access(
        session,
        project_public_id=project_public_id,
        user_id=user_id,
        delegation=delegation,
    )
    ensure_project_role(access, ["editor"])
    return await ProjectService().stage_transition(
        access.project.id,
        action,
        force,
        session,
        operator_id=user_id,
        branch_ref=branch_ref,
    )


async def delete_perception_slot_command(
    session,
    *,
    project_public_id: str,
    user_id: int,
    branch_ref: str | None = None,
    delegation=None,
):
    """Require editor+ and a writable branch, then delete the slot."""
    from backend.api.modules.version_control.public import resolve_branch_context

    access = await _member_access(
        session,
        project_public_id=project_public_id,
        user_id=user_id,
        delegation=delegation,
    )
    ensure_project_role(access, ["editor"])
    try:
        _branch, workspace, permissions = await session.run_sync(
            lambda db: resolve_branch_context(
                db,
                access.project.id,
                branch_ref,
                user_id,
            )
        )
    except PermissionError as error:
        raise ApplicationError(
            "branch_forbidden", 403, "Branch is protected or read-only"
        ) from error
    except ValueError as error:
        message = str(error)
        lowered = message.lower()
        if "not found" in lowered or "not_found" in lowered:
            raise ApplicationError("branch_not_found", 404, message) from error
        if "protected" in lowered or "cannot_write" in lowered or "permission" in lowered:
            raise ApplicationError(
                "branch_forbidden", 403, "Branch is protected or read-only"
            ) from error
        raise ApplicationError("invalid_branch", 400, message) from error
    if workspace is None:
        raise ApplicationError("branch_not_found", 404, "branch_not_found")
    if not permissions.get("can_write", False):
        raise ApplicationError(
            "branch_forbidden", 403, "Branch is protected or read-only"
        )
    return await ProjectService().delete_perception_slot(
        access.project.id,
        session,
        workspace.id,
    )


__all__ = [
    "delete_perception_slot_command",
    "transition_project_stage_command",
]
