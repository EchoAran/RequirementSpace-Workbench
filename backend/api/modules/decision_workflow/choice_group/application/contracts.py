"""候选确认/拒绝/丢弃的中立业务命令与结果。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from pydantic import BaseModel, Field


class AcceptChoiceCommand(BaseModel):
    project_id: int
    choice_id: int
    workspace_id: int
    force: bool = False
    expected_workspace_version: str | int | None = None
    accepted_by_user_id: int | None = None


class RejectChoiceCommand(BaseModel):
    project_id: int
    choice_id: int
    workspace_id: int


class DiscardChoiceGroupCommand(BaseModel):
    project_id: int
    group_id: int
    workspace_id: int


@dataclass(frozen=True)
class AcceptChoiceRequest:
    """带公开标识的应用入口命令；项目与分支在入口内解析。"""

    project_public_id: str
    branch_ref: str | None
    choice_id: int
    force: bool = False
    expected_workspace_version: str | int | None = None


@dataclass(frozen=True)
class RejectChoiceRequest:
    project_public_id: str
    branch_ref: str | None
    choice_id: int


@dataclass(frozen=True)
class DiscardChoiceGroupRequest:
    project_public_id: str
    branch_ref: str | None
    group_id: int


class ChoiceResult(BaseModel):
    """候选中立业务结果；HTTP 层只追加命名、序列化与文档适配。"""

    id: int
    choice_group_id: int
    title: str
    rationale: str
    status: str
    patch: dict
    created_at: datetime
    updated_at: datetime
    impact_preview: dict | None = None
    payload: dict | None = None
    draft_type: str | None = None
    apply_mode: str = "patch"
    preview: dict | None = None
    score: dict | None = None
    error: dict | None = None
    strategy_id: str | None = None
    strategy_label: str | None = None


class ChoiceGroupResult(BaseModel):
    id: int
    project_id: str
    status: str
    selection_mode: str
    choices: list[ChoiceResult] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime
    slot_id: int | None = None
    source_type: str | None = None
    source_id: str | None = None
    issue_code: str | None = None
    issue_id: str | None = None
    stage: str | None = None
    target: dict | None = None
    context_hash: str | None = None
    generation_type: str | None = None
    origin_endpoint: str | None = None
    candidate_count: int | None = None
    success_count: int | None = None
    failure_count: int | None = None
    status_detail: dict | None = None


class ChoiceActionResult(BaseModel):
    message: str
    choice_id: int
    status: str
    resolved_issue_ids: list[str] = Field(default_factory=list)
    remaining_issue_ids: list[str] = Field(default_factory=list)
    new_issue_ids: list[str] = Field(default_factory=list)
    partially_resolved: bool = False
    is_stale: bool = False
    stale_reason: str | None = None
    apply_behavior: str | None = None
    apply_behavior_description: str | None = None
