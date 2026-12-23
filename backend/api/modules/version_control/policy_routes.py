"""A06 merge policy endpoints: owner-managed by default, independent review opt-in."""

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import get_current_user
from backend.api.dependencies.project_access import (
    require_project_config_read_access,
)
from backend.api.modules.version_control.schemas import (
    MergePolicyResponse,
    MergePolicyUpdateRequest,
)
from backend.database.database import get_session
from backend.database.model import ProjectModel, UserModel

router = APIRouter(
    prefix="/api/projects/{project_id}/merge-policy",
    tags=["merge_policy"],
)


@router.get("", response_model=MergePolicyResponse)
async def get_merge_policy(
    project_id: str,
    project: ProjectModel = Depends(require_project_config_read_access),
):
    return MergePolicyResponse(
        policy=project.merge_policy or "owner_managed",
        policy_revision=int(project.policy_revision or 1),
    )


@router.put("", response_model=MergePolicyResponse)
async def update_merge_policy(
    project_id: str,
    request: MergePolicyUpdateRequest,
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    from backend.api.modules.version_control.public import (
        update_merge_policy_command,
    )

    result = await update_merge_policy_command(
        session=session,
        project_public_id=project_id,
        user_id=user.id,
        policy=request.policy,
        expected_policy_revision=request.expected_policy_revision,
    )
    return MergePolicyResponse(**result)
