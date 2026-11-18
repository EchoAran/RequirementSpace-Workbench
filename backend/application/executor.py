"""共享应用操作执行器：一次业务命令一个事务。

长任务（如 Scope 生成）通过显式 ``commit_stage`` 分阶段提交，不把外部模型调用包进长事务。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import TypeVar

from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.errors import ApplicationError
from backend.database.database import AsyncSessionLocal

T = TypeVar("T")


class ApplicationExecutor:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def execute(
        self,
        operation: Callable[[], Awaitable[T]],
    ) -> T:
        """执行一次公开业务操作。

        公开操作必须已登记操作上下文（动作码、资源范围、前置修订）：版本、幂等与
        活动合同由该上下文承载。缺少上下文说明调用方绕过了共同入口，明确拒绝而不是
        按普通 Session 静默提交。
        """
        if self._session.info.get("operation") is None:
            raise ApplicationError(
                "write_operation_required",
                500,
                detail={
                    "code": "write_operation_required",
                    "reason": "public operations must register an operation context",
                },
            )
        try:
            result = await operation()
            await self._session.commit()
        except Exception:
            await self._session.rollback()
            raise
        return result

    async def commit_stage(self) -> None:
        """仅供声明的长任务在阶段边界提交，不是通用补丁入口。"""
        operation = self._session.info.get("operation")
        if operation is None:
            await self._session.commit()
            return
        deferred = operation.defer_commit
        operation.defer_commit = False
        operation.in_stage_commit = True
        try:
            await self._session.commit()
        finally:
            operation.in_stage_commit = False
            operation.defer_commit = deferred


@asynccontextmanager
async def application_session() -> AsyncIterator[AsyncSession]:
    async with AsyncSessionLocal() as session:
        yield session


async def run_command(
    operation: Callable[[AsyncSession], Awaitable[T]],
) -> T:
    async with application_session() as session:
        return await ApplicationExecutor(session).execute(lambda: operation(session))
