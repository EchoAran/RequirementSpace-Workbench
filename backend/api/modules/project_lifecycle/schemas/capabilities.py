"""Shared request schemas for capability endpoints and transport adapters."""

from pydantic import Field, field_validator

from backend.api.base_schema import CamelModel


class InlineGenerationNode(CamelModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)

    @field_validator("name")
    @classmethod
    def _non_blank_name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("name must not be blank")
        return value.strip()


class InlineScenarioNode(InlineGenerationNode):
    content: str = Field(min_length=1, max_length=20000)

    @field_validator("content")
    @classmethod
    def _non_blank_content(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("content must not be blank")
        return value.strip()


class InlineAcceptanceCriteriaRequest(CamelModel):
    scenario: InlineScenarioNode
    actor: InlineGenerationNode | None = None
    feature: InlineGenerationNode | None = None
    user_requirements: str = Field(default="", max_length=20000)
    user_feedback: str | None = Field(default=None, max_length=4000)
