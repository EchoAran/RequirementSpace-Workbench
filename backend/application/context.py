"""应用操作的执行上下文。

只描述业务身份、项目访问和分支访问，不携带 HTTP 请求对象。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from backend.database.model import BranchWorkspaceModel, ProjectMemberModel, ProjectModel


@dataclass(frozen=True)
class Principal:
    user_id: int
    request_id: str | None = None


@dataclass(frozen=True)
class ProjectAccess:
    project: ProjectModel
    member: ProjectMemberModel | None
    member_role: str | None


@dataclass(frozen=True)
class BranchAccess:
    branch: Any
    workspace: BranchWorkspaceModel
    permissions: dict[str, Any]
    can_write: bool


@dataclass(frozen=True)
class OperationContext:
    principal: Principal
    project: ProjectAccess
    branch: BranchAccess
