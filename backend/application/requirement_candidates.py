"""类型化操作候选：提交、读取、预览与采纳。

候选只是待采纳的操作集合：预览在同一条领域执行链上试运行并回滚，采纳在取得候选组
写顺序后重新校验候选状态与基础修订，再把同一组操作交给需求模型执行链落库。候选、
预览与采纳都不自行推进模型修订——修订归属由共同提交边界处理。
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import selectinload

from backend.api.modules.requirements_core.ports import (
    apply_requirement_operations,
    normalize_requirement_operations,
    preview_requirement_operations,
)
from backend.application.errors import ApplicationError
from backend.application.operations import is_write_contention, replay_if_recorded
from backend.database.model import (
    AuditLogModel,
    BranchWorkspaceModel,
    ChoiceGroupModel,
    ChoiceModel,
)

OPERATIONS_APPLY_MODE = "operations"
OPERATIONS_DRAFT_TYPE = "requirement_operations"
_CONFIRMATION_STATUS = "ai_assumption"


@dataclass(frozen=True)
class OperationsCandidateRequest:
    title: str
    rationale: str = ""
    operations: list[dict] = field(default_factory=list)
    base_revision: int | None = None
    source: dict | None = None
    assertions: list[dict] = field(default_factory=list)
    generation_type: str | None = None
    source_type: str | None = None
    source_id: str | None = None
    origin_endpoint: str | None = None


def _now() -> datetime:
    return datetime.now(UTC)


def _operations_summary(operations: list[dict]) -> dict:
    by_op: Counter[str] = Counter()
    by_kind: Counter[str] = Counter()
    for operation in operations:
        by_op[str(operation.get("op"))] += 1
        by_kind[str(operation.get("kind"))] += 1
    return {
        "operation_count": len(operations),
        "by_op": dict(by_op),
        "by_kind": dict(by_kind),
    }


def _context_hash(operations: list[dict], base_revision: int | None) -> str:
    material = json.dumps(
        {"operations": operations, "base_revision": base_revision},
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


async def _workspace_revision(session, workspace_id: int) -> int | None:
    return await session.scalar(
        select(BranchWorkspaceModel.model_revision).where(
            BranchWorkspaceModel.id == workspace_id
        )
    )


async def load_scoped_choice(session, *, project_id: int, workspace_id: int, choice_id: int):
    """候选与候选组必须同时属于当前项目与目标工作区。"""
    choice = await session.scalar(
        select(ChoiceModel)
        .where(ChoiceModel.id == choice_id)
        .options(selectinload(ChoiceModel.choice_group))
        .execution_options(populate_existing=True)
    )
    if choice is None:
        raise ApplicationError(
            "choice_not_found", 404, detail={"code": "choice_not_found"}
        )
    group = choice.choice_group
    if (
        group is None
        or group.project_id != project_id
        or group.workspace_id != workspace_id
    ):
        raise ApplicationError(
            "choice_not_found", 404, detail={"code": "choice_not_found"}
        )
    return choice, group


async def submit_operations_candidate(
    session,
    *,
    project_id: int,
    workspace_id: int,
    request: OperationsCandidateRequest,
) -> ChoiceGroupModel:
    """保存一项外部候选：记录类型化操作、基础修订、内容依据与来源。"""
    operations = normalize_requirement_operations(request.operations)
    base_revision = (
        request.base_revision
        if request.base_revision is not None
        else await _workspace_revision(session, workspace_id)
    )
    summary = _operations_summary(operations)
    group = ChoiceGroupModel(
        project_id=project_id,
        workspace_id=workspace_id,
        status="open",
        selection_mode="single",
        generation_type=request.generation_type or OPERATIONS_APPLY_MODE,
        source_type=request.source_type,
        source_id=request.source_id,
        origin_endpoint=request.origin_endpoint,
        candidate_count=1,
        success_count=1,
        failure_count=0,
        context_hash=_context_hash(operations, base_revision),
        status_detail={"summary": summary},
    )
    session.add(group)
    await session.flush()
    session.add(
        ChoiceModel(
            choice_group_id=group.id,
            workspace_id=workspace_id,
            title=request.title,
            rationale=request.rationale,
            status="candidate",
            patch={},
            payload={
                "operations": operations,
                "base_revision": base_revision,
                "source": request.source,
                "assertions": request.assertions,
            },
            draft_type=OPERATIONS_DRAFT_TYPE,
            apply_mode=OPERATIONS_APPLY_MODE,
            preview={"summary": summary, "base_revision": base_revision},
            validation_report={"valid": True, "operations": summary["operation_count"]},
        )
    )
    await session.flush()
    return group


async def preview_operations_candidate(
    session,
    *,
    project_id: int,
    workspace_id: int,
    choice_id: int,
) -> dict:
    """试运行候选操作：返回差异、读写范围、结构验证与影响，模型保持不变。"""
    choice, _group = await load_scoped_choice(
        session, project_id=project_id, workspace_id=workspace_id, choice_id=choice_id
    )
    if choice.apply_mode != OPERATIONS_APPLY_MODE:
        raise ApplicationError(
            "unsupported_choice_apply_mode",
            400,
            detail={
                "code": "unsupported_choice_apply_mode",
                "apply_mode": choice.apply_mode,
            },
        )
    payload = choice.payload or {}
    operations = payload.get("operations") or []
    base_revision = payload.get("base_revision")
    revision_before = await _workspace_revision(session, workspace_id)
    outcome = await preview_requirement_operations(
        session,
        project_id=project_id,
        workspace_id=workspace_id,
        operations=operations,
        confirmation_status=_CONFIRMATION_STATUS,
    )
    return {
        "choice_id": choice.id,
        "model_revision": revision_before,
        "base_revision": base_revision,
        "valid": True,
        "operations": operations,
        "refs": outcome.refs,
        "changes": outcome.affected,
        "links": outcome.links,
        "impact": _operations_summary(operations),
        # 读范围来自本次解析到的目标，写范围来自实际登记的影响集合。
        "read_scope": sorted(outcome.reads),
        "write_scope": sorted({str(item["kind"]) for item in outcome.affected}),
        "assumptions": payload.get("assertions") or [],
        "pending": [],
    }


async def accept_operations_candidate(
    session,
    *,
    project_id: int,
    workspace_id: int,
    choice_id: int,
    accepted_by_user_id: int | None = None,
) -> dict:
    """采纳候选：先取候选组写顺序，再校验状态与基础修订，最后应用同一组操作。"""
    choice, group = await load_scoped_choice(
        session, project_id=project_id, workspace_id=workspace_id, choice_id=choice_id
    )
    if choice.apply_mode != OPERATIONS_APPLY_MODE:
        raise ApplicationError(
            "unsupported_choice_apply_mode",
            400,
            detail={
                "code": "unsupported_choice_apply_mode",
                "apply_mode": choice.apply_mode,
            },
        )

    await _begin_write_transaction(session, group.id)
    # 取得写顺序后先按共同合同判定回执：同键等价重发返回首次成功结果，同键换载荷是冲突。
    operation = session.info.get("operation")
    if operation is not None:
        await replay_if_recorded(session, operation)
    # 再读取权威状态：同一组的不同候选并发采纳只会有一份结果。
    choice, group = await load_scoped_choice(
        session, project_id=project_id, workspace_id=workspace_id, choice_id=choice_id
    )
    if group.status != "open":
        raise ApplicationError(
            "choice_group_already_resolved",
            409,
            detail={"code": "choice_group_already_resolved"},
        )
    if choice.status != "candidate":
        raise ApplicationError(
            "choice_already_resolved",
            409,
            detail={"code": "choice_already_resolved", "status": choice.status},
        )

    claimed = await session.execute(
        update(ChoiceGroupModel)
        .where(
            ChoiceGroupModel.id == group.id,
            ChoiceGroupModel.status == "open",
        )
        .values(status="resolved")
    )
    if claimed.rowcount != 1:
        raise ApplicationError(
            "choice_group_already_resolved",
            409,
            detail={"code": "choice_group_already_resolved"},
        )

    payload = choice.payload or {}
    base_revision = payload.get("base_revision")
    current_revision = await _workspace_revision(session, workspace_id)
    if base_revision is not None and current_revision != base_revision:
        raise ApplicationError(
            "revision_conflict",
            409,
            detail={
                "code": "revision_conflict",
                "expected": base_revision,
                "current": current_revision,
            },
        )

    outcome = await apply_requirement_operations(
        session,
        project_id=project_id,
        workspace_id=workspace_id,
        operations=payload.get("operations") or [],
        confirmation_status=_CONFIRMATION_STATUS,
    )

    choice.status = "accepted"
    siblings = await session.execute(
        select(ChoiceModel).where(
            ChoiceModel.choice_group_id == group.id,
            ChoiceModel.id != choice.id,
        )
    )
    for sibling in siblings.scalars().all():
        sibling.status = "rejected"

    session.add(
        AuditLogModel(
            project_id=project_id,
            action_type="accept_choice",
            actor_user_id=accepted_by_user_id,
            summary=f"采纳操作候选: {choice.title}",
            target_type="choice",
            target_id=str(choice.id),
            payload={
                "choice_id": str(choice.id),
                "apply_mode": OPERATIONS_APPLY_MODE,
                "context_hash": group.context_hash,
                "base_revision": base_revision,
                "model_revision": outcome.revision,
                "operations": _operations_summary(payload.get("operations") or []),
                "affected": outcome.affected,
                "refs": outcome.refs,
            },
        )
    )
    await session.flush()
    return {
        "message": "choice_accepted",
        "choice_id": choice.id,
        "status": "accepted",
        "resolved_issue_ids": [],
        "remaining_issue_ids": [],
        "new_issue_ids": [],
        "partially_resolved": False,
        "is_stale": False,
        "stale_reason": None,
        "apply_behavior": OPERATIONS_APPLY_MODE,
        "apply_behavior_description": "按类型化操作应用到目标工作区",
    }


async def _take_write_order(session, group_id: int) -> None:
    """只取写顺序，不改任何事实：不改变候选组的状态与时间戳。"""
    await session.execute(
        text("UPDATE choice_groups SET status = status WHERE id = :group_id"),
        {"group_id": group_id},
    )


async def _begin_write_transaction(session, group_id: int) -> None:
    """在读入候选权威状态之前确定写事务顺序，且不结束调用方事务。"""
    try:
        await _take_write_order(session, group_id)
    except OperationalError as error:
        if not is_write_contention(error):
            raise
        sync_session = session.sync_session
        if sync_session.new or sync_session.dirty or sync_session.deleted:
            raise ApplicationError("write_contention", 503) from error
        await session.rollback()
        try:
            await _take_write_order(session, group_id)
        except OperationalError as retry_error:
            if not is_write_contention(retry_error):
                raise
            raise ApplicationError("write_contention", 503) from retry_error
