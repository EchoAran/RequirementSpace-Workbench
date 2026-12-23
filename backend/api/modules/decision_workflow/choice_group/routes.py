from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import get_current_user
from backend.api.dependencies.llm import llm_context_manager
from backend.api.dependencies.project_access import (
    require_project_editor,
    require_project_member,
)
from backend.api.dependencies.version_control import reject_commit_write
from backend.api.modules.decision_workflow.candidate_generation.application.generation_choice_service import (
    GenerationChoiceService,
)
from backend.api.modules.decision_workflow.choice_group.application.choice_service import ChoiceService
from backend.api.modules.decision_workflow.choice_group.application.commands import ChoiceCommands
from backend.api.modules.decision_workflow.choice_group.application.contracts import (
    AcceptChoiceRequest,
    DiscardChoiceGroupRequest,
    RejectChoiceRequest,
)
from backend.api.modules.decision_workflow.choice_group.schemas import (
    ChoiceActionResponse,
    ChoiceGroupResponse,
    GenerationAcceptRequest,
    GenerationChoiceGroupCreateRequest,
    OperationsChoicePreviewResponse,
    OperationsChoiceSubmitRequest,
)
from backend.application.access import resolve_branch_access
from backend.application.context import Principal
from backend.application.errors import ApplicationError
from backend.application.executor import ApplicationExecutor
from backend.application.operations import OperationReplay
from backend.application.requirement_candidates import (
    OperationsCandidateRequest,
    preview_operations_candidate,
    submit_operations_candidate,
)
from backend.database.database import get_session
from backend.database.model import ChoiceGroupModel, ChoiceModel, UserModel

router = APIRouter(
    tags=["choices"],
)

choice_service = ChoiceService()
choice_commands = ChoiceCommands(choice_service)
generation_choice_service = GenerationChoiceService()


async def _resolve_choice_workspace(session, project_id, branch, user_id, require_write=False):
    access = await resolve_branch_access(
        session,
        project_id,
        branch,
        user_id,
        require_write=require_write,
        read_only_detail="Branch is read-only or protected for current user",
    )
    return access.workspace.id


@router.get(
    "/api/projects/{project_id}/choice_groups",
    response_model=list[ChoiceGroupResponse],
)
async def list_choice_groups(
    project_id: str,
    status: str | None = Query(None, description="Filter by ChoiceGroup status (e.g. 'open', 'resolved')"),
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    commit_guard: None = Depends(reject_commit_write),
):
    owned_project = await require_project_member(project_id, user, session)
    ws_id = await _resolve_choice_workspace(session, owned_project.id, branch, user.id)

    try:
        return await choice_service.list_choice_groups(
            project_id=owned_project.id,
            status=status,
            session=session,
            workspace_id=ws_id,
        )
    except HTTPException:
        raise
    except ApplicationError:
        raise
    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to fetch choice groups: {error}",
        )


@router.post(
    "/api/projects/{project_id}/choices/{choice_id}/accept",
    response_model=ChoiceActionResponse,
)
async def accept_choice(
    project_id: str,
    choice_id: int,
    branch: str | None = Query(None),
    body: GenerationAcceptRequest | None = None,
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    commit_guard: None = Depends(reject_commit_write),
):
    """采纳一个 choice。支持 patch 和 draft_payload 两种模式。
    对 draft_payload 型 choice，默认检查上下文是否过期。
    设置 force=true 可跳过 stale 检查。"""
    body = body or GenerationAcceptRequest()
    owned_project = await require_project_member(project_id, user, session)
    principal = Principal(user_id=user.id)
    request = AcceptChoiceRequest(
        project_public_id=project_id,
        branch_ref=branch,
        choice_id=choice_id,
        force=body.force,
        expected_workspace_version=body.expected_workspace_version,
    )

    try:
        target = await choice_commands.resolve_accept_target(session, principal, request)
        if target.apply_mode == "patch":
            # 问题修复补丁按既有合同仍要求工作台模型配置。
            async with llm_context_manager(user, session, project_id=owned_project.id):
                result = await ApplicationExecutor(session).execute(
                    lambda: choice_commands.accept_choice(session, principal, request)
                )
        else:
            # 候选应用与候选生成分开：operations 与已生成内容都只按各自合同落库。
            result = await ApplicationExecutor(session).execute(
                lambda: choice_commands.accept_choice(session, principal, request)
            )
        return ChoiceActionResponse.model_validate(result)
    except OperationReplay:
        # 同键重发命中已成功回执：交回全局处理器返回原始响应，不改成 500。
        raise
    except ApplicationError:
        raise
    except HTTPException:
        raise
    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to accept choice: {error}",
        )
@router.post(
    "/api/projects/{project_id}/choices/{choice_id}/reject",
    response_model=ChoiceActionResponse,
)
async def reject_choice(
    project_id: str,
    choice_id: int,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    commit_guard: None = Depends(reject_commit_write),
):
    try:
        result = await ApplicationExecutor(session).execute(
            lambda: choice_commands.reject_choice(
                session,
                Principal(user_id=user.id),
                RejectChoiceRequest(
                    project_public_id=project_id,
                    branch_ref=branch,
                    choice_id=choice_id,
                ),
            )
        )
        return ChoiceActionResponse.model_validate(result)
    except ApplicationError:
        raise
    except HTTPException:
        raise
    except ApplicationError:
        raise
    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to reject choice: {error}",
        )


@router.post(
    "/api/projects/{project_id}/choice_groups/{group_id}/discard",
    response_model=ChoiceGroupResponse,
)
async def discard_choice_group(
    project_id: str,
    group_id: int,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    commit_guard: None = Depends(reject_commit_write),
):
    """丢弃整个 choice group。所有候选标记为 discarded，不写入真实模型。"""
    try:
        result = await ApplicationExecutor(session).execute(
            lambda: choice_commands.discard_choice_group(
                session,
                Principal(user_id=user.id),
                DiscardChoiceGroupRequest(
                    project_public_id=project_id,
                    branch_ref=branch,
                    group_id=group_id,
                ),
            )
        )
        return ChoiceGroupResponse.model_validate(result)
    except ApplicationError:
        raise
    except HTTPException:
        raise
    except ApplicationError:
        raise
    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to discard choice group: {error}",
        )


# ═══════════════════════════════════════════
# A04: 类型化操作候选
# ═══════════════════════════════════════════

@router.post(
    "/api/projects/{project_id}/choice_groups/operations",
    response_model=ChoiceGroupResponse,
)
async def submit_operations_choice_group(
    project_id: str,
    body: OperationsChoiceSubmitRequest,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    commit_guard: None = Depends(reject_commit_write),
):
    """保存一项外部候选：记录类型化操作、基础修订与内容依据，不改动模型。"""
    owned_project = await require_project_editor(project_id, user, session)
    ws_id = await _resolve_choice_workspace(
        session, owned_project.id, branch, user.id, require_write=True
    )
    try:
        group = await ApplicationExecutor(session).execute(
            lambda: submit_operations_candidate(
                session,
                project_id=owned_project.id,
                workspace_id=ws_id,
                request=OperationsCandidateRequest(
                    title=body.title,
                    rationale=body.rationale,
                    operations=body.operations,
                    base_revision=body.base_revision,
                    source=body.source,
                    assertions=body.assertions,
                    generation_type=body.generation_type,
                    source_type=body.source_type,
                    source_id=body.source_id,
                    origin_endpoint=body.origin_endpoint,
                ),
            )
        )
        return await choice_service.get_choice_group(
            owned_project.id, group.id, session, ws_id
        )
    except ApplicationError:
        raise
    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to submit operations candidate: {error}",
        )


@router.get(
    "/api/projects/{project_id}/choice_groups/{group_id}",
    response_model=ChoiceGroupResponse,
)
async def get_choice_group(
    project_id: str,
    group_id: int,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    commit_guard: None = Depends(reject_commit_write),
):
    """读取单个候选组：Web 与应用读到同一份候选内容。"""
    owned_project = await require_project_member(project_id, user, session)
    ws_id = await _resolve_choice_workspace(session, owned_project.id, branch, user.id)
    return await choice_service.get_choice_group(
        owned_project.id, group_id, session, ws_id
    )


@router.post(
    "/api/projects/{project_id}/choices/{choice_id}/preview",
    response_model=OperationsChoicePreviewResponse,
)
async def preview_operations_choice(
    project_id: str,
    choice_id: int,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    commit_guard: None = Depends(reject_commit_write),
):
    """试运行候选操作：返回差异、读写范围、结构验证与影响；模型保持不变。"""
    owned_project = await require_project_member(project_id, user, session)
    ws_id = await _resolve_choice_workspace(session, owned_project.id, branch, user.id)
    result = await preview_operations_candidate(
        session,
        project_id=owned_project.id,
        workspace_id=ws_id,
        choice_id=choice_id,
    )
    return OperationsChoicePreviewResponse.model_validate(result)


# ═══════════════════════════════════════════
# Phase 1: Generation Choice Group API
# ═══════════════════════════════════════════

@router.post(
    "/api/generation_choice_groups",
    response_model=ChoiceGroupResponse,
)
async def create_generation_choice_group(
    body: GenerationChoiceGroupCreateRequest,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    commit_guard: None = Depends(reject_commit_write),
):
    """
    创建一个 AI 生成 choice group。
    后端按 candidate_count 并发生成多个候选，保存为 choice group。
    用户稍后可调用 accept、reject、discard 处理。
    """
    owned_project = await require_project_editor(body.project_id, user, session)
    ws_id = await _resolve_choice_workspace(session, owned_project.id, branch, user.id, require_write=True)

    async with llm_context_manager(user, session, project_id=owned_project.id):
        try:
            result = await generation_choice_service.create_choice_group(
                project_id=owned_project.id,
                generation_type=body.generation_type,
                target=body.target,
                candidate_count=body.candidate_count,
                user_feedback=body.user_feedback,
                session=session,
                workspace_id=ws_id,
            )
            return result
        except ValueError as error:
            err_msg = str(error)
            status_code = 400
            if "unsupported_generation_type" in err_msg:
                status_code = 400
            raise HTTPException(status_code=status_code, detail=err_msg)
        except RuntimeError as error:
            # 候选生成失败（全部失败或低于部分成功下限）
            raise HTTPException(status_code=500, detail=str(error))
        except HTTPException:
            raise
        except ApplicationError:
            raise
        except Exception as error:
            raise HTTPException(
                status_code=500,
                detail=f"Failed to create generation choice group: {error}",
            )


@router.post(
    "/api/projects/{project_id}/choice_groups/{group_id}/regenerate",
    response_model=ChoiceGroupResponse,
)
async def regenerate_choice_group(
    project_id: str,
    group_id: int,
    branch: str | None = Query(None),
    feedback: str | None = Query(None, description="User feedback for regeneration"),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    commit_guard: None = Depends(reject_commit_write),
):
    """重新生成整个 choice group。旧 group 标记为 discarded，新建一个。"""
    owned_project = await require_project_editor(project_id, user, session)
    ws_id = await _resolve_choice_workspace(session, owned_project.id, branch, user.id, require_write=True)

    # Verify the choice group exists and belongs to this project
    query = select(ChoiceGroupModel).where(
        ChoiceGroupModel.id == group_id,
        ChoiceGroupModel.project_id == owned_project.id,
        ChoiceGroupModel.workspace_id == ws_id,
    )
    res = await session.execute(query)
    group = res.scalar_one_or_none()
    if not group:
        raise HTTPException(status_code=404, detail="choice_group_not_found")

    async with llm_context_manager(user, session, project_id=owned_project.id):
        try:
            return await generation_choice_service.regenerate_choice_group(
                project_id=owned_project.id,
                group_id=group_id,
                user_feedback=feedback,
                session=session,
            )
        except ValueError as error:
            err_msg = str(error)
            status_code = 400
            if err_msg == "choice_group_not_found":
                status_code = 404
            elif err_msg == "choice_group_already_resolved":
                status_code = 409
            raise HTTPException(status_code=status_code, detail=err_msg)
        except HTTPException:
            raise
        except ApplicationError:
            raise
        except Exception as error:
            raise HTTPException(
                status_code=500,
                detail=f"Failed to regenerate choice group: {error}",
            )


@router.post(
    "/api/projects/{project_id}/choices/{choice_id}/regenerate",
    response_model=ChoiceGroupResponse,
)
async def regenerate_choice(
    project_id: str,
    choice_id: int,
    branch: str | None = Query(None),
    feedback: str | None = Query(None, description="User feedback for regeneration"),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    commit_guard: None = Depends(reject_commit_write),
):
    """重新生成单个 choice，替代原候选。"""
    owned_project = await require_project_editor(project_id, user, session)
    ws_id = await _resolve_choice_workspace(session, owned_project.id, branch, user.id, require_write=True)

    # Verify the choice exists and belongs to this project
    query = select(ChoiceModel).join(ChoiceGroupModel).where(
        ChoiceModel.id == choice_id,
        ChoiceGroupModel.project_id == owned_project.id,
        ChoiceGroupModel.workspace_id == ws_id,
    )
    res = await session.execute(query)
    choice = res.scalar_one_or_none()
    if not choice:
        raise HTTPException(status_code=404, detail="choice_not_found")

    async with llm_context_manager(user, session, project_id=owned_project.id):
        try:
            return await generation_choice_service.regenerate_choice(
                project_id=owned_project.id,
                choice_id=choice_id,
                user_feedback=feedback,
                session=session,
            )
        except ValueError as error:
            err_msg = str(error)
            status_code = 400
            if err_msg == "choice_not_found":
                status_code = 404
            elif err_msg == "choice_group_already_resolved":
                status_code = 409
            raise HTTPException(status_code=status_code, detail=err_msg)
        except HTTPException:
            raise
        except ApplicationError:
            raise
        except Exception as error:
            raise HTTPException(
                status_code=500,
                detail=f"Failed to regenerate choice: {error}",
            )
