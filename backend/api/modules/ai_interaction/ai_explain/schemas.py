"""Schemas for AI-powered Q&A explanation endpoint."""

from pydantic import BaseModel, Field


class ExplainScope(BaseModel):
    kind: str = Field(..., pattern="^(node|projection|workspace)$")
    target_type: str | None = None
    target_id: int | None = None
    stage: str | None = None


class ExplainRequest(BaseModel):
    project_id: str | None = None
    scope: ExplainScope | None = None
    question: str = Field(..., min_length=1)
    # 零项目直接输入：与工作区加载后的分析核心使用同一提示与模型调用。
    requirements: str | None = None


class ExplainContextSummary(BaseModel):
    scope_label: str = ""
    objects_loaded: list[str] = Field(default_factory=list)


class ExplainResponse(BaseModel):
    answer: str
    context_summary: ExplainContextSummary = Field(default_factory=ExplainContextSummary)
