"""与 HTTP 无关的业务错误。

应用服务只抛 ``ApplicationError``；HTTP 适配层在 ``backend.main`` 统一转换为响应。
"""

from __future__ import annotations


class ApplicationError(Exception):
    def __init__(
        self,
        code: str,
        status_code: int = 400,
        detail: object | None = None,
    ) -> None:
        self.code = code
        self.status_code = status_code
        self.detail = detail if detail is not None else code
        super().__init__(self.detail)
