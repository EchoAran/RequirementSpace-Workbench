"""Shared branch commands: creation plus the same audit record for every entry."""

from __future__ import annotations

from backend.api.modules.version_control.application import branch_service
from backend.api.modules.version_control.audit import record_vc_event
from backend.api.modules.version_control.schemas import (
    BranchCreateRequest,
    BranchDetailResponse,
    BranchUpdateRequest,
)


async def create_branch_command(
    session,
    *,
    project_id: int,
    req: BranchCreateRequest,
    user_id: int,
) -> BranchDetailResponse:
    result = await session.run_sync(
        lambda db: branch_service.create_branch(
            db=db,
            project_id=project_id,
            req=req,
            user_id=user_id,
        )
    )
    await record_vc_event(
        session=session,
        project_id=project_id,
        action_type="create_branch",
        summary=f"创建分支: {req.name}",
        target_type="branch",
        target_id=result.public_id,
    )
    return result


async def rename_branch_command(
    session,
    *,
    project_id: int,
    branch_ref: str,
    req: BranchUpdateRequest,
    user_id: int,
) -> BranchDetailResponse:
    result = await session.run_sync(
        lambda db: branch_service.rename_branch(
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
        action_type="rename_branch",
        summary=f"重命名分支: {branch_ref} → {req.name}",
        target_type="branch",
        target_id=result.public_id,
    )
    return result


async def transfer_branch_responsibility_command(
    session,
    *,
    project_id: int,
    branch_ref: str,
    responsible_user_id: int,
    user_id: int,
) -> BranchDetailResponse:
    return await session.run_sync(
        lambda db: branch_service.transfer_branch_responsibility(
            db=db,
            project_id=project_id,
            branch_ref=branch_ref,
            responsible_user_id=responsible_user_id,
            user_id=user_id,
        )
    )


async def delete_branch_command(
    session,
    *,
    project_id: int,
    branch_ref: str,
    user_id: int,
) -> dict:
    result = await session.run_sync(
        lambda db: branch_service.delete_branch(
            db=db,
            project_id=project_id,
            branch_ref=branch_ref,
            user_id=user_id,
        )
    )
    await record_vc_event(
        session=session,
        project_id=project_id,
        action_type="delete_branch",
        summary=f"删除分支: {branch_ref}",
        target_type="branch",
        target_id=branch_ref,
    )
    return result


__all__ = [
    "create_branch_command",
    "rename_branch_command",
    "transfer_branch_responsibility_command",
    "delete_branch_command",
]
