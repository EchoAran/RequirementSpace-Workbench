"""
Version Control Commit REST API Routes.
提供提交创建（含 head compare-and-swap 409）、提交图分页查询与历史只读详情。
"""
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.errors import ApplicationError
from backend.api.dependencies.auth import get_current_user
from backend.api.dependencies.ownership import require_project_member
from backend.api.modules.version_control.application import commit_service
from backend.api.modules.version_control.application.apply_commands import (
    apply_and_commit_command,
)
from backend.api.modules.version_control.application.commit_commands import (
    create_commit_command,
    revert_commit_command,
)
from backend.api.modules.version_control.application.errors import (
    BranchNotFoundError,
    CommitNotFoundError,
    HeadChangedError,
    ProtectedBranchError,
    WorkspaceRevisionChangedError,
)
from backend.api.modules.version_control.observability import audit_vc_failure
from backend.api.modules.version_control.schemas import (
    ApplyAndCommitRequest,
    ApplyAndCommitResponse,
    CommitCreateRequest,
    CommitDetailResponse,
    CommitListResponse,
    CommitRevertRequest,
)
import importlib

from backend.core.actor_context import ActorContext
from backend.database.database import get_session
from backend.database.model import BranchWorkspaceModel, ProjectModel, UserModel

router = APIRouter(
    prefix="/api/projects/{project_id}/commits",
    tags=["commits"],
)


@router.post("", response_model=CommitDetailResponse, status_code=status.HTTP_201_CREATED)
async def create_commit(
    http_request: Request,
    project_id: str,
    request: CommitCreateRequest,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    owned_project: ProjectModel = Depends(require_project_member),
    session: AsyncSession = Depends(get_session),
):
    """把指定分支工作区固化为不可变提交；main 受保护禁止直接提交，预期 head 变化返回 409。"""
    try:
        expected_revision = request.expected_model_revision
        if expected_revision is None:
            header_revision = http_request.headers.get("x-model-revision")
            if header_revision and header_revision.isdigit():
                expected_revision = int(header_revision)
                request = request.model_copy(
                    update={"expected_model_revision": expected_revision}
                )
        if request.expected_model_revision is None:
            raise HTTPException(
                status_code=422,
                detail={"code": "expected_model_revision_required"},
            )
        return await create_commit_command(
            session=session,
            project_id=owned_project.id,
            branch_ref=branch,
            req=request,
            user_id=user.id,
        )
    except WorkspaceRevisionChangedError as error:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail={
                "code": "workspace_revision_changed",
                "message": str(error),
                "current_model_revision": error.current_model_revision,
            },
        )
    except HeadChangedError as error:
        # 提交冲突（409 高频）：记录失败审计供监控按 action_type=commit_head_changed 聚合。
        await audit_vc_failure(
            project_id=owned_project.id,
            action_type="commit_head_changed",
            summary="提交冲突：分支 head 已推进",
            target_type="commit",
            target_id=error.current_head_public_id or "head",
            error_type="HeadChangedError",
            latest_head_public_id=error.current_head_public_id,
        )
        raise HTTPException(
            status_code=409,
            detail={
                "code": "head_changed",
                "message": str(error),
                "latest_head_commit_id": error.current_head_commit_id,
                "latest_head_public_id": error.current_head_public_id,
                "compare_ref": f"commit:{error.current_head_public_id}"
                if error.current_head_public_id
                else None,
            },
        )
    except ProtectedBranchError as error:
        raise HTTPException(status_code=403, detail=str(error))
    except (BranchNotFoundError, CommitNotFoundError) as error:
        raise HTTPException(status_code=404, detail=str(error))
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))


@router.post("/apply", response_model=ApplyAndCommitResponse, status_code=status.HTTP_201_CREATED)
async def apply_and_commit(
    http_request: Request,
    project_id: str,
    request: ApplyAndCommitRequest,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    owned_project: ProjectModel = Depends(require_project_member),
    session: AsyncSession = Depends(get_session),
):
    """A04 执行器与提交服务组合：应用操作和固化状态共用同一事务。"""
    try:
        return await apply_and_commit_command(
            session,
            project_id=owned_project.id,
            branch_ref=branch,
            request=request,
            user_id=user.id,
        )
    except HTTPException:
        await session.rollback()
        raise
    except (BranchNotFoundError, CommitNotFoundError) as error:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(error))
    except ProtectedBranchError as error:
        await session.rollback()
        raise HTTPException(status_code=403, detail=str(error))
    except WorkspaceRevisionChangedError as error:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail={
                "code": "workspace_revision_changed",
                "message": str(error),
                "current_model_revision": error.current_model_revision,
            },
        )
    except HeadChangedError as error:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail={
                "code": "head_changed",
                "message": str(error),
                "latest_head_public_id": error.current_head_public_id,
            },
        )
    except ApplicationError:
        await session.rollback()
        raise
    except Exception as error:
        await session.rollback()
        raise HTTPException(status_code=400, detail=str(error))


@router.get("", response_model=CommitListResponse)
async def list_commits(
    project_id: str,
    branch: str | None = Query(None),
    all: bool = Query(False, description="返回全项目提交图，忽略 branch 过滤"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user: UserModel = Depends(get_current_user),
    owned_project: ProjectModel = Depends(require_project_member),
    session: AsyncSession = Depends(get_session),
):
    """分页列出项目内或指定分支可达的提交图。"""
    try:
        return await session.run_sync(
            lambda s: commit_service.list_commits(
                db=s,
                project_id=owned_project.id,
                branch_ref=branch,
                all=all,
                limit=limit,
                offset=offset,
            )
        )
    except (ValueError, PermissionError) as error:
        from backend.api.dependencies.version_control import map_branch_error
        raise map_branch_error(error)


@router.get("/{commit_ref}", response_model=CommitDetailResponse)
async def get_commit_detail(
    project_id: str,
    commit_ref: str,
    user: UserModel = Depends(get_current_user),
    owned_project: ProjectModel = Depends(require_project_member),
    session: AsyncSession = Depends(get_session),
):
    """获取提交详情并从 state_json 重建历史只读视图。"""
    try:
        return await session.run_sync(
            lambda s: commit_service.get_commit_detail(
                db=s,
                project_id=owned_project.id,
                commit_ref=commit_ref,
            )
        )
    except CommitNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error))
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))


@router.post("/{commit_ref}/revert", response_model=CommitDetailResponse, status_code=status.HTTP_201_CREATED)
async def revert_commit(
    http_request: Request,
    project_id: str,
    commit_ref: str,
    request: CommitRevertRequest | None = None,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    owned_project: ProjectModel = Depends(require_project_member),
    session: AsyncSession = Depends(get_session),
):
    """将指定分支的工作区与需求模型回滚到该提交快照，并生成一条新的 Revert 提交。

    执行目标复用共同合同已解析的真实分支（正文优先、其次 query），授权与版本 CAS
    都以同一目标为准，本入口不再自行解析。
    """
    operation = getattr(http_request.state, "operation", None)
    branch_ref = getattr(operation, "branch_ref", None)
    if not branch_ref:
        raise HTTPException(status_code=400, detail="branch_required")

    custom_message = request.message if request else None

    try:
        return await revert_commit_command(
            session=session,
            project_id=owned_project.id,
            branch_ref=branch_ref,
            commit_ref=commit_ref,
            message=custom_message,
            user_id=user.id,
        )
    except CommitNotFoundError as error:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(error))
    except BranchNotFoundError as error:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(error))
    except ProtectedBranchError as error:
        await session.rollback()
        raise HTTPException(status_code=403, detail=str(error))
    except (ValueError, PermissionError) as error:
        await session.rollback()
        from backend.api.dependencies.version_control import map_branch_error
        raise map_branch_error(error)
    except ApplicationError:
        raise
    except Exception as error:
        await session.rollback()
        raise HTTPException(status_code=400, detail=str(error))
