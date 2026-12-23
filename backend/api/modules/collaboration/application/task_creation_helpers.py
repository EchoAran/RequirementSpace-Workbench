from typing import Any

import sqlalchemy as sa

from backend.application.errors import ApplicationError
from backend.database.model import (
    BusinessObjectModel,
    BranchWorkspaceModel,
    ChoiceModel,
    CollaborationTaskModel,
    ConfirmationStatus,
    FeatureModel,
    FlowModel,
    NotificationModel,
    RequirementBranchModel,
    ScenarioModel,
)


def task_node_refs(task) -> list[tuple[str, int]]:
    """任务实际改写的节点：单任务看 target，批量任务看 targets。"""
    if task.target_type and task.target_id:
        try:
            return [(task.target_type, int(task.target_id))]
        except (TypeError, ValueError):
            return []
    targets = task.targets if isinstance(task.targets, list) else []
    refs: list[tuple[str, int]] = []
    for item in targets:
        if not isinstance(item, dict):
            return []
        kind = item.get("node_kind")
        node_id = item.get("node_id")
        if kind is None or node_id is None:
            return []
        refs.append((str(kind), int(node_id)))
    return refs


def _command_payload(model, payload) -> dict[str, Any]:
    """把请求体转成该命令合同的规范化业务字段（snake_case、丢弃被忽略字段）。"""
    from pydantic import ValidationError

    if not isinstance(payload, dict):
        return {}
    try:
        return model.model_validate(payload).model_dump(mode="json")
    except ValidationError:
        # 不合合同的载荷由命令自身报校验错误；这里不做猜测，保留原始内容。
        return dict(payload)


def normalize_task_create_payload(payload) -> dict[str, Any]:
    from backend.api.modules.collaboration.schemas.tasks import TaskCreateRequest

    return _command_payload(TaskCreateRequest, payload)


def normalize_batch_task_create_payload(payload) -> dict[str, Any]:
    from backend.api.modules.collaboration.schemas.tasks import (
        BatchTaskCreateRequest,
    )

    return _command_payload(BatchTaskCreateRequest, payload)


def normalize_task_decision_payload(payload) -> dict[str, Any]:
    from backend.api.modules.collaboration.schemas.tasks import TaskDecisionRequest

    return _command_payload(TaskDecisionRequest, payload)


def confirm_task_targets(payload, *, batch: bool) -> list[tuple[str, int]]:
    """按各自命令合同取确认任务目标。

    单条命令只认 ``nodeKind/nodeId``，批量命令只认 ``targets``：请求里多带的、被该 DTO
    忽略的字段不得影响执行、修订或回执范围。载荷无法通过该命令合同时返回空，由命令
    自身给出校验错误。
    """
    from pydantic import ValidationError

    from backend.api.modules.collaboration.schemas.tasks import (
        BatchTaskCreateRequest,
        TaskCreateRequest,
    )

    if not isinstance(payload, dict):
        return []
    try:
        if batch:
            request = BatchTaskCreateRequest.model_validate(payload)
            return [(target.node_kind, target.node_id) for target in request.targets]
        request = TaskCreateRequest.model_validate(payload)
        return [(request.node_kind, request.node_id)]
    except ValidationError:
        return []


async def resolve_node_workspace(
    session,
    refs: list[tuple[str, int]],
    *,
    strict: bool = True,
) -> tuple[int | None, str | None]:
    """把节点引用归一为唯一工作区；多工作区按既定合同报歧义，不按路径猜分支。

    返回 ``(workspace_id, branch_public_id)``；任一节点无法解析时返回 ``(None, None)``，
    由调用方决定是否退化为项目范围。``strict=False`` 供只读映射使用：跨工作区任务
    不报错，只返回无法归一。
    """
    from backend.api.modules.optimistic_lock.public import KIND_TO_MODEL

    if not refs:
        return None, None
    workspace_ids: set[int] = set()
    for kind, node_id in refs:
        model_cls = KIND_TO_MODEL.get(kind.lower())
        if model_cls is None:
            return None, None
        node = await session.get(model_cls, node_id)
        workspace_id = getattr(node, "workspace_id", None)
        if workspace_id is None:
            return None, None
        workspace_ids.add(workspace_id)
    if len(workspace_ids) > 1:
        if not strict:
            return None, None
        raise ApplicationError(
            "model_revision_scope_ambiguous",
            409,
            detail={
                "code": "model_revision_scope_ambiguous",
                "workspace_ids": sorted(workspace_ids),
            },
        )
    workspace_id = workspace_ids.pop()
    branch_public_id = await session.scalar(
        sa.select(RequirementBranchModel.public_id)
        .join(
            BranchWorkspaceModel,
            BranchWorkspaceModel.branch_id == RequirementBranchModel.id,
        )
        .where(BranchWorkspaceModel.id == workspace_id)
    )
    return workspace_id, branch_public_id


async def resolve_task_workspace(
    session,
    task,
    *,
    strict: bool = True,
) -> tuple[int | None, str | None]:
    """任务的实际工作区：节点任务看节点，冲突/评审任务看 payload 记录的工作区。

    返回 ``(workspace_id, branch_public_id)``；两处都无法确定时返回 ``(None, None)``，
    调用方不得退化为默认分支。
    """
    workspace_id, branch_public_id = await resolve_node_workspace(
        session,
        task_node_refs(task),
        strict=strict,
    )
    if workspace_id is not None:
        return workspace_id, branch_public_id

    payload = task.payload if isinstance(task.payload, dict) else {}
    recorded = payload.get("workspace_id")
    if recorded is None:
        return None, None
    try:
        workspace_id = int(recorded)
    except (TypeError, ValueError):
        return None, None
    workspace = await session.get(BranchWorkspaceModel, workspace_id)
    if workspace is None:
        return None, None
    branch_public_id = await session.scalar(
        sa.select(RequirementBranchModel.public_id)
        .join(
            BranchWorkspaceModel,
            BranchWorkspaceModel.branch_id == RequirementBranchModel.id,
        )
        .where(BranchWorkspaceModel.id == workspace_id)
    )
    if branch_public_id is None:
        return None, None
    return workspace_id, branch_public_id


def validate_task_creator(member, detail: str) -> None:
    if not member or member.role not in {
        "owner",
        "admin",
        "editor",
    }:
        raise ApplicationError("task_permission_denied", 403, detail=detail)


def validate_task_assignee(member) -> None:
    if not member:
        raise ApplicationError(
            "invalid_task_assignee",
            400,
            detail="Assignee must be an active project member.",
        )
    if member.role == "viewer":
        raise ApplicationError(
            "invalid_task_assignee",
            400,
            detail="Cannot assign tasks to a viewer.",
        )


async def _related_project_id(
    session,
    model,
    related_id: int,
) -> int | None:
    result = await session.execute(
        sa.select(model).where(model.id == related_id)
    )
    related = result.scalar_one_or_none()
    return related.project_id if related else None


async def get_node_project_id(
    session,
    node_kind: str,
    node,
) -> int | None:
    if isinstance(node, ChoiceModel):
        group = node.choice_group
        if group is None or group.generation_type != "flow_refinement":
            return None
        return group.project_id
    if hasattr(node, "project_id"):
        return node.project_id
    relation_specs = {
        "scope": (FeatureModel, "feature_id"),
        "acceptance_criterion": (
            ScenarioModel,
            "scenario_id",
        ),
        "business_object_attribute": (
            BusinessObjectModel,
            "business_object_id",
        ),
        "flow_step": (FlowModel, "flow_id"),
    }
    spec = relation_specs.get(node_kind)
    if spec is None:
        return None
    model, id_attribute = spec
    return await _related_project_id(
        session,
        model,
        getattr(node, id_attribute),
    )


async def load_validated_target(
    session,
    snapshot_service,
    project_id: int,
    node_kind: str,
    node_id: int,
):
    snapshot_result = await snapshot_service.get_snapshot_and_hash(
        session,
        node_kind,
        node_id,
    )
    node = snapshot_result["node"]
    node_project_id = await get_node_project_id(
        session,
        node_kind,
        node,
    )
    if node_project_id != project_id:
        raise ApplicationError(
            "task_target_not_found",
            404,
            detail=(
                f"Target node {node_kind}:{node_id} "
                "not found in this project."
            ),
        )
    return snapshot_result, node


def mark_needs_confirmation(node) -> str:
    if isinstance(node, ChoiceModel):
        return node.status
    old_status = node.confirmation_status
    if old_status != ConfirmationStatus.NEEDS_CONFIRMATION.value:
        node.confirmation_status = (
            ConfirmationStatus.NEEDS_CONFIRMATION.value
        )
    return old_status


async def confirmation_identity(session, node) -> dict:
    """任务/绑定使用的稳定身份：工作区、逻辑 UUID、内容指纹及基础修订。"""
    from .confirmation_fingerprint import (
        build_fingerprint,
        ensure_node_workspace,
    )

    kind = _confirmation_kind(node)
    workspace_id = await ensure_node_workspace(session, kind, node)
    workspace = (
        await session.get(BranchWorkspaceModel, workspace_id)
        if workspace_id is not None
        else None
    )
    branch = (
        await session.get(RequirementBranchModel, workspace.branch_id)
        if workspace is not None
        else None
    )
    if workspace_id is not None and (workspace is None or branch is None):
        raise ApplicationError(
            "confirmation_target_without_workspace",
            409,
            detail="Target workspace/branch no longer exists.",
        )
    if branch is not None and (branch.name == "main" or branch.is_protected):
        raise ApplicationError(
            "confirmation_requires_working_branch",
            409,
            detail={
                "code": "confirmation_requires_working_branch",
                "branch": branch.public_id,
                "branch_name": branch.name,
                "message": "Create or select a working branch before confirming.",
            },
        )
    projection, content_hash = await build_fingerprint(session, kind, node)
    return {
        "workspace_id": workspace_id,
        "branch_public_id": branch.public_id if branch else None,
        "target_logical_uuid": node.logical_uuid,
        "model_revision": workspace.model_revision if workspace else None,
        "content_snapshot": projection,
        "content_hash": content_hash,
    }


def _confirmation_kind(node) -> str:
    mapping = {
        "ActorModel": "actor",
        "FeatureModel": "feature",
        "ScopeModel": "scope",
        "ScenarioModel": "scenario",
        "ScenarioAcceptanceCriterionModel": "acceptance_criterion",
        "BusinessObjectModel": "business_object",
        "BusinessObjectAttributeModel": "business_object_attribute",
        "FlowModel": "flow",
        "FlowStepModel": "flow_step",
    }
    kind = mapping.get(type(node).__name__)
    if kind is None:
        raise ApplicationError(
            "confirmation_target_unsupported",
            400,
            detail=f"Unsupported confirmation target: {type(node).__name__}",
        )
    return kind



def add_assignment_notification(
    session,
    *,
    assigned_to_user_id: int,
    project_id: int,
    task_id: int,
    is_batch: bool,
) -> None:
    task_kind = "batch" if is_batch else "single"
    session.add(
        NotificationModel(
            recipient_user_id=assigned_to_user_id,
            project_id=project_id,
            task_id=task_id,
            event_type="task_assigned",
            title=(
                "collaboration.notifications."
                f"{task_kind}TaskAssigned.title"
            ),
            body=(
                "collaboration.notifications."
                f"{task_kind}TaskAssigned.body"
            ),
        )
    )


async def supersede_open_node_tasks(
    session,
    audit_service,
    *,
    project_id: int,
    node_kind: str,
    node_id: int,
    utc_now,
) -> None:
    result = await session.execute(
        sa.select(CollaborationTaskModel).where(
            sa.and_(
                CollaborationTaskModel.project_id == project_id,
                CollaborationTaskModel.target_type == node_kind,
                CollaborationTaskModel.target_id == str(node_id),
                CollaborationTaskModel.status == "open",
            )
        )
    )
    for old_task in result.scalars().all():
        old_task.status = "superseded"
        old_task.completed_at = utc_now()
        await audit_service.record(
            session=session,
            project_id=project_id,
            action_type="task_superseded",
            summary="task_superseded",
            target_type="task",
            target_id=old_task.id,
            task_id=old_task.id,
            payload={"superseded_by_task_id": "new_task"},
        )


def build_single_confirmation_task(
    *,
    project_id: int,
    creator_id: int,
    assigned_to_user_id: int,
    node_kind: str,
    node_id: int,
    title: str,
    description: str | None,
    priority: str,
    due_at,
    identity: dict,
    public_ref: str,
) -> CollaborationTaskModel:
    return CollaborationTaskModel(
        project_id=project_id,
        task_type="confirm_node",
        public_ref=public_ref,
        workspace_id=identity["workspace_id"],
        branch_public_id=identity["branch_public_id"],
        target_logical_uuid=identity["target_logical_uuid"],
        model_revision=identity["model_revision"],
        title=title,
        description=description,
        target_type=node_kind,
        target_id=str(node_id),
        status="open",
        priority=priority,
        created_by_user_id=creator_id,
        assigned_to_user_id=assigned_to_user_id,
        content_snapshot=identity["content_snapshot"],
        content_hash=identity["content_hash"],
        due_at=due_at,
    )


async def record_single_task_audits(
    session,
    audit_service,
    *,
    task,
    project_id: int,
    assigned_to_user_id: int,
    node_kind: str,
    node_id: int,
    old_status: str,
) -> None:
    await audit_service.record(
        session=session,
        project_id=project_id,
        action_type="task_created",
        summary="task_created",
        target_type="task",
        target_id=task.id,
        task_id=task.id,
        payload={
            "assigned_to_user_id": assigned_to_user_id,
            "node_kind": node_kind,
            "node_id": node_id,
        },
    )
    if old_status == ConfirmationStatus.NEEDS_CONFIRMATION.value:
        return
    await audit_service.record(
        session=session,
        project_id=project_id,
        action_type="update_confirmation_status",
        summary=(
            f"更新 {node_kind} 状态: {old_status} "
            "-> needs_confirmation (发起确认任务)"
        ),
        target_type=node_kind,
        target_id=node_id,
        task_id=task.id,
        diff={
            "confirmation_status": {
                "before": old_status,
                "after": (
                    ConfirmationStatus.NEEDS_CONFIRMATION.value
                ),
            }
        },
    )


async def process_batch_targets(
    session,
    snapshot_service,
    project_id: int,
    targets: list[dict],
) -> list[dict]:
    processed_targets = []
    for target in targets:
        node_kind = target["node_kind"]
        node_id = target["node_id"]
        snapshot_result, node = await load_validated_target(
            session,
            snapshot_service,
            project_id,
            node_kind,
            node_id,
        )
        identity = await confirmation_identity(session, node)
        processed_targets.append(
            {
                "node_kind": node_kind,
                "node_id": node_id,
                "logical_uuid": identity["target_logical_uuid"],
                "workspace_id": identity["workspace_id"],
                "branch_public_id": identity["branch_public_id"],
                "model_revision": identity["model_revision"],
                "node_name": (
                    getattr(node, "name", None)
                    or snapshot_result["snapshot"].get("name")
                ),
                "snapshot": identity["content_snapshot"],
                "hash": identity["content_hash"],
                "old_status": mark_needs_confirmation(node),
            }
        )
    return processed_targets


def build_batch_confirmation_task(
    *,
    project_id: int,
    creator_id: int,
    assigned_to_user_id: int,
    title: str,
    description: str | None,
    priority: str,
    due_at,
    processed_targets: list[dict],
    workspace_id: int,
    branch_public_id: str,
    public_ref: str,
) -> CollaborationTaskModel:
    return CollaborationTaskModel(
        project_id=project_id,
        task_type="confirm_nodes",
        public_ref=public_ref,
        workspace_id=workspace_id,
        branch_public_id=branch_public_id,
        model_revision=processed_targets[0]["model_revision"],
        title=title,
        description=description,
        target_type=None,
        target_id=None,
        targets=processed_targets,
        status="open",
        priority=priority,
        created_by_user_id=creator_id,
        assigned_to_user_id=assigned_to_user_id,
        due_at=due_at,
    )


async def record_batch_task_audits(
    session,
    audit_service,
    *,
    task,
    project_id: int,
    processed_targets: list[dict],
) -> None:
    await audit_service.record(
        session=session,
        project_id=project_id,
        action_type="task_created",
        summary="task_created",
        target_type="task",
        target_id=task.id,
        task_id=task.id,
    )
    for target in processed_targets:
        if (
            target["old_status"]
            == ConfirmationStatus.NEEDS_CONFIRMATION.value
        ):
            continue
        await audit_service.record(
            session=session,
            project_id=project_id,
            action_type="update_confirmation_status",
            summary=(
                f"更新 {target['node_kind']} 状态: "
                f"{target['old_status']} -> needs_confirmation "
                "(确认任务指派)"
            ),
            target_type=target["node_kind"],
            target_id=target["node_id"],
            task_id=task.id,
            diff={
                "confirmation_status": {
                    "before": target["old_status"],
                    "after": (
                        ConfirmationStatus.NEEDS_CONFIRMATION.value
                    ),
                }
            },
        )
