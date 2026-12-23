"""共同业务动作合同。

每个可幂等调用的业务动作在这里单处定义：动作码、业务载荷字段、真实资源范围与当前
权限解析。HTTP 适配层只负责从请求里取出这些字段，非 HTTP 调用方直接传入业务载荷与
资源标识；两者得到相同的资源范围、载荷和摘要，不会因为传输包装不同而分裂命名空间。

资源身份使用不变标识：项目 `public_id`、分支 `public_id`、成员/候选等主键。分支名只是
输入别名，改名不会改变动作的资源范围。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
import uuid
from dataclasses import dataclass, field
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.access import (
    load_principal,
    require_project_role,
    resolve_branch_access,
)
from backend.application.capabilities import (
    CHOICE_ACCEPT,
    CHOICE_DISCARD,
    CHOICE_GROUP_GENERATE,
    CHOICE_OPERATIONS_SUBMIT,
    CHOICE_REJECT,
    NODE_STATUS_BATCH_UPDATE,
    NODE_STATUS_UPDATE,
    PROJECT_MEMBER_ADD,
    PROJECT_MEMBER_REMOVE,
    PROJECT_MEMBER_UPDATE,
    REQUIREMENT_OPERATIONS_APPLY,
)
from backend.api.modules.decision_workflow.public import (
    ChoiceActionResponse,
    ChoiceGroupResponse,
)
from backend.api.modules.project_lifecycle.public import (
    ProjectMemberResponse,
    ProjectProvisionResponse,
)
from backend.api.modules.version_control.public import ApplyAndCommitResponse
from backend.application.errors import ApplicationError
from backend.application.operations import WRITE_BASIS_INITIALIZATION, WRITE_BASIS_USER

READ_ONLY_DETAIL = "Branch is read-only or protected for current user"

# 需求模型 CRUD、版本与项目生命周期动作码。稳定动作码是幂等命名空间的一部分，
# 改名或复用会让既有回执失效，因此与入口路由名解耦。
BRANCH_CREATE = "branch.create"
BRANCH_RENAME = "branch.rename"
BRANCH_DELETE = "branch.delete"
BRANCH_RESPONSIBLE_TRANSFER = "branch.responsible.transfer"
PROJECT_UPDATE = "project.update"
PROJECT_DELETE = "project.delete"
COMMIT_CREATE = "version.commit.create"
COMMIT_REVERT = "version.commit.revert"
MERGE_REQUEST_CREATE = "version.merge_request.create"
MERGE_REQUEST_MERGE = "version.merge_request.merge"
PROJECT_BLANK_CREATE = "project.blank.create"
SHADOW_DRAFT_COMMIT = "requirement.shadow.commit"
PERCEPTION_SLOT_CONFIRM = "perception.slot_filling.confirm"
# 生成草稿确认：把草稿载荷落库为需求模型事实，必须按写入工作区的修订做 CAS。
AI_ADD_CONFIRM = "requirement.ai_add.confirm"
ACTOR_GENERATION_CONFIRM = "requirement.actor_generation.confirm"
FEATURE_GENERATION_CONFIRM = "requirement.feature_generation.confirm"
FLOW_GENERATION_CONFIRM = "requirement.flow_generation.confirm"
SCENARIO_GENERATION_CONFIRM = "requirement.scenario_generation.confirm"
AC_GENERATION_CONFIRM = "requirement.acceptance_criteria_generation.confirm"
SCOPE_GENERATION_CONFIRM = "requirement.scope_generation.confirm"
ISSUE_REPAIR_CONFIRM = "requirement.issue_repair.confirm"
KANO_SKIP = "requirement.scope.kano.skip"
KANO_RESET = "requirement.scope.kano.reset"
TASK_CONFIRM_NODE = "collaboration.task.confirm_node"
TASK_CONFIRM_NODES = "collaboration.task.confirm_nodes"
TASK_DECIDE = "collaboration.task.decide"
TASK_CANCEL = "collaboration.task.cancel"
APPLY_AND_COMMIT = "version_control.apply_and_commit"
# 建项草稿确认在账号范围内建立新项目与首个工作区：初始化写入，不推进既有模型修订。
PROJECT_CREATION_CONFIRM = "project.creation.confirm"
PROJECT_CREATION_CHOICE_ACCEPT = "project.creation.choice.accept"
# 暂缓同样初始化项目并迁移候选，属于账号级初始化写入。
PROJECT_CREATION_CHOICE_DEFER = "project.creation.choice.defer"
PROJECT_CONFIGURATION_UPDATE = "project.configuration.update"
GENERATION_STRATEGIES_UPDATE = "project.generation_strategy.update"
GENERATION_STRATEGIES_DELETE = "project.generation_strategy.delete"
PROJECT_KNOWLEDGE_CONFIG_UPDATE = "project.knowledge_config.update"
PROJECT_MERGE_POLICY_UPDATE = "project.merge_policy.update"
PROJECT_STAGE_TRANSITION = "project.stage.transition"
PERCEPTION_SLOT_DELETE = "project.perception_slot.delete"
FINDING_STATUS_UPDATE = "diagnosis.finding.status.update"


@dataclass(frozen=True)
class ActionTarget:
    """一次业务动作的真实目标：不变资源身份 + 规范化业务载荷。"""

    project_public_id: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)
    branch_public_id: str | None = None
    branch_ref: str | None = None
    workspace_id: int | None = None
    project_db_id: int | None = None
    identity_alias: str | None = None
    branch_exists: bool = False
    owner_user_id: int | None = None
    actor_role: str | None = None
    account_scope: bool = False
    resources: tuple[tuple[str, str], ...] = ()

    @property
    def resource_scope(self) -> str:
        parts = ["account"] if self.account_scope else [f"project={self.project_public_id}"]
        if self.branch_public_id is not None:
            parts.append(f"branch={self.branch_public_id}")
        for key, value in self.resources:
            parts.append(f"{key}={value}")
        return ";".join(parts)


Resolver = Callable[
    [AsyncSession, int, Mapping[str, Any]],
    Awaitable[ActionTarget],
]


@dataclass(frozen=True)
class BusinessAction:
    operation_id: str
    payload_body_keys: tuple[str, ...]
    payload_query_keys: tuple[str, ...]
    resource_keys: tuple[str, ...]
    resolve: Resolver
    # 用户写入必须携带前置修订；初始化/系统写入由动作本身显式声明依据。
    write_basis: str = WRITE_BASIS_USER
    # 用命令合同把请求体规范化成业务载荷：HTTP 与非 HTTP 入口据此得到同一份幂等摘要。
    normalize_payload: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None
    # 端点的公开成功模式：非 HTTP 入口登记的中立结果按它序列化成可回放的响应正文，
    # 因此首次响应与同键重放看到的是同一份公开形状，而不是内部字段。
    response_model: Any = None
    # 正式 HTTP 成功状态码：非 HTTP 入口写入回执和跨端重放使用同一状态码。
    success_status: int = 200
    # 个别命令（普通提交）允许正文携带预期模型修订；HTTP 适配层把它与请求头
    # 归一为同一前置条件，两边同时出现冲突值时明确拒绝。
    expected_revision_from_body: bool = False

    def business_payload(self, inputs: Mapping[str, Any]) -> dict[str, Any]:
        body = inputs.get("body") or {}
        query = inputs.get("query") or {}
        payload: dict[str, Any] = {}
        if isinstance(body, Mapping):
            if self.payload_body_keys == ("*",):
                payload.update(body)
            else:
                for key in self.payload_body_keys:
                    if key in body:
                        payload[key] = body[key]
        for key in self.payload_query_keys:
            if key in query:
                payload[key] = query[key]
        if self.normalize_payload is not None:
            return self.normalize_payload(payload)
        return payload


def _normalize(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _target(
    project,
    branch=None,
    *,
    payload: Mapping[str, Any] | None = None,
    resources: Mapping[str, Any] | None = None,
    identity: str | None = None,
    identity_alias: str | None = None,
    branch_exists: bool = False,
    owner_user_id: int | None = None,
    actor_role: str | None = None,
) -> ActionTarget:
    return ActionTarget(
        project_public_id=project.public_id,
        project_db_id=project.id,
        payload=dict(payload or {}),
        branch_public_id=(
            branch.branch.public_id if branch is not None else identity
        ),
        branch_ref=branch.branch.name if branch is not None else None,
        workspace_id=branch.workspace.id if branch is not None and branch.workspace else None,
        identity_alias=identity_alias,
        branch_exists=branch is not None or branch_exists,
        owner_user_id=owner_user_id,
        actor_role=actor_role,
        resources=tuple(
            sorted((key, _normalize(value)) for key, value in (resources or {}).items())
        ),
    )


def _account_target(*, payload: Mapping[str, Any] | None = None) -> ActionTarget:
    """账号级动作（如空白建项）的目标：还没有既有项目可归属，按账号范围幂等。"""
    return ActionTarget(
        account_scope=True,
        payload=dict(payload or {}),
    )


async def _recover_action_target(
    session,
    inputs: Mapping[str, Any],
    *,
    operation_id: str,
    alias: str,
    missing_code: str,
    project_public_id: str | None = None,
    branch_ref: str | None = None,
) -> ActionTarget:
    """目标对象成功后消失时，用同用户、同动作、同键、同别名的回执恢复作用域。

    恢复的只是身份事实，作用域先限定到请求项目与请求显式目标，再按当前角色与
    分支写权限重新判定；换到另一个分支重试不会命中原回执。
    """
    from sqlalchemy import select

    from backend.database.model import OperationReceiptModel

    actor_user_id = inputs.get("actor_user_id")
    idempotency_key = inputs.get("idempotency_key")
    receipt = None
    if actor_user_id is not None and idempotency_key is not None:
        statement = select(OperationReceiptModel).where(
            OperationReceiptModel.operation_id == operation_id,
            OperationReceiptModel.idempotency_key == idempotency_key,
            OperationReceiptModel.actor_user_id == actor_user_id,
            OperationReceiptModel.resource_alias == alias,
        )
        if project_public_id is not None:
            statement = statement.where(
                OperationReceiptModel.resource_scope.startswith(
                    f"project={project_public_id};", autoescape=True
                )
            )
        receipt = (
            await session.execute(statement.order_by(OperationReceiptModel.id.desc()))
        ).scalars().first()
    if receipt is None:
        raise ApplicationError(missing_code, 404)

    parts = {
        key: value
        for key, _, value in (chunk.partition("=") for chunk in receipt.resource_scope.split(";"))
        if key
    }
    await load_principal(session, actor_user_id)
    access = await require_project_role(session, parts["project"], actor_user_id, ["editor"])
    if project_public_id is not None and parts.get("project") != project_public_id:
        raise ApplicationError(missing_code, 404)
    if branch_ref is not None:
        requested = await resolve_branch_access(
            session,
            access.project.id,
            branch_ref,
            actor_user_id,
            require_write=True,
            read_only_detail=READ_ONLY_DETAIL,
        )
        if requested.branch.public_id != parts.get("branch"):
            raise ApplicationError(missing_code, 404)
        branch = requested
    else:
        branch = await resolve_branch_access(
            session,
            access.project.id,
            parts.get("branch"),
            actor_user_id,
            require_write=True,
            read_only_detail=READ_ONLY_DETAIL,
        )
    resources = {
        key: value for key, value in parts.items() if key not in {"project", "branch"}
    }
    return _target(
        access.project,
        branch,
        payload=_payload(inputs),
        resources=resources,
        identity_alias=alias,
    )


def _branch_ref(inputs: Mapping[str, Any], *, body_supported: bool = False) -> str | None:
    """按动作声明的输入来源解析真实目标。

    只有明确把 ``branch_ref`` 纳入命令合同的动作用正文取值；被 DTO 忽略的额外字段
    不得改变授权、版本目标或资源定位。其余动作只认 query 的 ``branch``/``branch_ref``。
    """
    value = None
    if body_supported:
        body = inputs.get("body")
        if isinstance(body, Mapping):
            value = body.get("branch_ref")
    if value is None:
        query = inputs.get("query") or {}
        value = query.get("branch") or query.get("branch_ref")
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def _project_ref(inputs: Mapping[str, Any], body_key: str = "project_id") -> str:
    path = inputs.get("path") or {}
    project = path.get("project_id")
    if project is None:
        body = inputs.get("body") or {}
        project = body.get(body_key) if isinstance(body, Mapping) else None
    if project is None:
        raise ApplicationError("project_required", 400, detail="project_required")
    return str(project)


async def _resolve_branch_action(
    session: AsyncSession,
    actor_user_id: int,
    inputs: Mapping[str, Any],
    *,
    payload: Mapping[str, Any],
    resources: Mapping[str, Any] | None,
    roles: list[str],
    require_write: bool,
    body_branch_ref: bool = False,
) -> ActionTarget:
    project_public_id = _project_ref(inputs)
    await load_principal(session, actor_user_id)
    access = await require_project_role(session, project_public_id, actor_user_id, roles)
    branch = await resolve_branch_access(
        session,
        access.project.id,
        _branch_ref(inputs, body_supported=body_branch_ref),
        actor_user_id,
        require_write=require_write,
        read_only_detail=READ_ONLY_DETAIL,
    )
    return _target(access.project, branch, payload=payload, resources=resources)


async def _resolve_project_action(
    session: AsyncSession,
    actor_user_id: int,
    inputs: Mapping[str, Any],
    *,
    payload: Mapping[str, Any],
    resources: Mapping[str, Any] | None,
    roles: list[str],
) -> ActionTarget:
    project_public_id = _project_ref(inputs)
    await load_principal(session, actor_user_id)
    access = await require_project_role(session, project_public_id, actor_user_id, roles)
    return _target(access.project, payload=payload, resources=resources)


def _resource(inputs: Mapping[str, Any], key: str) -> dict[str, Any]:
    path = inputs.get("path") or {}
    if key not in path:
        raise ApplicationError("invalid_operation_target", 400, detail=f"missing {key}")
    return {key: path[key]}


def _payload(inputs: Mapping[str, Any]) -> dict[str, Any]:
    payload = inputs.get("payload")
    return dict(payload) if isinstance(payload, Mapping) else {}


def _provision_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """建项业务载荷按 CreateProject 合同规范化：被忽略字段不进入摘要。"""
    from backend.api.modules.project_lifecycle.public import (
        normalize_provision_payload,
    )

    return normalize_provision_payload(payload)


def _branch_responsible_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """分支转交的业务载荷由该命令 DTO 规范化：请求体多带的字段不进入摘要。"""
    from backend.api.modules.version_control.public import (
        normalize_branch_responsible_payload,
    )

    return normalize_branch_responsible_payload(payload)


async def _resolve_node_status(session, actor_user_id, inputs) -> ActionTarget:
    payload = _payload(inputs)
    return await _resolve_branch_action(
        session,
        actor_user_id,
        inputs,
        payload=payload,
        resources=None,
        roles=["editor"],
        require_write=True,
    )


async def _resolve_node_status_batch(session, actor_user_id, inputs) -> ActionTarget:
    payload = _payload(inputs)
    return await _resolve_branch_action(
        session,
        actor_user_id,
        inputs,
        payload=payload,
        resources=None,
        roles=["editor"],
        require_write=True,
    )


async def _resolve_member_add(session, actor_user_id, inputs) -> ActionTarget:
    payload = _payload(inputs)
    return await _resolve_project_action(
        session, actor_user_id, inputs, payload=payload, resources=None, roles=["admin"]
    )


async def _resolve_member_update(session, actor_user_id, inputs) -> ActionTarget:
    payload = _payload(inputs)
    return await _resolve_project_action(
        session,
        actor_user_id,
        inputs,
        payload=payload,
        resources=_resource(inputs, "member_id"),
        roles=["admin"],
    )


async def _resolve_member_remove(session, actor_user_id, inputs) -> ActionTarget:
    return await _resolve_project_action(
        session,
        actor_user_id,
        inputs,
        payload={},
        resources=_resource(inputs, "member_id"),
        roles=["admin"],
    )


async def _resolve_choice_accept(session, actor_user_id, inputs) -> ActionTarget:
    payload = _payload(inputs)
    return await _resolve_branch_action(
        session,
        actor_user_id,
        inputs,
        payload=payload,
        resources=_resource(inputs, "choice_id"),
        roles=["editor"],
        require_write=True,
    )


async def _resolve_choice_reject(session, actor_user_id, inputs) -> ActionTarget:
    return await _resolve_branch_action(
        session,
        actor_user_id,
        inputs,
        payload={},
        resources=_resource(inputs, "choice_id"),
        roles=["editor"],
        require_write=True,
    )


async def _resolve_choice_discard(session, actor_user_id, inputs) -> ActionTarget:
    return await _resolve_branch_action(
        session,
        actor_user_id,
        inputs,
        payload={},
        resources=_resource(inputs, "group_id"),
        roles=["editor"],
        require_write=True,
    )


async def _resolve_choice_group_generate(session, actor_user_id, inputs) -> ActionTarget:
    payload = _payload(inputs)
    return await _resolve_branch_action(
        session,
        actor_user_id,
        inputs,
        payload=payload,
        resources=None,
        roles=["editor"],
        require_write=True,
    )


def _crud_resolver(resource_key: str | None):
    """需求模型 CRUD：项目 + 请求分支的 editor 写权限，实体主键进入资源范围。"""

    async def resolve(session, actor_user_id, inputs):
        return await _resolve_branch_action(
            session,
            actor_user_id,
            inputs,
            payload=_payload(inputs),
            resources=_resource(inputs, resource_key) if resource_key else None,
            roles=["editor"],
            require_write=True,
        )

    return resolve


def _typed_single_resolver(operation_id: str):
    """类型化单项需求写入：与 HTTP 路由共用同一应用层操作合同。"""

    async def resolve(session, actor_user_id, inputs):
        from backend.api.modules.requirements_core.public import (
            resolve_typed_single_action,
        )

        return await resolve_typed_single_action(
            session, operation_id, actor_user_id, inputs
        )

    return resolve


async def _resolve_branch_create(session, actor_user_id, inputs) -> ActionTarget:
    """新分支工作区是初始化写入：从源分支/提交恢复事实，没有可比较的前置修订。"""
    project_public_id = _project_ref(inputs)
    payload = _payload(inputs)
    await load_principal(session, actor_user_id)
    access = await require_project_role(
        session, project_public_id, actor_user_id, ["owner", "admin", "editor"]
    )
    return _target(
        access.project,
        payload=payload,
        resources={"branch_name": payload.get("name") or ""},
    )


def _public_id(value: str) -> str | None:
    try:
        return str(uuid.UUID(value))
    except (ValueError, AttributeError, TypeError):
        return None


async def _resolve_named_branch(session, actor_user_id, inputs) -> ActionTarget:
    """分支改名/删除：现存对象归一到 public_id，消失后仅接受 public_id 稳定身份。

    同名新分支因此不会命中旧回执；当前分支动作权限由共同协议在回放之前复查。
    """
    from sqlalchemy import or_, select

    from backend.database.model import RequirementBranchModel

    project_public_id = _project_ref(inputs)
    await load_principal(session, actor_user_id)
    access = await require_project_role(
        session, project_public_id, actor_user_id, ["owner", "admin", "editor"]
    )
    branch_ref = (inputs.get("path") or {}).get("branch_ref")
    ref = "" if branch_ref is None else str(branch_ref)
    normalized = _public_id(ref)
    candidates = {ref}
    if normalized is not None:
        candidates.add(normalized)
    branch = (
        await session.execute(
            select(RequirementBranchModel).where(
                RequirementBranchModel.project_id == access.project.id,
                or_(
                    RequirementBranchModel.name.in_(candidates),
                    RequirementBranchModel.public_id.in_(candidates),
                ),
            )
        )
    ).scalars().first()
    # 授权与回放共用同一规范身份；对象已消失时仅 public_id 形态可作为稳定身份。
    identity = branch.public_id if branch is not None else normalized
    return _target(
        access.project,
        payload=_payload(inputs),
        identity=identity,
        identity_alias=ref,
        branch_exists=branch is not None,
        owner_user_id=branch.created_by_user_id if branch is not None else None,
        actor_role=access.member_role,
    )


async def _resolve_branch_responsible(session, actor_user_id, inputs) -> ActionTarget:
    """分支转交：owner/admin 动作，目标分支按不变 public_id 定位。"""
    from sqlalchemy import or_, select

    from backend.database.model import RequirementBranchModel

    project_public_id = _project_ref(inputs)
    payload = _payload(inputs)
    await load_principal(session, actor_user_id)
    access = await require_project_role(
        session, project_public_id, actor_user_id, ["owner", "admin"]
    )
    branch_ref = str((inputs.get("path") or {}).get("branch_ref") or "")
    branch = (
        await session.execute(
            select(RequirementBranchModel).where(
                RequirementBranchModel.project_id == access.project.id,
                or_(
                    RequirementBranchModel.name == branch_ref,
                    RequirementBranchModel.public_id == branch_ref,
                ),
            )
        )
    ).scalars().first()
    if branch is None:
        raise ApplicationError("branch_not_found", 404)
    # 资源范围只由分支身份决定；接收人进业务载荷参与摘要比对。
    return _target(
        access.project,
        payload=payload,
        identity=branch.public_id,
        identity_alias=branch_ref,
        branch_exists=True,
        owner_user_id=branch.responsible_user_id,
        actor_role=access.member_role,
    )


async def _resolve_commit_revert(session, actor_user_id, inputs) -> ActionTarget:
    # revert 的命令合同确以正文 branch_ref 优先，其次 query。
    return await _resolve_branch_action(
        session,
        actor_user_id,
        inputs,
        payload=_payload(inputs),
        resources=_resource(inputs, "commit_ref"),
        roles=["editor"],
        require_write=True,
        body_branch_ref=True,
    )


async def _resolve_project_update(session, actor_user_id, inputs) -> ActionTarget:
    return await _resolve_project_action(
        session, actor_user_id, inputs, payload=_payload(inputs), resources=None, roles=["editor"]
    )


async def _resolve_project_delete(session, actor_user_id, inputs) -> ActionTarget:
    return await _resolve_project_action(
        session, actor_user_id, inputs, payload={}, resources=None, roles=["owner"]
    )


async def _resolve_version_write(session, actor_user_id, inputs) -> ActionTarget:
    """提交与合并请求不构成需求模型事实：只校验项目编辑权限，不推进模型修订。

    分支可写性由版本模块自身的入口校验（含 main 只读与合并请求路径），这里不重复
    以“只读分支”抢先拒绝，否则会掩盖提交入口自身的输入校验。
    """
    return await _resolve_branch_action(
        session,
        actor_user_id,
        inputs,
        payload=_payload(inputs),
        resources=None,
        roles=["editor"],
        require_write=False,
    )


async def _resolve_blank_project_create(session, actor_user_id, inputs) -> ActionTarget:
    """空白建项：账号级初始化写入，目标是新项目，不是任何既有项目的资源。"""
    await load_principal(session, actor_user_id)
    return _account_target(payload=_payload(inputs))


async def _resolve_mr_merge(session, actor_user_id, inputs) -> ActionTarget:
    """MR 合入写入目标分支工作区：授权、CAS、摘要都落到这条分支上。"""
    from sqlalchemy import select

    from backend.database.model import (
        BranchWorkspaceModel,
        MergeRequestModel,
        RequirementBranchModel,
    )

    project_public_id = _project_ref(inputs)
    await load_principal(session, actor_user_id)
    # 合入是 owner/admin 动作：与 _check_blocking_reasons 的角色要求一致，回放前复查。
    access = await require_project_role(
        session, project_public_id, actor_user_id, ["owner", "admin"]
    )
    mr_ref = str(_resource(inputs, "mr_ref")["mr_ref"])
    reference = (
        MergeRequestModel.id == int(mr_ref)
        if mr_ref.isdigit()
        else MergeRequestModel.public_id == mr_ref
    )
    mr = await session.scalar(
        select(MergeRequestModel).where(
            MergeRequestModel.project_id == access.project.id,
            reference,
        )
    )
    if mr is None:
        raise ApplicationError("merge_request_not_found", 404)
    target_branch = await session.scalar(
        select(RequirementBranchModel).where(
            RequirementBranchModel.id == mr.target_branch_id
        )
    )
    workspace_id = await session.scalar(
        select(BranchWorkspaceModel.id).where(
            BranchWorkspaceModel.branch_id == mr.target_branch_id
        )
    )
    return ActionTarget(
        project_public_id=access.project.public_id,
        project_db_id=access.project.id,
        payload=dict(_payload(inputs)),
        branch_public_id=target_branch.public_id if target_branch is not None else None,
        branch_ref=target_branch.name if target_branch is not None else None,
        workspace_id=workspace_id,
        # 数字主键与 public_id 归一到同一资源范围，避免同一 MR 被拆成两个幂等域。
        resources=(("mr_ref", mr.public_id),),
    )


async def _resolve_shadow_draft_commit(session, actor_user_id, inputs) -> ActionTarget:
    """Shadow 提交写回草稿所属工作区，不按 query 分支猜目标。"""
    from sqlalchemy import select

    from backend.database.model import (
        BranchWorkspaceModel,
        PreviewShadowDraftModel,
        RequirementBranchModel,
    )

    project_public_id = _project_ref(inputs)
    await load_principal(session, actor_user_id)
    access = await require_project_role(session, project_public_id, actor_user_id, ["editor"])
    draft_id = str(_resource(inputs, "draft_id")["draft_id"])
    row = (
        await session.execute(
            select(PreviewShadowDraftModel, RequirementBranchModel)
            .join(
                BranchWorkspaceModel,
                BranchWorkspaceModel.id == PreviewShadowDraftModel.workspace_id,
            )
            .join(
                RequirementBranchModel,
                RequirementBranchModel.id == BranchWorkspaceModel.branch_id,
            )
            .where(
                PreviewShadowDraftModel.project_id == access.project.id,
                PreviewShadowDraftModel.draft_id == draft_id,
            )
        )
    ).first()
    if row is None:
        # 草稿不存在：只在请求项目内、按草稿别名核对回执，命中则按当前写权限重判。
        return await _recover_action_target(
            session,
            inputs,
            operation_id=SHADOW_DRAFT_COMMIT,
            alias=draft_id,
            missing_code="shadow_draft_not_found",
            project_public_id=project_public_id,
        )
    draft, branch = row
    # 授权与写入使用同一个已确认工作区：草稿所属分支的写权限，而非 query 分支。
    confirmed = await resolve_branch_access(
        session,
        access.project.id,
        branch.public_id,
        actor_user_id,
        require_write=True,
        read_only_detail=READ_ONLY_DETAIL,
    )
    return _target(
        access.project,
        confirmed,
        payload=_payload(inputs),
        resources={"draft_id": draft_id},
        identity_alias=draft_id,
    )


async def _resolve_slot_filling_confirm(session, actor_user_id, inputs) -> ActionTarget:
    """槽位确认写回草稿所属项目与请求分支：草稿决定项目，branch 决定写入工作区。"""
    from sqlalchemy import select

    from backend.database.model import GenerativeDraftModel, ProjectModel

    draft_id = str(_resource(inputs, "draft_id")["draft_id"])
    await load_principal(session, actor_user_id)
    draft = await session.scalar(
        select(GenerativeDraftModel).where(
            GenerativeDraftModel.draft_id == draft_id,
            GenerativeDraftModel.owner_user_id == actor_user_id,
        )
    )
    if draft is None:
        # 成功后草稿被删除：回执必须同时匹配请求分支，换分支重试不得命中旧回执。
        return await _recover_action_target(
            session,
            inputs,
            operation_id=PERCEPTION_SLOT_CONFIRM,
            alias=draft_id,
            missing_code="generative_draft_not_found",
            branch_ref=_branch_ref(inputs),
        )
    project = await session.get(ProjectModel, draft.project_id)
    access = await require_project_role(session, project.public_id, actor_user_id, ["editor"])
    branch = await resolve_branch_access(
        session,
        access.project.id,
        _branch_ref(inputs),
        actor_user_id,
        require_write=True,
        read_only_detail=READ_ONLY_DETAIL,
    )
    return _target(
        access.project,
        branch,
        payload=_payload(inputs),
        resources={"draft_id": draft_id},
        identity_alias=draft_id,
    )


async def _recover_account_target(
    session,
    inputs: Mapping[str, Any],
    *,
    operation_id: str,
    alias: str,
    missing_code: str,
) -> ActionTarget:
    """账号级初始化动作成功后草稿被删除：用同用户、同动作、同键的回执恢复作用域。

    账号级动作没有既有项目，恢复只依据回执中已保存的资源范围；找不到回执即明确 404，
    不会为旧记录猜测项目或分支。
    """
    from sqlalchemy import select

    from backend.database.model import OperationReceiptModel

    actor_user_id = inputs.get("actor_user_id")
    idempotency_key = inputs.get("idempotency_key")
    receipt = None
    if actor_user_id is not None and idempotency_key is not None:
        receipt = (
            await session.execute(
                select(OperationReceiptModel).where(
                    OperationReceiptModel.operation_id == operation_id,
                    OperationReceiptModel.idempotency_key == idempotency_key,
                    OperationReceiptModel.actor_user_id == actor_user_id,
                    OperationReceiptModel.resource_alias == alias,
                )
            )
        ).scalars().first()
    if receipt is None:
        raise ApplicationError(missing_code, 404)
    resources = {
        key: value
        for key, _, value in (
            chunk.partition("=") for chunk in receipt.resource_scope.split(";")
        )
        if key and key != "account"
    }
    return ActionTarget(
        account_scope=True,
        payload=_payload(inputs),
        resources=tuple(sorted(resources.items())),
        identity_alias=alias,
    )


def _generation_draft_confirm_resolver(
    operation_id: str,
    *,
    branch_source: str = "query",
    read_only_detail: str = READ_ONLY_DETAIL,
) -> Resolver:
    """生成草稿确认的目标：草稿所属项目 + 实际写入工作区的分支。

    绝大多数 confirm 入口用 query 的 ``branch`` 决定写入工作区；验收标准草稿入口没有
    branch 参数，写入工作区由草稿创建时记录的 ``workspace_id`` 决定，因此按该工作区
    回查分支，不用当前查看分支代替。
    """

    async def resolve(session, actor_user_id, inputs) -> ActionTarget:
        from sqlalchemy import select

        from backend.database.model import (
            BranchWorkspaceModel,
            GenerativeDraftModel,
            ProjectModel,
            RequirementBranchModel,
        )

        draft_id = str(_resource(inputs, "draft_id")["draft_id"])
        await load_principal(session, actor_user_id)
        draft = await session.scalar(
            select(GenerativeDraftModel).where(
                GenerativeDraftModel.draft_id == draft_id
            )
        )
        explicit_project_id = (inputs.get("path") or {}).get("project_id")
        if explicit_project_id is not None:
            explicit_project_id = str(explicit_project_id)
        if draft is None:
            return await _recover_action_target(
                session,
                inputs,
                operation_id=operation_id,
                alias=draft_id,
                missing_code="draft_not_found",
                branch_ref=_branch_ref(inputs),
                project_public_id=explicit_project_id,
            )
        if draft.project_id is None:
            raise ApplicationError("draft_not_found", 404)
        project = await session.get(ProjectModel, draft.project_id)
        if project is None:
            raise ApplicationError("draft_not_found", 404)
        if explicit_project_id is not None and explicit_project_id != project.public_id:
            raise ApplicationError("draft_not_found", 404)
        access = await require_project_role(
            session, project.public_id, actor_user_id, ["editor"]
        )
        payload = _payload(inputs)
        branch_ref = _branch_ref(inputs)
        if branch_source == "draft_workspace":
            draft_payload = draft.payload if isinstance(draft.payload, Mapping) else {}
            branch_public_id = await session.scalar(
                select(RequirementBranchModel.public_id)
                .join(
                    BranchWorkspaceModel,
                    BranchWorkspaceModel.branch_id == RequirementBranchModel.id,
                )
                .where(BranchWorkspaceModel.id == draft_payload.get("workspace_id"))
            )
            branch_ref = branch_public_id
        branch = await resolve_branch_access(
            session,
            access.project.id,
            branch_ref,
            actor_user_id,
            require_write=True,
            read_only_detail=read_only_detail,
        )
        return _target(
            access.project,
            branch,
            payload=payload,
            resources={"draft_id": draft_id},
            identity_alias=draft_id,
        )

    return resolve


async def _resolve_issue_repair_confirm(session, actor_user_id, inputs) -> ActionTarget:
    """修复草稿确认：路径项目 + query 分支决定写入工作区，草稿只提供补丁内容。"""
    return await _resolve_branch_action(
        session,
        actor_user_id,
        inputs,
        payload=_payload(inputs),
        resources={"draft_id": str(_resource(inputs, "draft_id")["draft_id"])},
        roles=["editor"],
        require_write=True,
    )


async def _resolve_kano_write(session, actor_user_id, inputs) -> ActionTarget:
    """KANO 状态写入当前分支工作区；重置还会清空该工作区的范围事实。"""
    return await _resolve_branch_action(
        session,
        actor_user_id,
        inputs,
        payload=_payload(inputs),
        resources=None,
        roles=["editor"],
        require_write=True,
    )


async def _resolve_admin_project_write(
    session, actor_user_id, inputs
) -> ActionTarget:
    """Owner/admin project management writes (configuration, strategy, policy)."""
    return await _resolve_project_action(
        session,
        actor_user_id,
        inputs,
        payload=_payload(inputs),
        resources=None,
        roles=["admin"],
    )


async def _resolve_editor_branch_write(
    session, actor_user_id, inputs
) -> ActionTarget:
    """Editor+ branch writes (stage transition, perception slot, finding status)."""
    return await _resolve_branch_action(
        session,
        actor_user_id,
        inputs,
        payload=_payload(inputs),
        resources=None,
        roles=["editor"],
        require_write=True,
    )


def _normalize_configuration_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    from pydantic import ValidationError

    from backend.api.modules.project_configuration.public import (
        ProjectConfigurationUpdate,
    )

    if not isinstance(payload, Mapping):
        return {}
    try:
        return ProjectConfigurationUpdate.model_validate(payload).model_dump(
            exclude_unset=True
        )
    except ValidationError:
        return dict(payload)


def _normalize_generation_strategy_payload(
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    from pydantic import ValidationError

    from backend.api.modules.project_configuration.public import (
        GenerationStrategyConfigUpdate,
    )

    if not isinstance(payload, Mapping):
        return {}
    try:
        return GenerationStrategyConfigUpdate.model_validate(payload).model_dump(
            mode="json"
        )
    except ValidationError:
        return dict(payload)


def _normalize_knowledge_config_payload(
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    from pydantic import ValidationError

    from backend.api.modules.project_configuration.public import (
        ProjectKnowledgeConfigUpdate,
    )

    if not isinstance(payload, Mapping):
        return {}
    try:
        return ProjectKnowledgeConfigUpdate.model_validate(payload).model_dump(
            mode="json"
        )
    except ValidationError:
        return dict(payload)


def _normalize_merge_policy_payload(
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    from pydantic import ValidationError

    from backend.api.modules.version_control.public import (
        MergePolicyUpdateRequest,
    )

    if not isinstance(payload, Mapping):
        return {}
    try:
        return MergePolicyUpdateRequest.model_validate(payload).model_dump(
            mode="json"
        )
    except ValidationError:
        return dict(payload)


def _normalize_stage_transition_payload(
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    from pydantic import ValidationError

    from backend.api.modules.project_lifecycle.public import (
        StageTransitionRequest,
    )

    if not isinstance(payload, Mapping):
        return {}
    try:
        return StageTransitionRequest.model_validate(payload).model_dump(
            mode="json"
        )
    except ValidationError:
        return dict(payload)


def _normalize_branch_create_payload(
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    from pydantic import ValidationError

    from backend.api.modules.version_control.public import BranchCreateRequest

    if not isinstance(payload, Mapping):
        return {}
    try:
        return BranchCreateRequest.model_validate(payload).model_dump(mode="json")
    except ValidationError:
        return dict(payload)


def _normalize_branch_update_payload(
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    from pydantic import ValidationError

    from backend.api.modules.version_control.public import BranchUpdateRequest

    if not isinstance(payload, Mapping):
        return {}
    try:
        return BranchUpdateRequest.model_validate(payload).model_dump(mode="json")
    except ValidationError:
        return dict(payload)


def _normalize_commit_create_payload(
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        return {}
    return {
        "message": payload.get("message"),
        "expected_head_commit_id": payload.get("expected_head_commit_id"),
        "expected_head_commit_public_id": payload.get(
            "expected_head_commit_public_id"
        ),
    }


def _normalize_commit_revert_payload(
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        return {}
    return {"message": payload.get("message")}


def _field_alias(payload: Mapping[str, Any], snake: str, camel: str) -> Any:
    if not isinstance(payload, Mapping):
        return None
    if snake in payload:
        return payload[snake]
    return payload.get(camel)


def _normalize_choice_group_generate_payload(
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "generation_type": _field_alias(payload, "generation_type", "generationType"),
        "target": _field_alias(payload, "target", "target"),
        "candidate_count": _field_alias(payload, "candidate_count", "candidateCount"),
        "user_feedback": _field_alias(payload, "user_feedback", "userFeedback"),
    }


def _normalize_choice_accept_payload(
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "force": bool(_field_alias(payload, "force", "force") or False),
    }


def _normalize_choice_operations_submit_payload(
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    from pydantic import ValidationError

    from backend.api.modules.decision_workflow.public import (
        OperationsChoiceSubmitRequest,
    )

    if not isinstance(payload, Mapping):
        return {}
    try:
        return OperationsChoiceSubmitRequest.model_validate(payload).model_dump(
            mode="json"
        )
    except ValidationError:
        return dict(payload)


def _normalize_requirement_document_payload(
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "user_requirements": _field_alias(
            payload, "user_requirements", "userRequirements"
        ),
        "user_feedback": _field_alias(payload, "user_feedback", "userFeedback"),
    }


def _normalize_finding_status_payload(
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "finding_id": _field_alias(payload, "finding_id", "findingId"),
        "status": _field_alias(payload, "status", "status"),
    }


def _normalize_merge_request_create_payload(
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    from pydantic import ValidationError

    from backend.api.modules.version_control.public import (
        MergeRequestCreateRequest,
    )

    if not isinstance(payload, Mapping):
        return {}
    try:
        return MergeRequestCreateRequest.model_validate(payload).model_dump(
            mode="json"
        )
    except ValidationError:
        return dict(payload)


def _normalize_merge_request_merge_payload(
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    from pydantic import ValidationError

    from backend.api.modules.version_control.public import MergeRequestPayload

    if not isinstance(payload, Mapping):
        return {}
    try:
        return MergeRequestPayload.model_validate(payload).model_dump(mode="json")
    except ValidationError:
        return dict(payload)


def _normalize_apply_and_commit_payload(
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        return {}
    return {
        "operations": payload.get("operations", []),
        "message": payload.get("message", ""),
        "expected_head_commit_id": payload.get("expected_head_commit_id"),
        "expected_head_commit_public_id": payload.get(
            "expected_head_commit_public_id"
        ),
        "expected_model_revision": payload.get("expected_model_revision"),
    }


def _apply_and_commit_resolver() -> Resolver:
    async def resolve(session, actor_user_id, inputs) -> ActionTarget:
        from backend.api.modules.version_control.public import resolve_branch_context
        from backend.application.access import require_project_member

        project_public_id = _project_ref(inputs)
        access = await require_project_member(session, project_public_id, actor_user_id)
        branch_ref = (inputs.get("query") or {}).get("branch")
        if not branch_ref:
            raise ApplicationError("branch_required", 400)
        branch, workspace, permissions = await session.run_sync(
            lambda sync: resolve_branch_context(
                sync, access.project.id, str(branch_ref), actor_user_id
            )
        )
        if branch is None or workspace is None:
            raise ApplicationError("branch_not_found", 404)
        if not permissions.get("can_write", False):
            raise ApplicationError(
                "branch_action_forbidden",
                403,
                detail="branch_write_forbidden",
            )
        return ActionTarget(
            project_public_id=project_public_id,
            project_db_id=access.project.id,
            branch_public_id=branch.public_id,
            branch_ref=branch.public_id,
            workspace_id=workspace.id,
            identity_alias=branch.public_id,
            branch_exists=True,
            owner_user_id=access.project.owner_user_id,
            actor_role=access.member_role,
        )

    return resolve


def _task_model_write_resolver(operation_id: str) -> Resolver:
    """任务创建与决策的共同授权入口：先按当前角色核验，再定幂等作用域与修订目标。

    - 确认任务创建要求 owner/admin/editor（与任务命令一致）；
    - 决策要求受派人或 owner/admin；任务状态留给新命令判定，回放只看当前权限；
    - 单条/批量各自按命令合同取目标，作用域与修订目标都取自任务解析出的真实工作区，
      同一目标键跨分支互不覆盖。
    """

    async def resolve(session, actor_user_id, inputs) -> ActionTarget:
        from backend.api.modules.collaboration.public import (
            confirm_task_targets,
            resolve_node_workspace,
            resolve_task_workspace,
        )
        from backend.application.access import (
            ensure_project_role,
            require_project_member,
        )
        from backend.database.model import CollaborationTaskModel

        project_public_id = _project_ref(inputs)
        await load_principal(session, actor_user_id)
        access = await require_project_member(session, project_public_id, actor_user_id)

        resources: dict[str, Any] | None = None
        if operation_id in {TASK_DECIDE, TASK_CANCEL}:
            task_ref = str(_resource(inputs, "task_id")["task_id"])
            task = (
                await session.get(CollaborationTaskModel, int(task_ref))
                if task_ref.isdigit()
                else await session.scalar(
                    sa.select(CollaborationTaskModel).where(
                        CollaborationTaskModel.project_id
                        == access.project.id,
                        CollaborationTaskModel.public_ref == task_ref,
                    )
                )
            )
            if task is None or task.project_id != access.project.id:
                raise ApplicationError("task_not_found", 404)
            if operation_id == TASK_CANCEL:
                if (
                    task.created_by_user_id != actor_user_id
                    and access.member_role not in {"owner", "admin"}
                ):
                    raise ApplicationError(
                        "task_permission_denied",
                        403,
                        detail=(
                            "Only the creator or a project admin/owner can "
                            "cancel this task."
                        ),
                    )
                resources = {"task_id": str(task.id)}
                workspace_id = task.workspace_id
                branch_public_id = task.branch_public_id
            else:
                if task.assigned_to_user_id == actor_user_id:
                    # 当前角色必须在回执回放前生效；降为 viewer 后旧键不能绕过。
                    if access.member_role not in {
                        "owner",
                        "admin",
                        "editor",
                        "reviewer",
                    }:
                        raise ApplicationError(
                            "insufficient_project_role", 403
                        )
                else:
                    ensure_project_role(access, ["admin"])
                resources = {"task_id": str(task.id)}
                workspace_id, branch_public_id = await resolve_task_workspace(
                    session, task
                )
        else:
            ensure_project_role(access, ["editor"])
            workspace_id, branch_public_id = await resolve_node_workspace(
                session,
                confirm_task_targets(
                    inputs.get("body"),
                    batch=operation_id == TASK_CONFIRM_NODES,
                ),
            )
        return ActionTarget(
            project_public_id=access.project.public_id,
            project_db_id=access.project.id,
            payload=_payload(inputs),
            branch_public_id=branch_public_id,
            branch_exists=branch_public_id is not None,
            workspace_id=workspace_id,
            resources=tuple(
                sorted((key, _normalize(value)) for key, value in (resources or {}).items())
            ),
        )

    return resolve


async def _resolve_project_creation_confirm(session, actor_user_id, inputs) -> ActionTarget:
    """建项草稿确认：账号级初始化写入，成功后会删除草稿。"""
    from sqlalchemy import select

    from backend.database.model import GenerativeDraftModel

    draft_id = str(_resource(inputs, "draft_id")["draft_id"])
    await load_principal(session, actor_user_id)
    draft = await session.scalar(
        select(GenerativeDraftModel).where(
            GenerativeDraftModel.draft_id == draft_id,
            GenerativeDraftModel.owner_user_id == actor_user_id,
        )
    )
    if draft is None:
        return await _recover_account_target(
            session,
            inputs,
            operation_id=PROJECT_CREATION_CONFIRM,
            alias=draft_id,
            missing_code="draft_not_found",
        )
    return ActionTarget(
        account_scope=True,
        payload=_payload(inputs),
        resources=(("draft_id", draft_id),),
        identity_alias=draft_id,
    )


async def _resolve_project_creation_choice_accept(
    session, actor_user_id, inputs
) -> ActionTarget:
    """建项阶段选择采纳：账号级初始化写入，选择记录本身保留。"""
    from sqlalchemy import select

    from backend.database.model import GenerativeDraftModel

    group_id = str(_resource(inputs, "group_id")["group_id"])
    choice_id = str(_resource(inputs, "choice_id")["choice_id"])
    await load_principal(session, actor_user_id)
    draft = await session.scalar(
        select(GenerativeDraftModel).where(
            GenerativeDraftModel.draft_id == group_id,
            GenerativeDraftModel.owner_user_id == actor_user_id,
        )
    )
    if draft is None:
        return await _recover_account_target(
            session,
            inputs,
            operation_id=PROJECT_CREATION_CHOICE_ACCEPT,
            alias=group_id,
            missing_code="choice_group_not_found",
        )
    return ActionTarget(
        account_scope=True,
        payload=_payload(inputs),
        resources=(("choice_id", choice_id), ("group_id", group_id)),
        identity_alias=group_id,
    )


async def _resolve_project_creation_choice_defer(
    session, actor_user_id, inputs
) -> ActionTarget:
    """建项候选暂缓：账号级初始化写入，候选组迁移进新项目的编辑分支。"""
    from sqlalchemy import select

    from backend.database.model import GenerativeDraftModel

    group_id = str(_resource(inputs, "group_id")["group_id"])
    await load_principal(session, actor_user_id)
    draft = await session.scalar(
        select(GenerativeDraftModel).where(
            GenerativeDraftModel.draft_id == group_id,
            GenerativeDraftModel.owner_user_id == actor_user_id,
        )
    )
    if draft is None:
        return await _recover_account_target(
            session,
            inputs,
            operation_id=PROJECT_CREATION_CHOICE_DEFER,
            alias=group_id,
            missing_code="choice_group_not_found",
        )
    return ActionTarget(
        account_scope=True,
        payload=_payload(inputs),
        resources=(("group_id", group_id),),
        identity_alias=group_id,
    )


# (路由名, 动作码, 路径资源键)
_REQUIREMENT_CRUD_ACTIONS: tuple[tuple[str, str, str | None], ...] = (
    ("create_actor", "requirement.actor.create", None),
    ("update_actor", "requirement.actor.update", "actor_id"),
    ("delete_actor", "requirement.actor.delete", "actor_id"),
    ("create_feature", "requirement.feature.create", None),
    ("update_feature", "requirement.feature.update", "feature_id"),
    ("delete_feature", "requirement.feature.delete", "feature_id"),
    ("update_feature_scope", "requirement.feature.scope.update", "feature_id"),
    ("create_scenario", "requirement.scenario.create", None),
    ("update_scenario", "requirement.scenario.update", "scenario_id"),
    ("delete_scenario", "requirement.scenario.delete", "scenario_id"),
    (
        "create_acceptance_criterion",
        "requirement.acceptance_criterion.create",
        "scenario_id",
    ),
    (
        "update_acceptance_criterion",
        "requirement.acceptance_criterion.update",
        "ac_id",
    ),
    (
        "delete_acceptance_criterion",
        "requirement.acceptance_criterion.delete",
        "ac_id",
    ),
    ("create_domain_rule", "requirement.rule.create", None),
    ("update_domain_rule", "requirement.rule.update", "rule_id"),
    ("delete_domain_rule", "requirement.rule.delete", "rule_id"),
    ("create_rule_link", "requirement.rule_link.create", "rule_id"),
    ("update_rule_link", "requirement.rule_link.update", "link_id"),
    ("delete_rule_link", "requirement.rule_link.delete", "link_id"),
    ("replace_target_rule_links", "requirement.rule_link.replace", None),
    ("create_business_object", "requirement.business_object.create", None),
    ("update_business_object", "requirement.business_object.update", "bo_id"),
    ("delete_business_object", "requirement.business_object.delete", "bo_id"),
    (
        "create_business_object_attribute",
        "requirement.business_object_attribute.create",
        "bo_id",
    ),
    (
        "update_business_object_attribute",
        "requirement.business_object_attribute.update",
        "attr_id",
    ),
    (
        "delete_business_object_attribute",
        "requirement.business_object_attribute.delete",
        "attr_id",
    ),
    ("create_flow", "requirement.flow.create", None),
    ("update_flow", "requirement.flow.update", "flow_id"),
    ("delete_flow", "requirement.flow.delete", "flow_id"),
    ("create_flow_step", "requirement.flow_step.create", "flow_id"),
    ("update_flow_step", "requirement.flow_step.update", "step_id"),
    ("delete_flow_step", "requirement.flow_step.delete", "step_id"),
    ("reorder_flow_steps", "requirement.flow_step.reorder", "flow_id"),
    ("create_flow_transition", "requirement.flow_transition.create", "flow_id"),
    ("update_flow_transition", "requirement.flow_transition.update", "transition_id"),
    ("delete_flow_transition", "requirement.flow_transition.delete", "transition_id"),
    ("update_user_requirements", "requirement.document.update", None),
)


def _build_action_table() -> dict[str, BusinessAction]:
    from backend.api.modules.collaboration.public import (
        TaskResponse,
        normalize_batch_task_create_payload,
        normalize_task_create_payload,
        normalize_task_decision_payload,
    )
    from backend.api.modules.ai_interaction.public import (
        AIAddConfirmDraftResponse,
    )
    from backend.api.modules.diagnosis_quality.public import (
        FindingStatusUpdateResponse,
        IssueRepairDraftActionResponse,
        PerceptionSlotFillingConfirmResponse,
    )
    from backend.api.modules.project_configuration.public import (
        GenerationStrategyConfigResponse,
        ProjectConfigurationResponse,
        ProjectKnowledgeSummary,
    )
    from backend.api.modules.project_lifecycle.public import (
        PerceptionSlotDeleteResponse,
        ProjectDeleteResponse,
        ProjectUpdateResponse,
        StageTransitionResponse,
        UserRequirementsResponse,
    )
    from backend.api.modules.requirements_core.public import (
        AcceptanceCriteriaGenerationConfirmResponse,
        ActorGenerationConfirmResponse,
        DomainRuleResponse,
        FeatureGenerationConfirmResponse,
        FlowGenerationConfirmResponse,
        RuleLinkResponse,
        ScenarioGenerationConfirmResponse,
        ScopeGenerationConfirmResponse,
        TYPED_SINGLE_ACTIONS,
        typed_single_contract,
    )
    from backend.api.modules.version_control.public import (
        BranchDetailResponse,
        CommitDetailResponse,
        MergePolicyResponse,
        MergeRequestDetailResponse,
        MergeResponse,
    )

    actions: dict[str, BusinessAction] = {}
    requirement_contracts = {
        "requirement.document.update": (UserRequirementsResponse, 200),
        "requirement.rule.create": (DomainRuleResponse, 201),
        "requirement.rule.update": (DomainRuleResponse, 200),
        "requirement.rule_link.create": (RuleLinkResponse, 201),
        "requirement.rule_link.update": (RuleLinkResponse, 200),
        "requirement.rule_link.replace": (None, 204),
    }
    requirement_normalizers = {
        "requirement.document.update": _normalize_requirement_document_payload,
    }
    for _route_name, operation_id, resource_key in _REQUIREMENT_CRUD_ACTIONS:
        if operation_id in TYPED_SINGLE_ACTIONS:
            response_model, success_status = typed_single_contract(operation_id)
            actions[operation_id] = BusinessAction(
                operation_id=operation_id,
                payload_body_keys=("*",),
                payload_query_keys=(),
                resource_keys=(),
                resolve=_typed_single_resolver(operation_id),
                response_model=response_model,
                success_status=success_status,
            )
            continue
        response_model, success_status = requirement_contracts.get(
            operation_id, (None, 200)
        )
        actions[operation_id] = BusinessAction(
            operation_id=operation_id,
            payload_body_keys=("*",),
            payload_query_keys=(),
            resource_keys=(resource_key,) if resource_key else (),
            resolve=_crud_resolver(resource_key),
            normalize_payload=requirement_normalizers.get(operation_id),
            response_model=response_model,
            success_status=success_status,
        )
    actions.update(
        {
            BRANCH_CREATE: BusinessAction(
                operation_id=BRANCH_CREATE,
                payload_body_keys=("*",),
                payload_query_keys=(),
                resource_keys=("branch_name",),
                resolve=_resolve_branch_create,
                write_basis=WRITE_BASIS_INITIALIZATION,
                normalize_payload=_normalize_branch_create_payload,
                response_model=BranchDetailResponse,
                success_status=201,
            ),
            BRANCH_RENAME: BusinessAction(
                operation_id=BRANCH_RENAME,
                payload_body_keys=("*",),
                payload_query_keys=(),
                resource_keys=("branch_ref",),
                resolve=_resolve_named_branch,
                normalize_payload=_normalize_branch_update_payload,
                response_model=BranchDetailResponse,
            ),
            BRANCH_DELETE: BusinessAction(
                operation_id=BRANCH_DELETE,
                payload_body_keys=(),
                payload_query_keys=(),
                resource_keys=("branch_ref",),
                resolve=_resolve_named_branch,
            ),
            # 分支是稳定资源，接收人是本动作的业务输入：同键换接收人是幂等冲突。
            BRANCH_RESPONSIBLE_TRANSFER: BusinessAction(
                operation_id=BRANCH_RESPONSIBLE_TRANSFER,
                payload_body_keys=("*",),
                payload_query_keys=(),
                resource_keys=("branch_ref",),
                resolve=_resolve_branch_responsible,
                normalize_payload=_branch_responsible_payload,
                response_model=BranchDetailResponse,
            ),
            PROJECT_UPDATE: BusinessAction(
                operation_id=PROJECT_UPDATE,
                payload_body_keys=("*",),
                payload_query_keys=(),
                resource_keys=(),
                resolve=_resolve_project_update,
                response_model=ProjectUpdateResponse,
            ),
            PROJECT_DELETE: BusinessAction(
                operation_id=PROJECT_DELETE,
                payload_body_keys=(),
                payload_query_keys=(),
                resource_keys=(),
                resolve=_resolve_project_delete,
                response_model=ProjectDeleteResponse,
            ),
            COMMIT_CREATE: BusinessAction(
                operation_id=COMMIT_CREATE,
                payload_body_keys=("*",),
                payload_query_keys=(),
                resource_keys=(),
                resolve=_resolve_version_write,
                normalize_payload=_normalize_commit_create_payload,
                response_model=CommitDetailResponse,
                success_status=201,
                expected_revision_from_body=True,
            ),
            COMMIT_REVERT: BusinessAction(
                operation_id=COMMIT_REVERT,
                payload_body_keys=("*",),
                payload_query_keys=(),
                resource_keys=("commit_ref",),
                resolve=_resolve_commit_revert,
                normalize_payload=_normalize_commit_revert_payload,
                response_model=CommitDetailResponse,
                success_status=201,
            ),
            MERGE_REQUEST_CREATE: BusinessAction(
                operation_id=MERGE_REQUEST_CREATE,
                payload_body_keys=("*",),
                payload_query_keys=(),
                resource_keys=(),
                resolve=_resolve_version_write,
                normalize_payload=_normalize_merge_request_create_payload,
                response_model=MergeRequestDetailResponse,
                success_status=201,
            ),
            MERGE_REQUEST_MERGE: BusinessAction(
                operation_id=MERGE_REQUEST_MERGE,
                payload_body_keys=("*",),
                payload_query_keys=(),
                resource_keys=("mr_ref",),
                resolve=_resolve_mr_merge,
                normalize_payload=_normalize_merge_request_merge_payload,
                response_model=MergeResponse,
            ),
            SHADOW_DRAFT_COMMIT: BusinessAction(
                operation_id=SHADOW_DRAFT_COMMIT,
                payload_body_keys=(),
                payload_query_keys=(),
                resource_keys=("draft_id",),
                resolve=_resolve_shadow_draft_commit,
            ),
            PERCEPTION_SLOT_CONFIRM: BusinessAction(
                operation_id=PERCEPTION_SLOT_CONFIRM,
                payload_body_keys=(),
                payload_query_keys=(),
                resource_keys=("draft_id",),
                resolve=_resolve_slot_filling_confirm,
                response_model=PerceptionSlotFillingConfirmResponse,
            ),
            PROJECT_BLANK_CREATE: BusinessAction(
                operation_id=PROJECT_BLANK_CREATE,
                payload_body_keys=("*",),
                payload_query_keys=(),
                resource_keys=(),
                resolve=_resolve_blank_project_create,
                write_basis=WRITE_BASIS_INITIALIZATION,
                normalize_payload=_provision_payload,
                response_model=ProjectProvisionResponse,
            ),
            AI_ADD_CONFIRM: BusinessAction(
                operation_id=AI_ADD_CONFIRM,
                payload_body_keys=(),
                payload_query_keys=(),
                resource_keys=("draft_id",),
                resolve=_generation_draft_confirm_resolver(AI_ADD_CONFIRM),
                response_model=AIAddConfirmDraftResponse,
            ),
            ACTOR_GENERATION_CONFIRM: BusinessAction(
                operation_id=ACTOR_GENERATION_CONFIRM,
                payload_body_keys=(),
                payload_query_keys=(),
                resource_keys=("draft_id",),
                resolve=_generation_draft_confirm_resolver(ACTOR_GENERATION_CONFIRM),
                response_model=ActorGenerationConfirmResponse,
            ),
            FEATURE_GENERATION_CONFIRM: BusinessAction(
                operation_id=FEATURE_GENERATION_CONFIRM,
                payload_body_keys=(),
                payload_query_keys=(),
                resource_keys=("draft_id",),
                resolve=_generation_draft_confirm_resolver(FEATURE_GENERATION_CONFIRM),
                response_model=FeatureGenerationConfirmResponse,
            ),
            FLOW_GENERATION_CONFIRM: BusinessAction(
                operation_id=FLOW_GENERATION_CONFIRM,
                payload_body_keys=(),
                payload_query_keys=(),
                resource_keys=("draft_id",),
                resolve=_generation_draft_confirm_resolver(FLOW_GENERATION_CONFIRM),
                response_model=FlowGenerationConfirmResponse,
            ),
            SCENARIO_GENERATION_CONFIRM: BusinessAction(
                operation_id=SCENARIO_GENERATION_CONFIRM,
                payload_body_keys=("*",),
                payload_query_keys=(),
                resource_keys=("draft_id",),
                resolve=_generation_draft_confirm_resolver(SCENARIO_GENERATION_CONFIRM),
                response_model=ScenarioGenerationConfirmResponse,
            ),
            AC_GENERATION_CONFIRM: BusinessAction(
                operation_id=AC_GENERATION_CONFIRM,
                payload_body_keys=(),
                payload_query_keys=(),
                resource_keys=("draft_id",),
                resolve=_generation_draft_confirm_resolver(
                    AC_GENERATION_CONFIRM,
                    branch_source="draft_workspace",
                ),
                response_model=AcceptanceCriteriaGenerationConfirmResponse,
            ),
            SCOPE_GENERATION_CONFIRM: BusinessAction(
                operation_id=SCOPE_GENERATION_CONFIRM,
                payload_body_keys=(),
                payload_query_keys=(),
                resource_keys=("draft_id",),
                resolve=_generation_draft_confirm_resolver(
                    SCOPE_GENERATION_CONFIRM,
                    branch_source="draft_workspace",
                    read_only_detail="branch_read_only",
                ),
                response_model=ScopeGenerationConfirmResponse,
            ),
            ISSUE_REPAIR_CONFIRM: BusinessAction(
                operation_id=ISSUE_REPAIR_CONFIRM,
                payload_body_keys=(),
                payload_query_keys=(),
                resource_keys=("draft_id",),
                resolve=_resolve_issue_repair_confirm,
                response_model=IssueRepairDraftActionResponse,
            ),
            KANO_SKIP: BusinessAction(
                operation_id=KANO_SKIP,
                payload_body_keys=(),
                payload_query_keys=(),
                resource_keys=(),
                resolve=_resolve_kano_write,
            ),
            KANO_RESET: BusinessAction(
                operation_id=KANO_RESET,
                payload_body_keys=(),
                payload_query_keys=(),
                resource_keys=(),
                resolve=_resolve_kano_write,
            ),
            TASK_CONFIRM_NODE: BusinessAction(
                operation_id=TASK_CONFIRM_NODE,
                payload_body_keys=("*",),
                payload_query_keys=(),
                resource_keys=(),
                resolve=_task_model_write_resolver(TASK_CONFIRM_NODE),
                normalize_payload=normalize_task_create_payload,
                response_model=TaskResponse,
            ),
            TASK_CONFIRM_NODES: BusinessAction(
                operation_id=TASK_CONFIRM_NODES,
                payload_body_keys=("*",),
                payload_query_keys=(),
                resource_keys=(),
                resolve=_task_model_write_resolver(TASK_CONFIRM_NODES),
                normalize_payload=normalize_batch_task_create_payload,
                response_model=TaskResponse,
            ),
            APPLY_AND_COMMIT: BusinessAction(
                operation_id=APPLY_AND_COMMIT,
                payload_body_keys=("*",),
                payload_query_keys=("branch",),
                resource_keys=(),
                resolve=_apply_and_commit_resolver(),
                response_model=ApplyAndCommitResponse,
                success_status=201,
                normalize_payload=_normalize_apply_and_commit_payload,
            ),
            TASK_DECIDE: BusinessAction(
                operation_id=TASK_DECIDE,
                payload_body_keys=("*",),
                payload_query_keys=(),
                resource_keys=("task_id",),
                resolve=_task_model_write_resolver(TASK_DECIDE),
                normalize_payload=normalize_task_decision_payload,
                response_model=TaskResponse,
            ),
            TASK_CANCEL: BusinessAction(
                operation_id=TASK_CANCEL,
                payload_body_keys=(),
                payload_query_keys=(),
                resource_keys=("task_id",),
                resolve=_task_model_write_resolver(TASK_CANCEL),
                response_model=TaskResponse,
            ),
            PROJECT_CONFIGURATION_UPDATE: BusinessAction(
                operation_id=PROJECT_CONFIGURATION_UPDATE,
                payload_body_keys=("content_locale",),
                payload_query_keys=(),
                resource_keys=(),
                resolve=_resolve_admin_project_write,
                normalize_payload=_normalize_configuration_payload,
                response_model=ProjectConfigurationResponse,
            ),
            GENERATION_STRATEGIES_UPDATE: BusinessAction(
                operation_id=GENERATION_STRATEGIES_UPDATE,
                payload_body_keys=("*",),
                payload_query_keys=(),
                resource_keys=(),
                resolve=_resolve_admin_project_write,
                normalize_payload=_normalize_generation_strategy_payload,
                response_model=GenerationStrategyConfigResponse,
            ),
            GENERATION_STRATEGIES_DELETE: BusinessAction(
                operation_id=GENERATION_STRATEGIES_DELETE,
                payload_body_keys=(),
                payload_query_keys=(),
                resource_keys=(),
                resolve=_resolve_admin_project_write,
            ),
            PROJECT_KNOWLEDGE_CONFIG_UPDATE: BusinessAction(
                operation_id=PROJECT_KNOWLEDGE_CONFIG_UPDATE,
                payload_body_keys=("enabled",),
                payload_query_keys=(),
                resource_keys=(),
                resolve=_resolve_admin_project_write,
                normalize_payload=_normalize_knowledge_config_payload,
                response_model=ProjectKnowledgeSummary,
            ),
            PROJECT_MERGE_POLICY_UPDATE: BusinessAction(
                operation_id=PROJECT_MERGE_POLICY_UPDATE,
                payload_body_keys=("policy", "expected_policy_revision"),
                payload_query_keys=(),
                resource_keys=(),
                resolve=_resolve_admin_project_write,
                normalize_payload=_normalize_merge_policy_payload,
                response_model=MergePolicyResponse,
            ),
            PROJECT_STAGE_TRANSITION: BusinessAction(
                operation_id=PROJECT_STAGE_TRANSITION,
                payload_body_keys=("action", "force"),
                payload_query_keys=("branch",),
                resource_keys=(),
                resolve=_resolve_editor_branch_write,
                normalize_payload=_normalize_stage_transition_payload,
                response_model=StageTransitionResponse,
            ),
            PERCEPTION_SLOT_DELETE: BusinessAction(
                operation_id=PERCEPTION_SLOT_DELETE,
                payload_body_keys=(),
                payload_query_keys=("branch",),
                resource_keys=(),
                resolve=_resolve_editor_branch_write,
                response_model=PerceptionSlotDeleteResponse,
            ),
            FINDING_STATUS_UPDATE: BusinessAction(
                operation_id=FINDING_STATUS_UPDATE,
                payload_body_keys=("*",),
                payload_query_keys=("branch",),
                resource_keys=(),
                resolve=_resolve_editor_branch_write,
                normalize_payload=_normalize_finding_status_payload,
                response_model=FindingStatusUpdateResponse,
            ),
            PROJECT_CREATION_CONFIRM: BusinessAction(
                operation_id=PROJECT_CREATION_CONFIRM,
                payload_body_keys=(),
                payload_query_keys=(),
                resource_keys=("draft_id",),
                resolve=_resolve_project_creation_confirm,
                write_basis=WRITE_BASIS_INITIALIZATION,
                response_model=ProjectProvisionResponse,
            ),
            PROJECT_CREATION_CHOICE_ACCEPT: BusinessAction(
                operation_id=PROJECT_CREATION_CHOICE_ACCEPT,
                payload_body_keys=(),
                payload_query_keys=(),
                resource_keys=("group_id", "choice_id"),
                resolve=_resolve_project_creation_choice_accept,
                write_basis=WRITE_BASIS_INITIALIZATION,
                response_model=ProjectProvisionResponse,
            ),
            PROJECT_CREATION_CHOICE_DEFER: BusinessAction(
                operation_id=PROJECT_CREATION_CHOICE_DEFER,
                payload_body_keys=(),
                payload_query_keys=(),
                resource_keys=("group_id",),
                resolve=_resolve_project_creation_choice_defer,
                write_basis=WRITE_BASIS_INITIALIZATION,
                response_model=ProjectProvisionResponse,
            ),
        }
    )
    return actions


ACTIONS: dict[str, BusinessAction] = {
    NODE_STATUS_UPDATE: BusinessAction(
        operation_id=NODE_STATUS_UPDATE,
        payload_body_keys=("node_kind", "node_id", "confirmation_status"),
        payload_query_keys=(),
        resource_keys=(),
        resolve=_resolve_node_status,
    ),
    NODE_STATUS_BATCH_UPDATE: BusinessAction(
        operation_id=NODE_STATUS_BATCH_UPDATE,
        payload_body_keys=("nodes", "confirmation_status"),
        payload_query_keys=(),
        resource_keys=(),
        resolve=_resolve_node_status_batch,
    ),
    PROJECT_MEMBER_ADD: BusinessAction(
        operation_id=PROJECT_MEMBER_ADD,
        payload_body_keys=("email", "role"),
        payload_query_keys=(),
        resource_keys=(),
        resolve=_resolve_member_add,
        response_model=ProjectMemberResponse,
    ),
    PROJECT_MEMBER_UPDATE: BusinessAction(
        operation_id=PROJECT_MEMBER_UPDATE,
        payload_body_keys=("role", "status"),
        payload_query_keys=(),
        resource_keys=("member_id",),
        resolve=_resolve_member_update,
        response_model=ProjectMemberResponse,
    ),
    PROJECT_MEMBER_REMOVE: BusinessAction(
        operation_id=PROJECT_MEMBER_REMOVE,
        payload_body_keys=(),
        payload_query_keys=(),
        resource_keys=("member_id",),
        resolve=_resolve_member_remove,
    ),
    CHOICE_ACCEPT: BusinessAction(
        operation_id=CHOICE_ACCEPT,
        payload_body_keys=("*",),
        payload_query_keys=(),
        resource_keys=("choice_id",),
        resolve=_resolve_choice_accept,
        normalize_payload=_normalize_choice_accept_payload,
        # 回执按对外响应模型序列化：非 HTTP 入口首次采纳后，HTTP 同键重放得到同一份公开正文。
        response_model=ChoiceActionResponse,
    ),
    CHOICE_REJECT: BusinessAction(
        operation_id=CHOICE_REJECT,
        payload_body_keys=(),
        payload_query_keys=(),
        resource_keys=("choice_id",),
        resolve=_resolve_choice_reject,
        response_model=ChoiceActionResponse,
    ),
    CHOICE_DISCARD: BusinessAction(
        operation_id=CHOICE_DISCARD,
        payload_body_keys=(),
        payload_query_keys=(),
        resource_keys=("group_id",),
        resolve=_resolve_choice_discard,
        response_model=ChoiceGroupResponse,
    ),
    CHOICE_GROUP_GENERATE: BusinessAction(
        operation_id=CHOICE_GROUP_GENERATE,
        payload_body_keys=("*",),
        payload_query_keys=(),
        resource_keys=(),
        resolve=_resolve_choice_group_generate,
        normalize_payload=_normalize_choice_group_generate_payload,
        response_model=ChoiceGroupResponse,
    ),
    CHOICE_OPERATIONS_SUBMIT: BusinessAction(
        operation_id=CHOICE_OPERATIONS_SUBMIT,
        payload_body_keys=("*",),
        payload_query_keys=(),
        resource_keys=(),
        resolve=_resolve_choice_group_generate,
        normalize_payload=_normalize_choice_operations_submit_payload,
        response_model=ChoiceGroupResponse,
    ),
    REQUIREMENT_OPERATIONS_APPLY: BusinessAction(
        operation_id=REQUIREMENT_OPERATIONS_APPLY,
        payload_body_keys=("operations", "confirmation_status"),
        payload_query_keys=(),
        resource_keys=(),
        resolve=_crud_resolver(None),
    ),
}
ACTIONS.update(_build_action_table())

ROUTE_ACTIONS: dict[str, BusinessAction] = {
    "update_node_status": ACTIONS[NODE_STATUS_UPDATE],
    "batch_update_node_status": ACTIONS[NODE_STATUS_BATCH_UPDATE],
    "add_member": ACTIONS[PROJECT_MEMBER_ADD],
    "update_member": ACTIONS[PROJECT_MEMBER_UPDATE],
    "remove_member": ACTIONS[PROJECT_MEMBER_REMOVE],
    "accept_choice": ACTIONS[CHOICE_ACCEPT],
    "reject_choice": ACTIONS[CHOICE_REJECT],
    "discard_choice_group": ACTIONS[CHOICE_DISCARD],
    "create_generation_choice_group": ACTIONS[CHOICE_GROUP_GENERATE],
    "submit_operations_choice_group": ACTIONS[CHOICE_OPERATIONS_SUBMIT],
}
ROUTE_ACTIONS.update(
    {
        route_name: ACTIONS[operation_id]
        for route_name, operation_id, _resource_key in _REQUIREMENT_CRUD_ACTIONS
    }
)
ROUTE_ACTIONS.update(
    {
        "create_branch": ACTIONS[BRANCH_CREATE],
        "rename_branch": ACTIONS[BRANCH_RENAME],
        "delete_branch": ACTIONS[BRANCH_DELETE],
        "transfer_branch_responsibility": ACTIONS[BRANCH_RESPONSIBLE_TRANSFER],
        "update_project": ACTIONS[PROJECT_UPDATE],
        "delete_project": ACTIONS[PROJECT_DELETE],
        "create_commit": ACTIONS[COMMIT_CREATE],
        "revert_commit": ACTIONS[COMMIT_REVERT],
        "create_merge_request": ACTIONS[MERGE_REQUEST_CREATE],
        "perform_mr_merge": ACTIONS[MERGE_REQUEST_MERGE],
        "commit_shadow_draft": ACTIONS[SHADOW_DRAFT_COMMIT],
        "confirm_slot_filling_draft": ACTIONS[PERCEPTION_SLOT_CONFIRM],
        "create_blank_project": ACTIONS[PROJECT_BLANK_CREATE],
        # 未登记的模型事实写与初始化写入口。
        "confirm_ai_add_draft": ACTIONS[AI_ADD_CONFIRM],
        "confirm_actor_generation_draft": ACTIONS[ACTOR_GENERATION_CONFIRM],
        "confirm_feature_generation_draft": ACTIONS[FEATURE_GENERATION_CONFIRM],
        "confirm_flow_generation_draft": ACTIONS[FLOW_GENERATION_CONFIRM],
        "confirm_scenario_generation_draft": ACTIONS[SCENARIO_GENERATION_CONFIRM],
        "confirm_acceptance_criteria_generation_draft": ACTIONS[
            AC_GENERATION_CONFIRM
        ],
        "confirm_scope_generation_draft": ACTIONS[SCOPE_GENERATION_CONFIRM],
        "confirm_repair_draft": ACTIONS[ISSUE_REPAIR_CONFIRM],
        "skip_kano": ACTIONS[KANO_SKIP],
        "reset_kano": ACTIONS[KANO_RESET],
        "create_confirm_node_task": ACTIONS[TASK_CONFIRM_NODE],
        "create_confirm_nodes_task": ACTIONS[TASK_CONFIRM_NODES],
        "decide_task_endpoint": ACTIONS[TASK_DECIDE],
        "apply_and_commit": ACTIONS[APPLY_AND_COMMIT],
        "confirm_project_creation_draft": ACTIONS[PROJECT_CREATION_CONFIRM],
        "accept_project_creation_choice": ACTIONS[PROJECT_CREATION_CHOICE_ACCEPT],
        "defer_project_creation_choice_group": ACTIONS[PROJECT_CREATION_CHOICE_DEFER],
        "update_project_configuration": ACTIONS[PROJECT_CONFIGURATION_UPDATE],
        "update_generation_strategy_config": ACTIONS[GENERATION_STRATEGIES_UPDATE],
        "delete_generation_strategy_config": ACTIONS[GENERATION_STRATEGIES_DELETE],
        "update_project_knowledge_config": ACTIONS[PROJECT_KNOWLEDGE_CONFIG_UPDATE],
        "update_merge_policy": ACTIONS[PROJECT_MERGE_POLICY_UPDATE],
        "stage_transition": ACTIONS[PROJECT_STAGE_TRANSITION],
        "delete_perception_slot": ACTIONS[PERCEPTION_SLOT_DELETE],
        "update_project_finding_status": ACTIONS[FINDING_STATUS_UPDATE],
        "cancel_task_endpoint": ACTIONS[TASK_CANCEL],
    }
)


def action_for_route(route_name: str | None) -> BusinessAction | None:
    if not route_name:
        return None
    return ROUTE_ACTIONS.get(route_name)


def unsupported_action(operation_id: str) -> ApplicationError:
    return ApplicationError(
        "idempotency_unsupported_action",
        400,
        detail={
            "code": "idempotency_unsupported_action",
            "operation_id": operation_id,
        },
    )
