"""后台任务调度端口。

应用服务只依赖“可添加后台任务”的能力，不依赖 FastAPI 的 BackgroundTasks 类型。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol


class BackgroundTaskScheduler(Protocol):
    def add_task(self, func: Callable[..., Any], *args: Any, **kwargs: Any) -> None: ...
