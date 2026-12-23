"""建项草稿的原子认领与解析结果收敛。

一个创建前草稿（建项草稿或建项选择组）最多落地一组项目资源：请求在取得写事务之后读取
草稿的权威状态，再做条件更新取得所有权；成功的请求继续初始化并把结果写回同一行，其他
请求按已落地的终态判定。接受与暂缓共用同一份认领，因此二者争用时只有一个会真正建项。

写事务由建项写入口在读取之前建立（先做一次不改事实的条件写），所以同一草稿的并发请求由
数据库排成序列：后到者等待先到者提交，随后直接读到同一终态并返回同一成功结果；先到者
回滚时后到者取得认领。等价请求因此不需要客户端重试，也不存在轮询等待。

终态由「解析类别 + 业务目标」共同判定：同一目标的接受收敛到原成功，不同候选或相反
类别是明确的冲突；已丢弃的草稿不再被接受。
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select, text, update
from sqlalchemy.exc import OperationalError

from backend.application.errors import ApplicationError
from backend.application.operations import is_write_contention
from backend.database.model import GenerativeDraftModel, beijing_now

RESOLUTION_ACCEPTED = "accepted"
RESOLUTION_DEFERRED = "deferred"

_KIND_CONFLICT_DEFAULT = "draft_resolution_conflict"


@dataclass(frozen=True)
class CreationResolution:
    kind: str
    subject_id: str | None
    result: dict


async def claim_creation_draft(
    session,
    draft_id: str,
    owner_user_id: int,
    *,
    kind: str,
    subject_id: str | None = None,
    kind_conflict_code: str = _KIND_CONFLICT_DEFAULT,
    verify_subject=None,
) -> CreationResolution | None:
    """取得草稿所有权；返回 ``None`` 表示由本次请求落地结果。

    调用方事务就是认领事务：不结束、不丢弃调用方已执行的写入。写顺序由建项入口在读取
    草稿之前取得：已写过的事务直接沿用其写锁，只有写锁在别人手里时才结束本事务的只读
    快照并按写顺序重新进入，后到者因此在数据库写序列上等待先到者提交，随后读到同一
    终态；先到者回滚时后到者取得认领。这里只做条件更新、不做等价更新，因此成功重放
    不会改动草稿行的事实与时间戳。

    ``verify_subject`` 在拿到权威快照后立即校验引用本身，因此无效引用得到 404，
    而不是被当成"不同目标"的冲突。
    """
    await _begin_write_transaction(session, draft_id, owner_user_id)
    row = await _read_draft_state(session, draft_id, owner_user_id)
    if row is None:
        raise ApplicationError("draft_not_found", 404)
    if verify_subject is not None:
        verify_subject(row.payload)
    _reject_discarded(row.payload)
    if row.resolved_at is not None:
        return _resolve_terminal(
            row,
            kind=kind,
            subject_id=subject_id,
            kind_conflict_code=kind_conflict_code,
        )

    claimed = await session.execute(
        update(GenerativeDraftModel)
        .where(
            GenerativeDraftModel.draft_id == draft_id,
            GenerativeDraftModel.owner_user_id == owner_user_id,
            GenerativeDraftModel.resolved_at.is_(None),
        )
        .values(resolved_at=beijing_now())
    )
    if claimed.rowcount == 1:
        return None
    # 未串行化的调用方可能在条件更新前被他人提交抢先：按已落地终态判定。
    row = await _read_draft_state(session, draft_id, owner_user_id)
    if row is None:
        raise ApplicationError("draft_not_found", 404)
    return _resolve_terminal(
        row,
        kind=kind,
        subject_id=subject_id,
        kind_conflict_code=kind_conflict_code,
    )


async def require_unresolved_draft(session, draft_id: str, owner_user_id: int) -> None:
    """其他解析写入前的判定：已解析或已丢弃的草稿不再接受第二种终态。

    判定与接受、暂缓共用同一写事务顺序：终态在取得写顺序之后才读取，先提交的接受或
    暂缓因此在这里得到明确冲突，而不是被后到的丢弃覆盖。
    """
    await _begin_write_transaction(session, draft_id, owner_user_id)
    row = await _read_draft_state(session, draft_id, owner_user_id)
    if row is None:
        raise ApplicationError("draft_not_found", 404)
    _reject_discarded(row.payload)
    if row.resolved_at is not None:
        raise ApplicationError(
            "draft_already_resolved",
            409,
            detail={"code": "draft_already_resolved"},
        )


async def _begin_write_transaction(session, draft_id: str, owner_user_id: int) -> None:
    """在读入草稿之前确定写事务顺序，且不结束调用方事务。

    写顺序由一次不改事实的条件写取得：本事务已经写过时写锁就在自己手里，这次写入直接
    成功，调用方经 ORM、文本 DML 或同步 DML 已执行的写入都随同一事务提交。只有本事务
    仍只是读快照、写锁被另一事务持有时，数据库才拒绝升级；那时事务内不可能已有写入
    （写事务会持锁到提交），结束只读快照并按写顺序重新进入才不会丢弃任何事实。
    """
    try:
        await _take_write_order(session, draft_id, owner_user_id)
    except OperationalError as error:
        if not is_write_contention(error):
            raise
        sync_session = session.sync_session
        if sync_session.new or sync_session.dirty or sync_session.deleted:
            # 尚未落盘的 ORM 变更无法随快照重建：整体显式失败，不静默丢弃。
            raise ApplicationError("write_contention", 503) from error
        await session.rollback()
        try:
            await _take_write_order(session, draft_id, owner_user_id)
        except OperationalError as retry_error:
            if not is_write_contention(retry_error):
                raise
            # 先到者持有的写事务超过数据库等待窗口：交回可重试的竞争状态。
            raise ApplicationError("write_contention", 503) from retry_error


async def _take_write_order(session, draft_id: str, owner_user_id: int) -> None:
    """只取写顺序，不改任何事实：认领与重放都不会改动草稿行的时间戳与载荷。"""
    await session.execute(
        text(
            "UPDATE generative_drafts SET resolved_at = resolved_at "
            "WHERE draft_id = :draft_id AND owner_user_id = :owner_user_id"
        ),
        {"draft_id": draft_id, "owner_user_id": owner_user_id},
    )


async def _read_draft_state(session, draft_id: str, owner_user_id: int):
    """读取草稿的权威状态；写事务已确定时该结果不会被并发改动。"""
    return (
        await session.execute(
            select(
                GenerativeDraftModel.resolved_at,
                GenerativeDraftModel.resolution_payload,
                GenerativeDraftModel.payload,
            ).where(
                GenerativeDraftModel.draft_id == draft_id,
                GenerativeDraftModel.owner_user_id == owner_user_id,
            )
        )
    ).first()


def _reject_discarded(payload: dict | None) -> None:
    if isinstance(payload, dict) and payload.get("status") == "discarded":
        raise ApplicationError(
            "draft_discarded",
            409,
            detail={"code": "draft_discarded"},
        )


def _resolve_terminal(
    row,
    *,
    kind: str,
    subject_id: str | None,
    kind_conflict_code: str,
) -> CreationResolution:
    resolution = row.resolution_payload
    if resolution is None:
        # 认领与终态在同一事务写入，等待过写事务后仍缺终态说明数据不可判定。
        raise ApplicationError(
            "draft_resolution_unavailable",
            409,
            detail={"code": "draft_resolution_unavailable"},
        )
    if resolution.get("kind") != kind:
        raise ApplicationError(
            kind_conflict_code,
            409,
            detail={
                "code": kind_conflict_code,
                "resolved_kind": resolution.get("kind"),
                "requested_kind": kind,
            },
        )
    if resolution.get("subject_id") != subject_id:
        raise ApplicationError(
            "draft_resolution_conflict",
            409,
            detail={
                "code": "draft_resolution_conflict",
                "resolved_subject_id": resolution.get("subject_id"),
                "requested_subject_id": subject_id,
            },
        )
    return CreationResolution(
        kind=kind,
        subject_id=subject_id,
        result=dict(resolution["result"]),
    )


def creation_resolution_hook(
    draft_id: str,
    owner_user_id: int,
    *,
    kind: str,
    subject_id: str | None,
    result: dict,
):
    """提交边界内的终态写入：活动事件落盘后补上游标，再写回草稿解析结果。

    与幂等回执同事务：重放读到的是同一次建项的修订与游标，不会随后续编辑漂移。
    """

    def hook(session, operation) -> None:
        from backend.api.modules.project_lifecycle.application.provision_service import (
            apply_activity_cursor,
            branch_activity_cursor,
        )

        apply_activity_cursor(
            operation,
            result,
            branch_activity_cursor(session, result["editable_branch_id"]),
        )
        session.execute(
            update(GenerativeDraftModel)
            .where(
                GenerativeDraftModel.draft_id == draft_id,
                GenerativeDraftModel.owner_user_id == owner_user_id,
            )
            .values(
                resolution_payload={
                    "kind": kind,
                    "subject_id": subject_id,
                    "result": result,
                }
            )
        )

    return hook


async def require_open_draft(session, draft_id: str, owner_user_id: int) -> None:
    """终态草稿不再重新生成：重新生成会覆盖可判定的解析事实。"""
    resolved_at = await session.scalar(
        select(GenerativeDraftModel.resolved_at).where(
            GenerativeDraftModel.draft_id == draft_id,
            GenerativeDraftModel.owner_user_id == owner_user_id,
        )
    )
    if resolved_at is not None:
        raise ApplicationError("draft_already_resolved", 409)


async def load_draft_payload(session, draft_id: str, owner_user_id: int) -> dict:
    payload = await session.scalar(
        select(GenerativeDraftModel.payload).where(
            GenerativeDraftModel.draft_id == draft_id,
            GenerativeDraftModel.owner_user_id == owner_user_id,
        )
    )
    if payload is None:
        raise ApplicationError("draft_not_found", 404)
    return dict(payload)


async def load_draft(session, draft_id: str, owner_user_id: int):
    """读取草稿的类型列与载荷；类型以行上的列事实为准。"""
    row = (
        await session.execute(
            select(
                GenerativeDraftModel.draft_type,
                GenerativeDraftModel.payload,
            ).where(
                GenerativeDraftModel.draft_id == draft_id,
                GenerativeDraftModel.owner_user_id == owner_user_id,
            )
        )
    ).first()
    if row is None:
        raise ApplicationError("draft_not_found", 404)
    return row[0], dict(row[1])


async def save_draft_payload(
    session,
    draft_id: str,
    owner_user_id: int,
    payload: dict,
) -> None:
    """更新已存在草稿的载荷，保留本次解析的认领与结果列。"""
    await session.execute(
        update(GenerativeDraftModel)
        .where(
            GenerativeDraftModel.draft_id == draft_id,
            GenerativeDraftModel.owner_user_id == owner_user_id,
        )
        .values(payload=payload)
    )
