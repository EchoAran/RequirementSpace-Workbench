"""通用节点确认状态变更 API

允许前端通过 node_kind + node_id 任意修改任一节点的 confirmation_status。
支持单节点更新和批量更新，每次变更自动记录审计日志。
"""
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.actor_context import get_actor_context
from backend.api.dependencies.auth import get_current_user
from backend.api.dependencies.version_control import reject_commit_write
from backend.api.base_schema import ConfirmationStatusEnum
from backend.api.modules.requirements_core.node_status.application.commands import (
    NodeStatusCommands,
)
from backend.api.modules.requirements_core.node_status.application.confirmation_service import (
    BatchUpdateNodeStatusCommand,
    UpdateNodeStatusCommand,
)
from backend.application.context import Principal
from backend.application.executor import ApplicationExecutor
from backend.core.actor_context import ActorContext
from backend.database.database import get_session
from backend.database.model import UserModel

router = APIRouter(prefix="/api/projects/{project_id}/node-status", tags=["node-status"])

commands = NodeStatusCommands()


class UpdateNodeStatusRequest(BaseModel):
    node_kind: str
    node_id: int
    confirmation_status: ConfirmationStatusEnum


class BatchUpdateNodeStatusRequest(BaseModel):
    """批量更新：一组 node_kind + node_id 统一设为同一状态"""
    nodes: list[UpdateNodeStatusRequest]
    confirmation_status: ConfirmationStatusEnum


@router.patch("")
async def update_node_status(
    project_id: str,
    req: UpdateNodeStatusRequest,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    actor: ActorContext = Depends(get_actor_context),
    session: AsyncSession = Depends(get_session),
    commit_guard: None = Depends(reject_commit_write),
):
    command = UpdateNodeStatusCommand(
        node_kind=req.node_kind,
        node_id=req.node_id,
        confirmation_status=req.confirmation_status.value,
    )
    result = await ApplicationExecutor(session).execute(
        lambda: commands.update_status(
            session,
            Principal(user_id=user.id, request_id=actor.request_id),
            project_id,
            branch,
            command,
        )
    )
    return {
        "success": True,
        "confirmation_status": result.confirmation_status,
        "decision_task_id": result.decision_task_id,
        "decision_task_ref": result.decision_task_ref,
    }


@router.patch("/batch")
async def batch_update_node_status(
    project_id: str,
    req: BatchUpdateNodeStatusRequest,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    actor: ActorContext = Depends(get_actor_context),
    session: AsyncSession = Depends(get_session),
    commit_guard: None = Depends(reject_commit_write),
):
    """批量更新一组节点的确认状态为统一值。"""
    command = BatchUpdateNodeStatusCommand(
        nodes=[
            UpdateNodeStatusCommand(
                node_kind=node.node_kind,
                node_id=node.node_id,
                confirmation_status=req.confirmation_status.value,
            )
            for node in req.nodes
        ],
        confirmation_status=req.confirmation_status.value,
    )
    result = await ApplicationExecutor(session).execute(
        lambda: commands.batch_update_status(
            session,
            Principal(user_id=user.id, request_id=actor.request_id),
            project_id,
            branch,
            command,
        )
    )
    return {
        "success": True,
        "updated_count": result.updated_count,
        "results": result.results,
        "errors": result.errors,
    }
