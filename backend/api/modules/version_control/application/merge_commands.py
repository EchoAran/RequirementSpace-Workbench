"""Shared merge-request create/merge commands with canonical responses and audit."""

from __future__ import annotations

import time

from backend.api.modules.version_control.application import (
    merge_execution,
    merge_service,
)
from backend.api.modules.version_control.audit import record_vc_event
from backend.api.modules.version_control.schemas import (
    MergeRequestCreateRequest,
    MergeRequestDetailResponse,
    MergeRequestPayload,
    MergeResponse,
)


async def create_merge_request_command(
    session,
    *,
    project_id: int,
    req: MergeRequestCreateRequest,
    user_id: int,
) -> MergeRequestDetailResponse:
    result = await session.run_sync(
        lambda db: merge_service.create_merge_request(
            db=db,
            project_id=project_id,
            req=req,
            user_id=user_id,
        )
    )
    await record_vc_event(
        session=session,
        project_id=project_id,
        action_type="merge_request_created",
        summary=f"创建 MR: {req.title}",
        target_type="merge_request",
        target_id=result.public_id,
    )
    return result


async def merge_merge_request_command(
    session,
    *,
    project_id: int,
    mr_ref: str,
    req: MergeRequestPayload,
    user_id: int,
) -> MergeResponse:
    started = time.perf_counter()
    result = await session.run_sync(
        lambda db: merge_execution.perform_merge(
            db=db,
            project_id=project_id,
            mr_ref=mr_ref,
            req=req,
            user_id=user_id,
        )
    )
    await record_vc_event(
        session=session,
        project_id=project_id,
        action_type="merge_request_merged",
        summary=f"合并 MR: {mr_ref}",
        target_type="merge_request",
        target_id=mr_ref,
        payload={
            "duration_ms": int((time.perf_counter() - started) * 1000),
            "resolution_count": len(req.resolutions or []),
        },
    )
    return result


__all__ = ["create_merge_request_command", "merge_merge_request_command"]
