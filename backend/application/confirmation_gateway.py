"""A05 确认动作的公共应用端口。

requirements_core 与 collaboration 各自拥有 HTTP/应用入口；共同执行器只需要“记录直接
确认”和“内容变化失效”两个能力。通过 backend.application 的端口调用，避免两个 API
模块互相依赖形成环。
"""

from __future__ import annotations


async def record_direct_confirmation(session, **kwargs):
    from backend.api.modules.collaboration.public import (
        record_direct_confirmation as _record,
    )

    return await _record(session, **kwargs)


async def mark_needs_confirmation_and_invalidate(session, **kwargs):
    from backend.api.modules.collaboration.public import (
        mark_needs_confirmation_and_invalidate as _mark,
    )

    return await _mark(session, **kwargs)


async def invalidate_stale_confirmations(session, **kwargs):
    from backend.api.modules.collaboration.public import (
        invalidate_stale_confirmations as _invalidate,
    )

    return await _invalidate(session, **kwargs)


async def invalidate_stale_open_tasks(session, **kwargs):
    from backend.api.modules.collaboration.public import (
        invalidate_stale_open_tasks as _invalidate,
    )

    return await _invalidate(session, **kwargs)
