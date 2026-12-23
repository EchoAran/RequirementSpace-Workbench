from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import get_current_user
from backend.api.modules.project_lifecycle.application.provision_service import (
    ProjectProvisionService,
    ProvisionProjectCommand,
    provision_result_payload,
)
from backend.api.modules.project_lifecycle.schemas.blank import (
    BlankProjectCreateRequest,
)
from backend.api.modules.project_lifecycle.schemas.provision import (
    ProjectProvisionResponse,
)
from backend.application.executor import ApplicationExecutor
from backend.database.database import get_session
from backend.database.model import UserModel

router = APIRouter(
    prefix="/api/blank_projects",
    tags=["blank_project"],
)


async def provision_response_payload(session, provisioned) -> dict:
    """提交后的建项响应：游标取共享初始化在事务内确定的快照。

    这里不重新查询当前游标——那会把响应组装期间发生的其他写入算进本次建项结果。
    """
    return provision_result_payload(
        provisioned, session.info["operation"].activity_cursor
    )


@router.post(
    "",
    response_model=ProjectProvisionResponse,
)
async def create_blank_project(
    request: BlankProjectCreateRequest,
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """显式建项：基础初始化不调用工作台模型。"""
    command = ProvisionProjectCommand(
        name=request.name,
        description=request.description,
        initial_intent=request.initial_intent,
        initial_branch_name=request.initial_branch_name,
        knowledge_refs=tuple(request.knowledge_refs),
    )

    # 共享初始化自己登记游标收尾写入：HTTP 与非 HTTP 入口得到同一份完整结果。
    provisioned = await ApplicationExecutor(session).execute(
        lambda: ProjectProvisionService().provision(command, session)
    )
    return await provision_response_payload(session, provisioned)
