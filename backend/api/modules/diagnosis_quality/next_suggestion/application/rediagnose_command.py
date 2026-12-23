"""Shared application command for explicit next-suggestion rediagnosis."""

from __future__ import annotations

from backend.application.background import BackgroundTaskScheduler
from backend.application.errors import ApplicationError


async def rediagnose_next_suggestion_command(
    *,
    session,
    project_public_id: str,
    branch_ref: str | None,
    stage: str,
    user_id: int,
    background_tasks: BackgroundTaskScheduler,
    delegated_connection_id: int | None = None,
    delegation=None,
    actor=None,
) -> dict:
    """Authorize, record initiator/connection, register and schedule rediagnosis.

    The scheduled work is dispatched by the caller's scheduler only after the
    job transaction has committed.  Publication permissions are rechecked by
    the perception job executor immediately before a slot is written.
    """
    from backend.api.modules.diagnosis_quality.next_suggestion.application.next_suggestion_service import (
        NextSuggestionService,
    )
    from backend.api.modules.version_control.public import resolve_branch_context
    from backend.application.access import ensure_project_role, require_project_member
    from backend.core.actor_context import ActorContext, get_current_actor, set_actor

    if delegation is None:
        access = await require_project_member(session, project_public_id, user_id)
    else:
        access = await require_project_member(
            session,
            project_public_id,
            user_id,
            delegation=delegation,
        )
    ensure_project_role(access, ["editor"])

    try:
        branch_obj, workspace, permissions = await session.run_sync(
            lambda db: resolve_branch_context(
                db, access.project.id, branch_ref, user_id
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

    if branch_obj is None or workspace is None:
        raise ApplicationError("branch_not_found", 404, "branch_not_found")
    if not permissions.get("can_write", False):
        raise ApplicationError(
            "branch_readonly_or_protected",
            403,
            "branch_readonly_or_protected",
        )

    existing_connection = (
        delegated_connection_id
        if delegated_connection_id is not None
        else session.info.get("delegated_connection_id")
    )
    if existing_connection is not None:
        session.info["delegated_connection_id"] = existing_connection
    else:
        session.info.pop("delegated_connection_id", None)

    if actor is None:
        current = get_current_actor()
        actor = (
            current
            if current.actor_type == "user" and current.user_id == user_id
            else ActorContext.user(user_id)
        )

    with set_actor(actor):
        return await NextSuggestionService().rediagnose_next_suggestion(
            project_id=access.project.id,
            stage=stage,
            session=session,
            workspace_id=workspace.id,
            background_tasks=background_tasks,
            public_project_id=access.project.public_id,
        )
