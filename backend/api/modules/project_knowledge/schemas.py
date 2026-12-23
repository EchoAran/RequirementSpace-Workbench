from datetime import datetime

from pydantic import BaseModel, ConfigDict


class KnowledgeWorkspaceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    public_id: str
    project_public_id: str | None = None
    scope: str
    status: str
    created_at: datetime
    updated_at: datetime


class KnowledgeDocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    public_id: str
    workspace_public_id: str | None = None
    project_public_id: str | None = None
    original_filename: str
    content_type: str
    file_size: int
    sha256: str
    status: str
    ai_enabled: bool
    error_message: str | None = None
    created_at: datetime
    updated_at: datetime


class KnowledgeDocumentPatchRequest(BaseModel):
    ai_enabled: bool
