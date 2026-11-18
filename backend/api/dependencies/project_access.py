import logging

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import get_current_user
from backend.application.access import (
    ensure_project_role,
    require_project_member as resolve_project_member,
)
from backend.application.context import ProjectAccess
from backend.application.errors import ApplicationError
from backend.core.logging import get_logger
from backend.database.database import get_session
from backend.database.model import (
    ProjectMemberModel,
    ProjectMemberStatus,
    ProjectModel,
    UserModel,
)

logger = get_logger(__name__)


def _http_error(error: ApplicationError) -> HTTPException:
    return HTTPException(status_code=error.status_code, detail=error.detail)


async def require_project_member(
    project_id: str,
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    request: Request = None,
) -> ProjectModel:
    """Ensures that the current user is an active member of the project.

    Raises 404 (not 403) for non-members to prevent project existence leakage.
    Caches the project and member details in request.state for subsequent checks.
    """
    if request is not None:
        cache_key = f"project_member:{project_id}:{user.id}"
        cached = getattr(request.state, cache_key, None)
        if cached is not None:
            if cached is False:
                raise HTTPException(status_code=404, detail="project_not_found")
            return cached[0]

    try:
        access = await resolve_project_member(session, project_id, user.id)
    except ApplicationError as error:
        if request is not None and error.status_code == 404:
            setattr(request.state, f"project_member:{project_id}:{user.id}", False)
        raise _http_error(error) from error

    if request is not None:
        setattr(
            request.state,
            f"project_member:{project_id}:{user.id}",
            (access.project, access.member),
        )

    return access.project


def require_project_role(allowed_roles: list[str] | str):
    """Factory dependency checking if the user is an active project member with sufficient role."""
    if isinstance(allowed_roles, str):
        allowed_roles = [allowed_roles]

    async def dependency(
        project_id: str,
        user: UserModel = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
        request: Request = None,
    ) -> ProjectModel:
        # 1. Verify membership (returns 404 if not member)
        project = await require_project_member(project_id, user, session, request)

        # 2. Retrieve cached membership from request state or DB
        member = None
        if request is not None:
            cache_key = f"project_member:{project_id}:{user.id}"
            cached = getattr(request.state, cache_key, None)
            if cached:
                _, member = cached

        if not member:
            query = select(ProjectMemberModel).where(
                ProjectMemberModel.project_id == project.id,
                ProjectMemberModel.user_id == user.id,
                ProjectMemberModel.status == ProjectMemberStatus.ACTIVE.value
            )
            res = await session.execute(query)
            member = res.scalar_one_or_none()

        if not member:
            raise HTTPException(status_code=404, detail="project_not_found")

        # 3. Check role (returns 403 if role insufficient)
        try:
            ensure_project_role(
                ProjectAccess(
                    project=project,
                    member=member,
                    member_role=member.role,
                ),
                allowed_roles,
            )
        except ApplicationError as error:
            raise _http_error(error) from error

        return project

    return dependency


require_project_admin = require_project_role("admin")
require_project_editor = require_project_role("editor")
require_project_owner = require_project_role("owner")
require_project_writer = require_project_role(["owner", "admin", "editor"])


async def require_project_config_write_access(
    project_id: str,
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    request: Request = None,
) -> ProjectModel:
    """Ensures that the current user has permission to write/modify project configurations (Owner/Admin only)."""
    # Reuses require_project_role("admin") since "admin" allowed roles resolve to {"owner", "admin"}.
    return await require_project_role("admin")(project_id, user, session, request)


async def require_project_config_read_access(
    project_id: str,
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    request: Request = None,
) -> ProjectModel:
    """Ensures that the current user has permission to read project configurations (any active project member)."""
    # Reuses require_project_member since any active member (viewer, reviewer, editor, admin, owner) can read.
    return await require_project_member(project_id, user, session, request)
