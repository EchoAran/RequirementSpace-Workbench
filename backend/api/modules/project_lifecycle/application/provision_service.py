"""项目初始化：零项目账号一次建项即进入可写任务分支。

本用例是 Web 空白建项、引导式建项和创建前候选共用的唯一初始化实现。它复用 A01/A02
的账号校验、外层事务与回执协议：一次调用内建立项目、owner 成员、受保护 main、初始
工作区与基线 commit、创建者负责的可编辑任务分支、知识绑定与审计；失败整体回滚。

基础建项不调用工作台模型：名称与原始意图必须由调用方明确提供，描述允许明确为空。
生成名称/描述或初始对象是独立的显式生成能力，由调用方先完成再提交同一份输入。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from backend.api.modules.version_control.public import (
    BranchCreateRequest,
    create_branch,
    create_initial_workspace,
    finalize_initial_commit,
)
from backend.application.access import load_principal
from backend.application.delegation import associate_created_project
from backend.application.errors import ApplicationError
from backend.database.model import (
    AuditLogModel,
    BranchWorkspaceModel,
    ProjectMemberModel,
    ProjectModel,
    RequirementBranchModel,
    beijing_now,
)
from backend.services.knowledge.workspace import KnowledgeWorkspaceService

DEFAULT_BRANCH_PREFIX = "task-"
RESERVED_BRANCH_NAMES = frozenset({"main"})

_WORKSPACE_ERROR_STATUS = {
    "workspace_not_found": 404,
    "forbidden": 403,
    "workspace_inactive": 400,
}


@dataclass(frozen=True)
class ProvisionProjectCommand:
    """显式建项输入；描述允许明确为空，名称与初始意图必须明确。

    建项 owner 由当前已授权的操作身份决定（见 ``provision_actor``），命令不携带 owner，
    因此任何入口都无法把项目归到另一个账号。
    """

    name: str
    initial_intent: str
    description: str | None = None
    initial_branch_name: str | None = None
    knowledge_refs: tuple[str, ...] = ()
    # 创建前候选的生成内容：只写入新的可编辑分支，main 保持原始意图与基线。
    initial_payload: dict[str, Any] | None = None


def provision_actor(session) -> int:
    """建项操作身份：取自已登记的当前操作，缺上下文时明确拒绝。"""
    operation = session.info.get("operation")
    actor_user_id = getattr(operation, "actor_user_id", None)
    if actor_user_id is None:
        raise ApplicationError(
            "write_operation_required",
            500,
            detail={
                "code": "write_operation_required",
                "reason": "project provisioning must run in an authorized operation",
            },
        )
    return int(actor_user_id)


@dataclass(frozen=True)
class ProvisionedProject:
    project_public_id: str
    name: str
    description: str
    main_branch_public_id: str
    initial_commit_public_id: str
    editable_branch_public_id: str
    editable_branch_name: str
    editable_workspace_id: int
    model_revision: int
    view_links: dict[str, str]


class ProjectProvisionService:
    async def provision(self, command: ProvisionProjectCommand, session) -> ProvisionedProject:
        owner_user_id = provision_actor(session)
        name = _required_text(command.name, "project_name_required")
        intent = _required_text(command.initial_intent, "initial_intent_required")
        description = (command.description or "").strip()
        branch_name = _branch_name(command, owner_user_id)
        knowledge_refs = _dedupe(command.knowledge_refs)

        await load_principal(session, owner_user_id)

        project = ProjectModel(
            name=name,
            description=description,
            user_requirements=intent,
            owner_user_id=owner_user_id,
        )
        session.add(project)
        await session.flush()

        # owner 成员与项目同批建立；不再依赖 ORM 插入监听隐式写成员。
        session.add(
            ProjectMemberModel(
                project_id=project.id,
                user_id=owner_user_id,
                role="owner",
                status="active",
                joined_at=beijing_now(),
            )
        )
        await session.flush()

        main_branch, commit = await session.run_sync(
            lambda db: _initialize_main(db, project)
        )

        editable_detail = await session.run_sync(
            lambda db: create_branch(
                db,
                project.id,
                BranchCreateRequest(name=branch_name),
                user_id=owner_user_id,
                responsible_user_id=owner_user_id,
            )
        )
        editable_branch = await self._load_branch(
            session, project.id, editable_detail.public_id
        )
        editable_workspace = await self._load_workspace(session, editable_branch.id)

        for workspace_ref in knowledge_refs:
            await self._bind_knowledge(session, workspace_ref, project)

        if command.initial_payload:
            from backend.api.modules.project_lifecycle.application.creation_service import (
                ProjectCreationService,
            )

            # 生成内容归属新的可编辑分支：显式指定本次写入目标，main 不受影响。
            operation = session.info.get("operation")
            if operation is not None:
                operation.target_workspace_id = editable_workspace.id
            await ProjectCreationService().apply_creation_payload_to_workspace(
                payload=command.initial_payload,
                project=project,
                workspace_id=editable_workspace.id,
                session=session,
            )
            await session.flush()
            await session.refresh(editable_workspace)

        session.add(
            AuditLogModel(
                project_id=project.id,
                actor_user_id=owner_user_id,
                action_type="project_provisioned",
                summary=f"初始化项目 {project.name}",
                target_type="project",
                target_id=project.public_id,
                payload={
                    "main_branch_public_id": main_branch.public_id,
                    "editable_branch_public_id": editable_branch.public_id,
                    "initial_commit_public_id": commit.public_id,
                    "knowledge_refs": list(knowledge_refs),
                },
            )
        )
        await session.flush()

        # 委托连接以本次建项关联新项目；与项目初始化同一事务，失败整体回滚。
        await associate_created_project(session, project.public_id)

        provisioned = ProvisionedProject(
            project_public_id=project.public_id,
            name=project.name,
            description=project.description,
            main_branch_public_id=main_branch.public_id,
            initial_commit_public_id=commit.public_id,
            editable_branch_public_id=editable_branch.public_id,
            editable_branch_name=editable_branch.name,
            editable_workspace_id=editable_workspace.id,
            model_revision=editable_workspace.model_revision,
            view_links=_view_links(
                project.public_id, editable_branch.public_id
            ),
        )
        # 活动游标只有在活动事件落盘后才可判定：共享初始化自己登记收尾写入，
        # 空白、确认、接受与暂缓因此都得到同一份含原修订与原游标的结果。
        from backend.application.operations import register_finalize_hook

        register_finalize_hook(session, provision_result_hook(provisioned))
        return provisioned

    @staticmethod
    async def _load_branch(session, project_id: int, branch_public_id: str):
        branch = await session.scalar(
            select(RequirementBranchModel).where(
                RequirementBranchModel.project_id == project_id,
                RequirementBranchModel.public_id == branch_public_id,
            )
        )
        if branch is None:
            raise ApplicationError("branch_not_found", 404)
        return branch

    @staticmethod
    async def _load_workspace(session, branch_id: int):
        workspace = await session.scalar(
            select(BranchWorkspaceModel).where(
                BranchWorkspaceModel.branch_id == branch_id
            )
        )
        if workspace is None:
            raise ApplicationError("branch_workspace_not_found", 404)
        return workspace

    @staticmethod
    async def _bind_knowledge(session, workspace_public_id: str, project) -> None:
        try:
            await KnowledgeWorkspaceService.bind_workspace_to_project(
                session=session,
                workspace_public_id=workspace_public_id,
                project_id=project.id,
                owner_user_id=project.owner_user_id,
            )
        except ValueError as error:
            code = str(error)
            raise ApplicationError(
                code,
                _WORKSPACE_ERROR_STATUS.get(code, 400),
            ) from error


def provision_result_payload(
    result: ProvisionedProject,
    activity_cursor: str | None = None,
) -> dict[str, Any]:
    """初始化结果的稳定业务字段；活动游标在活动事件落盘后才可判定。

    游标字段先以占位形式留在结果里：提交边界的收尾写入按同一引用补齐本人建项的游标，
    因此回执正文、重放与 HTTP 响应共享同一份完整结果。
    """
    return {
        "project_id": result.project_public_id,
        "project_name": result.name,
        "project_description": result.description,
        "main_branch_id": result.main_branch_public_id,
        "initial_commit_id": result.initial_commit_public_id,
        "editable_branch_id": result.editable_branch_public_id,
        "editable_branch_name": result.editable_branch_name,
        "editable_workspace_id": result.editable_workspace_id,
        "model_revision": result.model_revision,
        "activity_cursor": activity_cursor,
        "view_links": dict(result.view_links),
        "message": "project_created",
    }


def branch_activity_cursor(session, branch_public_id: str) -> str:
    """同步游标读取：提交边界内的收尾写入与 HTTP 提交后读取共用同一事实。"""
    row = session.execute(
        select(
            RequirementBranchModel.public_id,
            BranchWorkspaceModel.activity_sequence,
        )
        .join(
            BranchWorkspaceModel,
            BranchWorkspaceModel.branch_id == RequirementBranchModel.id,
        )
        .where(RequirementBranchModel.public_id == branch_public_id)
    ).one()
    from backend.application.operations import workspace_activity_cursor

    return workspace_activity_cursor(row[0], row[1])


def apply_activity_cursor(operation, result: dict | None, cursor: str) -> None:
    """把同一次建项的游标写进服务结果与已登记的回执结果。

    非 HTTP 调用方常常在提交前就把结果快照登记为回执，收尾写入同时补齐这两处，
    因此回执、HTTP 响应与后续重放记录的都是同一份完整结果。
    """
    if result is not None:
        result["activity_cursor"] = cursor
    # 本次建项的活动位置就是可编辑分支的游标；响应头与回执列复用同一事实。
    operation.activity_cursor = cursor
    recorded = operation.result
    if isinstance(recorded, dict):
        for key in ("activity_cursor", "activityCursor"):
            if key in recorded:
                recorded[key] = cursor


def provision_result_hook(provisioned: ProvisionedProject):
    """提交边界内确定本次建项的活动游标。

    游标只有在活动事件落盘后才可判定，因此必须在这里取值；响应、草稿终态与幂等回执
    因此共享同一份完整结果，不会随后续编辑或并发写入漂移。
    """

    def hook(session, operation) -> None:
        apply_activity_cursor(
            operation,
            None,
            branch_activity_cursor(session, provisioned.editable_branch_public_id),
        )

    return hook


def _initialize_main(db, project):
    branch, workspace = create_initial_workspace(db, project)
    commit = finalize_initial_commit(db, project, branch, workspace)
    return branch, commit


def _required_text(value: str | None, code: str) -> str:
    text = (value or "").strip()
    if not text:
        raise ApplicationError(code, 422)
    return text


def _branch_name(command: ProvisionProjectCommand, owner_user_id: int) -> str:
    explicit = (command.initial_branch_name or "").strip()
    if explicit in RESERVED_BRANCH_NAMES:
        raise ApplicationError(
            "branch_name_reserved",
            409,
            detail={"code": "branch_name_reserved", "branch_name": explicit},
        )
    if explicit:
        return explicit
    # 默认命名规则由服务明示：每个账号在新建项目内的任务分支固定为 task-<用户ID>。
    return f"{DEFAULT_BRANCH_PREFIX}{owner_user_id}"


def _dedupe(values) -> tuple[str, ...]:
    seen: list[str] = []
    for value in values or ():
        text = str(value).strip()
        if text and text not in seen:
            seen.append(text)
    return tuple(seen)


def _view_links(project_public_id: str, branch_public_id: str) -> dict[str, str]:
    branch_query = f"?branch={branch_public_id}"
    return {
        "overview": f"/projects/{project_public_id}/overview{branch_query}",
        "repository": f"/projects/{project_public_id}/repo{branch_query}",
    }
