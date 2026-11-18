"""空白项目创建的中立业务契约。"""

from __future__ import annotations

from pydantic import BaseModel


class CreateBlankProjectCommand(BaseModel):
    user_requirements: str
    owner_user_id: int
    project_name: str | None = None
    project_description: str | None = None
    knowledge_workspace_id: str | None = None


class BlankProjectResult(BaseModel):
    project_id: str
    project_name: str
    project_description: str
    message: str = "project_created"
