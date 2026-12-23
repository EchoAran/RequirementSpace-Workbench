"""Shared finding-status command for HTTP and MCP."""

from __future__ import annotations

from backend.api.modules.diagnosis_quality.finding.application.finding_service import (
    FindingService,
)
from backend.application.access import require_project_member
from backend.application.errors import ApplicationError


async def update_finding_status_command(
    session,
    *,
    project_public_id: str,
    user_id: int,
    branch_ref: str | None,
    finding_id: str,
    status: str,
    delegation=None,
) -> dict:
    """Require membership plus a writable branch, then update the override."""
    from backend.api.modules.version_control.public import resolve_branch_context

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
            "branch_read_only",
            403,
            "Branch is read-only or protected; main branch can only be evolved via Merge Requests",
        )
    result = await FindingService().set_finding_status(
        project_id=access.project.id,
        finding_id=finding_id,
        status=status,
        session=session,
        workspace_id=workspace.id,
    )
    return result


__all__ = ["update_finding_status_command"]
