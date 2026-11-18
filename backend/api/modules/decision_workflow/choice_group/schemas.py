from pydantic import Field

from backend.api.base_schema import CamelModel
from backend.api.modules.decision_workflow.choice_group.application.contracts import (
    ChoiceActionResult,
    ChoiceGroupResult,
    ChoiceResult,
)


class ChoiceResponse(ChoiceResult, CamelModel):
    pass


class ChoiceGroupResponse(ChoiceGroupResult, CamelModel):
    choices: list[ChoiceResponse] = []


class ProjectChoiceGroupsResponse(CamelModel):
    project_id: str
    choice_groups: list[ChoiceGroupResponse]


class ChoiceActionResponse(ChoiceActionResult, CamelModel):
    """采纳/拒绝 choice 的响应。extends 旧版以兼容 issue repair 的回归验证字段。"""
    apply_behavior: str | None = Field(
        default=None,
        description="采纳行为: overwrite | append | merge",
    )
    apply_behavior_description: str | None = Field(
        default=None,
        description="用户可读的行为说明，如'将替换现有的 3 名参与者'",
    )


# === Phase 1: Generation Choice Group 专用 Schema ===

class GenerationChoiceGroupCreateRequest(CamelModel):
    """创建 AI 生成 choice group 的请求。"""
    project_id: str
    generation_type: str = Field(
        ...,
        description="生成类型: actor, scenario, feature, project_creation 等",
    )
    target: dict | None = Field(
        default=None,
        description="生成目标上下文，如 {'feature_id': 12, 'actor_id': 3}",
    )
    candidate_count: int | None = Field(
        default=None,
        description="候选数，覆盖默认配置 (1-5)",
    )
    user_feedback: str | None = Field(
        default=None,
        description="用户反馈或额外指导",
    )


class GenerationAcceptRequest(CamelModel):
    """采纳 generation choice 的请求，支持强制采纳 stale choice。"""
    force: bool = Field(
        default=False,
        description="跳过 stale 校验强制采纳",
    )
    expected_workspace_version: str | int | None = Field(
        default=None,
        description="期望的工作区版本/哈希，用于乐观锁校验",
    )
