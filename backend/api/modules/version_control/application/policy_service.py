"""Shared merge-policy management command for HTTP and MCP."""

from __future__ import annotations

from backend.application.access import ensure_project_role, require_project_member
from backend.application.errors import ApplicationError
from backend.core.actor_context import ActorContext
from backend.services.audit_service import AuditService


async def _manager_access(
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
    ensure_project_role(access, ["admin"])
    return access


async def update_merge_policy_command(
    session,
    *,
    project_public_id: str,
    user_id: int,
    policy: str,
    expected_policy_revision: int,
    delegation=None,
) -> dict:
    """Validate policy revision, authorize owner/admin and audit the update."""
    if policy not in {"owner_managed", "independent_review"}:
        raise ApplicationError("invalid_merge_policy", 400, policy)
    access = await _manager_access(
        session,
        project_public_id=project_public_id,
        user_id=user_id,
        delegation=delegation,
    )
    project = access.project
    current = int(project.policy_revision or 1)
    if current != expected_policy_revision:
        raise ApplicationError(
            "policy_revision_changed",
            409,
            detail={
                "code": "policy_revision_changed",
                "current_policy_revision": current,
            },
        )
    project.merge_policy = policy
    project.policy_revision = current + 1
    await AuditService().record(
        session=session,
        project_id=project.id,
        action_type="merge_policy_updated",
        summary=f"合并策略更新为 {policy}",
        target_type="project",
        target_id=project.public_id,
        actor=ActorContext(
            actor_type="user",
            user_id=user_id,
            source="api_request",
        ),
        payload={
            "policy": policy,
            "policy_revision": project.policy_revision,
        },
    )
    return {
        "policy": project.merge_policy,
        "policy_revision": project.policy_revision,
    }


__all__ = ["update_merge_policy_command"]
