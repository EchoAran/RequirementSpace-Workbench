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


# === A04: 类型化操作候选 ===

class OperationsChoiceSubmitRequest(CamelModel):
    """提交一项外部候选：类型化操作 + 基础修订 + 内容依据。"""
    title: str = Field(..., min_length=1, description="候选标题")
    rationale: str = Field(default="", description="候选理由")
    operations: list[dict] = Field(..., description="类型化需求操作集合")
    base_revision: int | None = Field(
        default=None,
        description="候选依据的模型修订；缺省时取目标工作区当前修订",
    )
    source: dict | None = Field(
        default=None,
        description="内容依据与来源：用户话语、代码观察、模型推断及执行人和连接",
    )
    assertions: list[dict] = Field(
        default_factory=list,
        description="候选的假设与未决项",
    )
    generation_type: str | None = Field(default=None, description="生成类型")
    source_type: str | None = Field(default=None, description="候选来源类型")
    source_id: str | None = Field(default=None, description="候选来源标识")
    origin_endpoint: str | None = Field(default=None, description="候选来源入口")


class OperationsChoicePreviewResponse(CamelModel):
    """预览：差异、读写范围、结构验证与影响；预览前后模型不变。"""
    choice_id: int
    model_revision: int | None = None
    base_revision: int | None = None
    valid: bool = True
    operations: list[dict] = Field(default_factory=list)
    refs: dict[str, dict] = Field(default_factory=dict)
    changes: list[dict] = Field(default_factory=list)
    links: list[dict] = Field(default_factory=list)
    impact: dict = Field(default_factory=dict)
    read_scope: list[str] = Field(default_factory=list)
    write_scope: list[str] = Field(default_factory=list)
    assumptions: list[dict] = Field(default_factory=list)
    pending: list[str] = Field(default_factory=list)
