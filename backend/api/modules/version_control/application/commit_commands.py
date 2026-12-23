"""Shared commit commands: commit/revert plus audit and MR synchronization."""

from __future__ import annotations

from backend.api.modules.version_control.application import (
    branch_service,
    commit_service,
    merge_service,
)
from backend.api.modules.version_control.audit import record_vc_event
from backend.api.modules.version_control.schemas import (
    CommitCreateRequest,
    CommitDetailResponse,
)


async def create_commit_command(
    session,
    *,
    project_id: int,
    branch_ref: str | None,
    req: CommitCreateRequest,
    user_id: int,
) -> CommitDetailResponse:
    result = await session.run_sync(
        lambda db: commit_service.create_commit(
            db=db,
            project_id=project_id,
            branch_ref=branch_ref,
            req=req,
            user_id=user_id,
        )
    )
    await record_vc_event(
        session=session,
        project_id=project_id,
        action_type="create_commit",
        summary=f"提交: {req.message[:80]}",
        target_type="commit",
        target_id=result.public_id,
    )
    # Refresh related merge requests in the same transaction as the commit.
    branch_obj, _, _ = await session.run_sync(
        lambda db: branch_service.resolve_branch_context(
            db, project_id, branch_ref, user_id
        )
    )
    if branch_obj and branch_obj.id:
        await session.run_sync(
            lambda db: merge_service.sync_mrs_on_branch_commit(
                db, project_id, branch_obj.id
            )
        )
    return result


async def revert_commit_command(
    session,
    *,
    project_id: int,
    branch_ref: str,
    commit_ref: str,
    message: str | None,
    user_id: int,
) -> CommitDetailResponse:
    result = await session.run_sync(
        lambda db: commit_service.revert_commit(
            db=db,
            project_id=project_id,
            branch_ref=branch_ref,
            target_commit_ref=commit_ref,
            user_id=user_id,
            custom_message=message,
        )
    )
    await record_vc_event(
        session=session,
        project_id=project_id,
        action_type="commit_reverted",
        summary=f"回滚提交到: {commit_ref[:8]}",
        target_type="commit",
        target_id=result.public_id,
        payload={"branch": branch_ref, "reverted_to_commit": commit_ref},
    )
    return result


__all__ = ["create_commit_command", "revert_commit_command"]
