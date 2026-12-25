"""A04 用例共用的工作区准备、单项写入与共享应用命令调用。"""

from sqlalchemy import select

from backend.api.modules.requirements_core.public import apply_requirement_operations
from backend.application.executor import ApplicationExecutor
from backend.application.operations import prepare_application_operation
from backend.database.model import BranchWorkspaceModel, ProjectModel, RequirementBranchModel
from backend.tests.project_lifecycle.helpers import provision


async def provision_workspace(client, *, name: str = "A04 项目") -> dict:
    response = await provision(client, name=name, intent="在 Agent 中澄清和修改需求")
    assert response.status_code in (200, 201), response.text
    body = response.json()
    return {
        "project_id": body["projectId"],
        "branch": body["editableBranchId"],
        "revision": body["modelRevision"],
    }


async def db_ids(env, project_id: str) -> dict:
    """把公开标识换成库内主键，供直接断言模型事实使用。"""
    async with env.factory() as session:
        project_db_id = await session.scalar(
            select(ProjectModel.id).where(ProjectModel.public_id == project_id)
        )
        editable_branch = await session.scalar(
            select(RequirementBranchModel).where(
                RequirementBranchModel.project_id == project_db_id,
                RequirementBranchModel.name != "main",
            )
        )
        workspace = await session.scalar(
            select(BranchWorkspaceModel).where(
                BranchWorkspaceModel.branch_id == editable_branch.id
            )
        )
        return {
            "project_db_id": int(project_db_id),
            "branch_db_id": int(editable_branch.id),
            "workspace_id": int(workspace.id),
        }


async def logical_uuid(session, model, row_id: int) -> str:
    return await session.scalar(select(model.logical_uuid).where(model.id == row_id))


async def create_feature(
    client,
    project_id: str,
    branch: str,
    *,
    name: str,
    revision: int | None = None,
):
    headers = {"X-Model-Revision": str(revision)} if revision is not None else None
    return await client.post(
        f"/api/projects/{project_id}/features",
        params={"branch": branch},
        json={"name": name, "description": f"{name} 描述"},
        headers=headers,
    )


async def apply_via_application(
    env,
    *,
    project_id: str,
    branch: str,
    actor_user_id: int,
    operations: list[dict],
    idempotency_key: str | None = None,
    expected_revision: int | None = None,
    confirmation_status: str | None = None,
) -> dict:
    """用共享应用入口执行同一组类型化操作，并登记中立结果作为回执。"""
    payload: dict = {"operations": operations}
    if confirmation_status is not None:
        payload["confirmation_status"] = confirmation_status
    async with env.factory() as session:
        project_db_id = await session.scalar(
            select(ProjectModel.id).where(ProjectModel.public_id == project_id)
        )
        operation = await prepare_application_operation(
            session,
            action="requirement.operations.apply",
            actor_user_id=actor_user_id,
            project_public_id=project_id,
            branch_ref=branch,
            payload=payload,
            expected_model_revision=expected_revision,
            idempotency_key=idempotency_key,
        )

        async def _run():
            outcome = await apply_requirement_operations(
                session,
                project_id=project_db_id,
                workspace_id=operation.target_workspace_id,
                operations=operations,
                confirmation_status=confirmation_status,
            )
            # 带幂等键的调用在提交前登记中立结果：同键重放拿到同一份引用映射与影响。
            operation.record_result(outcome.payload())
            return outcome

        outcome = await ApplicationExecutor(session).execute(_run)
    return outcome.payload()
