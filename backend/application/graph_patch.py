"""requirements_core 数据库 patch 应用能力的消费端口。

patch 执行属于 requirements_core 的应用能力；候选与问题修复等上层模块只依赖此协议，
由组合根在启动时注册具体实现，避免模块间形成循环依赖。
"""

from __future__ import annotations

from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession


class GraphPatchApplier(Protocol):
    async def apply_patch(
        self,
        project_id: int,
        patch: dict,
        session: AsyncSession,
        workspace_id: int,
    ) -> None: ...


_applier: GraphPatchApplier | None = None


def set_graph_patch_applier(applier: GraphPatchApplier) -> None:
    global _applier
    _applier = applier


def get_graph_patch_applier() -> GraphPatchApplier:
    if _applier is None:
        raise RuntimeError(
            "GraphPatchApplier has not been registered! Please call set_graph_patch_applier() at startup."
        )
    return _applier
