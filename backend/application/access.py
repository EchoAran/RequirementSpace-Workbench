"""非 HTTP 的项目与分支访问解析。

规则来源保持唯一：项目成员/角色查询在此实现，分支规则复用 version_control 的公开能力。
"""

from __future__ import annotations

import logging
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.logging import get_logger, log_event
from backend.core.logging.events import AUTH_PERMISSION_DENIED
from backend.database.model import (
    ProjectMemberModel,
    ProjectMemberStatus,
    ProjectModel,
    UserModel,
)

from .context import BranchAccess, OperationContext, Principal, ProjectAccess
from .errors import ApplicationError

logger = get_logger(__name__)

ROLE_HIERARCHY: dict[str, set[str]] = {
    "owner": {"owner"},
    "admin": {"owner", "admin"},
    "editor": {"owner", "admin", "editor"},
    "reviewer": {"owner", "admin", "editor", "reviewer"},
    "viewer": {"owner", "admin", "editor", "reviewer", "viewer"},
}


def resolve_allowed_roles(allowed_roles: Iterable[str]) -> set[str]:
    resolved: set[str] = set()
    for role in allowed_roles:
        if role in ROLE_HIERARCHY:
            resolved.update(ROLE_HIERARCHY[role])
        else:
            resolved.add(role)
    return resolved


async def load_principal(session: AsyncSession, user_id: int) -> Principal:
    user = await session.get(UserModel, user_id)
    if user is None:
        raise ApplicationError("authentication_required", 401)
    if not user.is_active:
        raise ApplicationError("account_disabled", 401)
    delegation = session.info.get("delegation_scope")
    return Principal(user_id=user.id, delegation=delegation)


_UNSET = object()


async def require_project_member(
    session: AsyncSession,
    project_public_id: str,
    user_id: int,
    *,
    delegation=_UNSET,
) -> ProjectAccess:
    """解析活跃项目成员；非成员统一按 404 处理，避免泄露项目存在性。

    HTTP 适配层从 session.info 取得委托边界；非 HTTP 调用必须显式传入
    ``delegation``，不能依赖请求会话是否恰好被写过。
    """
    query = (
        select(ProjectModel, ProjectMemberModel)
        .outerjoin(
            ProjectMemberModel,
            (ProjectMemberModel.project_id == ProjectModel.id)
            & (ProjectMemberModel.user_id == user_id),
        )
        .where(ProjectModel.public_id == project_public_id)
    )
    res = await session.execute(query)
    row = res.first()
    if not row:
        raise ApplicationError("project_not_found", 404)

    project, member = row
    if not member or member.status != ProjectMemberStatus.ACTIVE.value:
        raise ApplicationError("project_not_found", 404)

    if delegation is _UNSET:
        delegation = session.info.get("delegation_scope")
    if delegation is not None and not delegation.allows_project(project.public_id):
        raise ApplicationError(
            "project_not_authorized",
            403,
            detail={"code": "project_not_authorized"},
        )

    return ProjectAccess(project=project, member=member, member_role=member.role)


def ensure_project_role(
    access: ProjectAccess,
    allowed_roles: Iterable[str],
) -> None:
    roles = list(allowed_roles)
    if access.member_role in resolve_allowed_roles(roles):
        return

    log_event(
        logger,
        logging.WARNING,
        "auth",
        AUTH_PERMISSION_DENIED,
        "Auth permission denied",
        user_id=access.member.user_id if access.member else None,
        project_id=access.project.id,
        required_role=",".join(roles),
        actual_role=access.member_role,
    )
    raise ApplicationError("insufficient_project_role", 403)


async def require_project_role(
    session: AsyncSession,
    project_public_id: str,
    user_id: int,
    allowed_roles: Iterable[str],
) -> ProjectAccess:
    access = await require_project_member(session, project_public_id, user_id)
    ensure_project_role(access, allowed_roles)
    return access


async def resolve_branch_access(
    session: AsyncSession,
    project_id: int,
    branch_ref: str | None,
    user_id: int | None,
    *,
    require_write: bool = False,
    read_only_detail: str = "Branch is read-only or protected for current user",
) -> BranchAccess:
    """解析分支与工作区，并按当前用户计算读写权限。"""
    from backend.api.modules.version_control.public import resolve_branch_context

    try:
        branch, workspace, permissions = await session.run_sync(
            lambda db: resolve_branch_context(db, project_id, branch_ref, user_id)
        )
    except PermissionError as error:
        raise ApplicationError(
            "branch_forbidden",
            403,
            detail="Branch is protected or read-only",
        ) from error
    except ValueError as error:
        message = str(error)
        lowered = message.lower()
        if "not found" in lowered or "not_found" in lowered:
            raise ApplicationError("branch_not_found", 404, detail=message) from error
        if "protected" in lowered or "cannot_write" in lowered or "permission" in lowered:
            raise ApplicationError(
                "branch_forbidden",
                403,
                detail="Branch is protected or read-only",
            ) from error
        raise ApplicationError("invalid_branch", 400, detail=message) from error

    if workspace is None:
        raise ApplicationError(
            "branch_not_found",
            404,
            detail=f"BranchWorkspace not found for branch '{branch.name}' in project {project_id}",
        )

    can_write = bool(permissions.get("can_write", False))
    if require_write and not can_write:
        raise ApplicationError("branch_read_only", 403, detail=read_only_detail)

    return BranchAccess(
        branch=branch,
        workspace=workspace,
        permissions=permissions,
        can_write=can_write,
    )


async def resolve_operation_context(
    session: AsyncSession,
    project_public_id: str,
    user_id: int,
    branch_ref: str | None,
    *,
    require_write: bool = False,
    read_only_detail: str = "Branch is read-only or protected for current user",
) -> OperationContext:
    principal = await load_principal(session, user_id)
    project = await require_project_member(session, project_public_id, user_id)
    branch = await resolve_branch_access(
        session,
        project.project.id,
        branch_ref,
        user_id,
        require_write=require_write,
        read_only_detail=read_only_detail,
    )
    return OperationContext(principal=principal, project=project, branch=branch)
