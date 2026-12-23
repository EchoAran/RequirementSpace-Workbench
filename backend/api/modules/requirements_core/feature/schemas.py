from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from backend.api.base_schema import CamelModel


# CRUD Models
class FeatureCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    description: str = Field(default="")
    parent_id: int | None = Field(default=None)


class FeatureUpdateRequest(CamelModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None)
    actor_ids: list[int] | None = Field(default=None)
    last_seen_updated_at: datetime | None = Field(default=None)


class FeatureResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="allow")

    feature_id: int
    name: str
    description: str
    parent_id: int | None = None
    child_ids: list[int] = []
    actor_ids: list[int] = []
    confirmation_status: str | None = None
    updated_at: datetime | None = None


# Generation Models
class FeatureGenerationDraftCreateRequest(BaseModel):
    project_id: str


class GeneratedFeaturePreview(CamelModel):
    feature_name: str
    feature_description: str
    actor_names: list[str] = []


class FeatureGenerationDraftResponse(CamelModel):
    draft_id: str
    project_id: str
    features: list[GeneratedFeaturePreview]


class FeatureGenerationConfirmResponse(CamelModel):
    project_id: str
    feature_count: int
    message: str = "features_created"


class FeatureGenerationDraftDiscardResponse(CamelModel):
    draft_id: str
    message: str = "draft_discarded"
