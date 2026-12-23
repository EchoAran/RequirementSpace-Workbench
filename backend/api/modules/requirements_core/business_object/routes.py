from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.errors import ApplicationError
from backend.api.dependencies.auth import get_current_user
from backend.api.dependencies.ownership import require_project_member
from backend.api.modules.requirements_core.application.single_operations import (
    execute_typed_single_operation,
)
from backend.api.modules.requirements_core.application.operations import (
    apply_requirement_operations,
    stable_ref,
)
from backend.api.modules.requirements_core.business_object.application.business_object_service import (
    BusinessObjectService,
)
from backend.api.modules.requirements_core.business_object.schemas import (
    BusinessObjectAttributeCreateRequest,
    BusinessObjectAttributeResponse,
    BusinessObjectAttributeUpdateRequest,
    BusinessObjectCreateRequest,
    BusinessObjectResponse,
    BusinessObjectUpdateRequest,
)
from backend.api.dependencies.version_control import reject_commit_write
from backend.api.dependencies.version_control import map_branch_error
from backend.api.modules.version_control.public import resolve_branch_context
from backend.database.database import get_session
from backend.database.model import ProjectModel, UserModel

router = APIRouter(
    prefix="/api/projects/{project_id}/business_objects",
    tags=["business_objects"],
)

bo_service = BusinessObjectService()


@router.post("", response_model=BusinessObjectResponse)
async def create_business_object(
    project_id: str,
    request: BusinessObjectCreateRequest,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    owned_project: ProjectModel = Depends(require_project_member),
    commit_guard: None = Depends(reject_commit_write),
):
    try:
        _branch_obj, ws_obj, perms = await session.run_sync(
            lambda s: resolve_branch_context(s, owned_project.id, branch, user.id)
        )
    except (ValueError, PermissionError) as error:
        raise map_branch_error(error)

    if not perms["can_write"]:
        raise HTTPException(
            status_code=403,
            detail="Branch is read-only or protected; main branch can only be evolved via Merge Requests"
        )

    try:
        return await execute_typed_single_operation(
            session,
            action="requirement.business_object.create",
            project_id=owned_project.id,
            project_public_id=project_id,
            workspace_id=ws_obj.id,
            body=request.model_dump(mode="json") if request else {},
            path={"project_id": project_id},
            actor_user_id=user.id,
        )
    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail=str(error),
        )
    except HTTPException:
        raise
    except ApplicationError:
        raise
    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to create business object: {error}",
        )


@router.put("/{bo_id}", response_model=BusinessObjectResponse)
async def update_business_object(
    project_id: str,
    bo_id: int,
    request: BusinessObjectUpdateRequest,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    owned_project: ProjectModel = Depends(require_project_member),
    commit_guard: None = Depends(reject_commit_write),
):
    try:
        _branch_obj, ws_obj, perms = await session.run_sync(
            lambda s: resolve_branch_context(s, owned_project.id, branch, user.id)
        )
    except (ValueError, PermissionError) as error:
        raise map_branch_error(error)

    if not perms["can_write"]:
        raise HTTPException(
            status_code=403,
            detail="Branch is read-only or protected; main branch can only be evolved via Merge Requests"
        )

    try:
        return await execute_typed_single_operation(
            session,
            action="requirement.business_object.update",
            project_id=owned_project.id,
            project_public_id=project_id,
            workspace_id=ws_obj.id,
            body=request.model_dump(mode="json") if request else {},
            path={"project_id": project_id, "bo_id": bo_id},
            actor_user_id=user.id,
        )
    except ValueError as error:
        err_msg = str(error)
        if "optimistic_lock" in err_msg or "stale" in err_msg or "version_conflict" in err_msg:
            raise HTTPException(status_code=409, detail=err_msg)
        status = 404 if "not_found" in err_msg else 400
        raise HTTPException(
            status_code=status,
            detail=err_msg,
        )
    except HTTPException:
        raise
    except ApplicationError:
        raise
    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to update business object: {error}",
        )


@router.delete("/{bo_id}")
async def delete_business_object(
    project_id: str,
    bo_id: int,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    owned_project: ProjectModel = Depends(require_project_member),
    commit_guard: None = Depends(reject_commit_write),
):
    try:
        _branch_obj, ws_obj, perms = await session.run_sync(
            lambda s: resolve_branch_context(s, owned_project.id, branch, user.id)
        )
    except (ValueError, PermissionError) as error:
        raise map_branch_error(error)

    if not perms["can_write"]:
        raise HTTPException(
            status_code=403,
            detail="Branch is read-only or protected; main branch can only be evolved via Merge Requests"
        )

    try:
        return await execute_typed_single_operation(
            session,
            action="requirement.business_object.delete",
            project_id=owned_project.id,
            project_public_id=project_id,
            workspace_id=ws_obj.id,
            body={},
            path={"project_id": project_id, "bo_id": bo_id},
            actor_user_id=user.id,
        )
    except ValueError as error:
        raise HTTPException(
            status_code=404 if "not_found" in str(error) else 400,
            detail=str(error),
        )
    except HTTPException:
        raise
    except ApplicationError:
        raise
    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to delete business object: {error}",
        )


@router.post("/{bo_id}/attributes", response_model=BusinessObjectAttributeResponse)
async def create_business_object_attribute(
    project_id: str,
    bo_id: int,
    request: BusinessObjectAttributeCreateRequest,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    owned_project: ProjectModel = Depends(require_project_member),
    commit_guard: None = Depends(reject_commit_write),
):
    try:
        _branch_obj, ws_obj, perms = await session.run_sync(
            lambda s: resolve_branch_context(s, owned_project.id, branch, user.id)
        )
    except (ValueError, PermissionError) as error:
        raise map_branch_error(error)

    if not perms["can_write"]:
        raise HTTPException(
            status_code=403,
            detail="Branch is read-only or protected; main branch can only be evolved via Merge Requests"
        )

    try:
        return await execute_typed_single_operation(
            session,
            action="requirement.business_object_attribute.create",
            project_id=owned_project.id,
            project_public_id=project_id,
            workspace_id=ws_obj.id,
            body=request.model_dump(mode="json") if request else {},
            path={"project_id": project_id, "bo_id": bo_id},
            actor_user_id=user.id,
        )
    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail=str(error),
        )
    except HTTPException:
        raise
    except ApplicationError:
        raise
    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to create business object attribute: {error}",
        )


@router.put("/{bo_id}/attributes/{attr_id}", response_model=BusinessObjectAttributeResponse)
async def update_business_object_attribute(
    project_id: str,
    bo_id: int,
    attr_id: int,
    request: BusinessObjectAttributeUpdateRequest,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    owned_project: ProjectModel = Depends(require_project_member),
    commit_guard: None = Depends(reject_commit_write),
):
    try:
        _branch_obj, ws_obj, perms = await session.run_sync(
            lambda s: resolve_branch_context(s, owned_project.id, branch, user.id)
        )
    except (ValueError, PermissionError) as error:
        raise map_branch_error(error)

    if not perms["can_write"]:
        raise HTTPException(
            status_code=403,
            detail="Branch is read-only or protected; main branch can only be evolved via Merge Requests"
        )

    try:
        return await execute_typed_single_operation(
            session,
            action="requirement.business_object_attribute.update",
            project_id=owned_project.id,
            project_public_id=project_id,
            workspace_id=ws_obj.id,
            body=request.model_dump(mode="json") if request else {},
            path={"project_id": project_id, "bo_id": bo_id, "attr_id": attr_id},
            actor_user_id=user.id,
        )
    except ValueError as error:
        status = 404 if "not_found" in str(error) else 400
        raise HTTPException(
            status_code=status,
            detail=str(error),
        )
    except HTTPException:
        raise
    except ApplicationError:
        raise
    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to update business object attribute: {error}",
        )


@router.delete("/{bo_id}/attributes/{attr_id}")
async def delete_business_object_attribute(
    project_id: str,
    bo_id: int,
    attr_id: int,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    owned_project: ProjectModel = Depends(require_project_member),
    commit_guard: None = Depends(reject_commit_write),
):
    try:
        _branch_obj, ws_obj, perms = await session.run_sync(
            lambda s: resolve_branch_context(s, owned_project.id, branch, user.id)
        )
    except (ValueError, PermissionError) as error:
        raise map_branch_error(error)

    if not perms["can_write"]:
        raise HTTPException(
            status_code=403,
            detail="Branch is read-only or protected; main branch can only be evolved via Merge Requests"
        )

    try:
        return await execute_typed_single_operation(
            session,
            action="requirement.business_object_attribute.delete",
            project_id=owned_project.id,
            project_public_id=project_id,
            workspace_id=ws_obj.id,
            body={},
            path={"project_id": project_id, "bo_id": bo_id, "attr_id": attr_id},
            actor_user_id=user.id,
        )
    except ValueError as error:
        raise HTTPException(
            status_code=404,
            detail=str(error),
        )
    except HTTPException:
        raise
    except ApplicationError:
        raise
    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to delete business object attribute: {error}",
        )
