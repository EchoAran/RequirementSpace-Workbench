from pydantic import BaseModel, Field


class BlankProjectCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    initial_intent: str = Field(min_length=1)
    description: str | None = None
    initial_branch_name: str | None = Field(default=None, max_length=100)
    knowledge_refs: list[str] = []
