"""范围写入的应用命令。

与 HTTP 请求 DTO 分开：普通 Scope 更新只开放状态、理由与正负摘要；生成结果与候选采纳
还要写入正负图片和 Kano 分类，这些字段不进公开更新契约，只由共同执行链以内部命令写入。
"""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class ScopeUpsertCommand:
    status: str
    reason: str = ""
    positive_summary: str | None = None
    negative_summary: str | None = None
    last_seen_updated_at: datetime | None = None
    # 图片与 Kano 分类：None 表示本次不改动，空串表示清空。
    positive_picture_base64: str | None = None
    negative_picture_base64: str | None = None
    kano_category: str | None = None
    kano_category_name: str | None = None
