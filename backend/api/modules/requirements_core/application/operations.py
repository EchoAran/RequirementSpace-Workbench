"""类型化需求操作与共同执行链。

Web 单项编辑、共享应用命令、生成结果与外部候选采纳都编译成同一组类型化操作，由
:func:`apply_requirement_operations` 在一个事务内执行：解析既有对象与组内临时引用、
校验允许字段与目标归属、调用各领域既有的写入规则，并返回正式引用映射与影响集合。

本模块不提交事务、也不推进模型修订：事务边界、修订归属、活动事件与回执由 A02 的共同
协议在提交边界统一处理，领域 handler 与候选适配层不各自提交。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.orm import selectinload

from backend.api.modules.requirements_core.actor.application.actor_service import ActorService
from backend.api.modules.requirements_core.actor.schemas import (
    ActorCreateRequest,
    ActorUpdateRequest,
)
from backend.api.modules.requirements_core.business_object.application.business_object_service import (
    BusinessObjectService,
)
from backend.api.modules.requirements_core.business_object.schemas import (
    BusinessObjectAttributeCreateRequest,
    BusinessObjectAttributeUpdateRequest,
    BusinessObjectCreateRequest,
    BusinessObjectUpdateRequest,
)
from backend.api.modules.requirements_core.domain_rule.application.domain_rule_service import (
    DomainRuleService,
)
from backend.api.modules.requirements_core.domain_rule.schemas import (
    DomainRuleCreateRequest,
    DomainRuleUpdateRequest,
    RuleLinkCreateRequest,
    RuleLinkUpdateRequest,
)
from backend.api.modules.requirements_core.feature.application.feature_service import FeatureService
from backend.api.modules.requirements_core.feature.schemas import (
    FeatureCreateRequest,
    FeatureUpdateRequest,
)
from backend.api.modules.requirements_core.flow.application.flow_service import FlowService
from backend.api.modules.requirements_core.flow.application.flow_transition_service import (
    FlowTransitionService,
)
from backend.api.modules.requirements_core.flow.schemas import (
    FlowCreateRequest,
    FlowStepCreateRequest,
    FlowStepUpdateRequest,
    FlowStepsReorderRequest,
    FlowTransitionCreateRequest,
    FlowTransitionUpdateRequest,
    FlowUpdateRequest,
)
from backend.api.modules.requirements_core.scenario.application.scenario_service import (
    ScenarioService,
)
from backend.api.modules.requirements_core.scenario.schemas import (
    AcceptanceCriterionCreateRequest,
    AcceptanceCriterionUpdateRequest,
    ScenarioCreateRequest,
    ScenarioUpdateRequest,
)
from backend.api.modules.requirements_core.scope.application.commands import (
    ScopeUpsertCommand,
)
from backend.api.modules.requirements_core.scope.application.scope_service import ScopeService
from backend.application.errors import ApplicationError
from backend.application.operations import is_write_contention
from backend.core.actor_context import ActorContext, get_current_actor
from backend.services.audit_service import AuditService
from backend.database.model import (
    ActorModel,
    BranchWorkspaceModel,
    BusinessObjectAttributeModel,
    BusinessObjectModel,
    ConfirmationStatus,
    DomainRuleModel,
    FeatureModel,
    FlowModel,
    FlowStepModel,
    FlowTransitionModel,
    RuleLinkModel,
    ProjectModel,
    ScenarioAcceptanceCriterionModel,
    ScenarioModel,
    ScopeModel,
)

CREATE = "create"
UPDATE = "update"
DELETE = "delete"
LINK = "link"
UNLINK = "unlink"
REORDER = "reorder"
REPLACE = "replace"

# 组内临时引用只在同一次操作批次内有效；既有对象一律用 kind + logical_uuid 定位。
CLIENT_REF = "client_ref"

_KIND_MODELS = {
    "actor": ActorModel,
    "feature": FeatureModel,
    "scenario": ScenarioModel,
    "acceptance_criterion": ScenarioAcceptanceCriterionModel,
    "business_object": BusinessObjectModel,
    "business_object_attribute": BusinessObjectAttributeModel,
    "flow": FlowModel,
    "flow_step": FlowStepModel,
    "flow_transition": FlowTransitionModel,
    "domain_rule": DomainRuleModel,
    "rule_link": RuleLinkModel,
}

# 每种对象只允许明确业务字段，禁止把任意 ORM 列当作公开操作输入。
_CREATE_FIELDS: dict[str, frozenset[str]] = {
    "actor": frozenset({"name", "description"}),
    "feature": frozenset({"name", "description", "parent", "actors", "position"}),
    "scenario": frozenset({"name", "content", "feature", "actor"}),
    "acceptance_criterion": frozenset({"content", "position", "scenario"}),
    "business_object": frozenset({"name", "description"}),
    "business_object_attribute": frozenset(
        {"name", "description", "data_type", "example", "business_object"}
    ),
    "flow": frozenset({"name", "description", "features"}),
    "flow_step": frozenset(
        {
            "name",
            "description",
            "step_type",
            "actors",
            "inputs",
            "outputs",
            "flow",
        }
    ),
    "flow_transition": frozenset(
        {
            "source",
            "target",
            "label",
            "condition_text",
            "is_default",
            "position",
            "semantic_tags",
            "rule_ids",
            "flow",
            "origin",
            "confirmation_status",
        }
    ),
    "domain_rule": frozenset(
        {"title", "statement", "origin", "confirmation_status", "parent_rule"}
    ),
    "rule_link": frozenset(
        {"link_purpose", "context_text", "target_kind", "target_logical_uuid", "rule"}
    ),
    "scope": frozenset(
        {
            "status",
            "reason",
            "positive_summary",
            "negative_summary",
            "positive_picture_base64",
            "negative_picture_base64",
            "kano_category",
            "kano_category_name",
            "feature",
            "last_seen_updated_at",
        }
    ),
    "project_intent": frozenset({"content"}),
}
_UPDATE_FIELDS: dict[str, frozenset[str]] = {
    "actor": frozenset({"name", "description", "last_seen_updated_at"}),
    "feature": frozenset(
        {"name", "description", "actors", "last_seen_updated_at"}
    ),
    "scenario": frozenset({"name", "content", "feature", "actor", "last_seen_updated_at"}),
    "acceptance_criterion": frozenset({"content", "scenario", "last_seen_updated_at"}),
    "business_object": frozenset({"name", "description", "last_seen_updated_at"}),
    "business_object_attribute": frozenset(
        {
            "name",
            "description",
            "data_type",
            "example",
            "business_object",
            "last_seen_updated_at",
        }
    ),
    "flow": frozenset(
        {"name", "description", "features", "last_seen_updated_at"}
    ),
    "flow_step": frozenset(
        {
            "name",
            "description",
            "step_type",
            "actors",
            "inputs",
            "outputs",
            "flow",
            "last_seen_updated_at",
        }
    ),
    "flow_transition": frozenset(
        {
            "label",
            "condition_text",
            "is_default",
            "position",
            "semantic_tags",
            "rule_ids",
            "confirmation_status",
            "flow",
            "last_seen_updated_at",
        }
    ),
    "domain_rule": frozenset(
        {
            "title",
            "statement",
            "origin",
            "confirmation_status",
            "parent_rule",
            "last_seen_updated_at",
        }
    ),
    "rule_link": frozenset(
        {
            "rule",
            "link_purpose",
            "context_text",
            "target_kind",
            "target_logical_uuid",
            "last_seen_updated_at",
        }
    ),
    "scope": frozenset(
        {
            "status",
            "reason",
            "positive_summary",
            "negative_summary",
            "positive_picture_base64",
            "negative_picture_base64",
            "kano_category",
            "kano_category_name",
            "last_seen_updated_at",
        }
    ),
    "project_intent": frozenset({"content"}),
}

# 删除时仍需要父级定位的既有能力（保持 HTTP 路径语义）。
_DELETE_FIELDS: dict[str, frozenset[str]] = {
    "acceptance_criterion": frozenset({"scenario"}),
    "business_object_attribute": frozenset({"business_object"}),
    "flow_step": frozenset({"flow"}),
    "flow_transition": frozenset({"flow"}),
    "rule_link": frozenset({"rule"}),
}

# 关系对象：link/unlink/replace 只作用在这些已声明的关系上。
_RELATION_PARENTS = {
    "feature_actor": "feature",
    "feature_actors": "feature",
    "flow_feature": "flow",
    "flow_features": "flow",
    "flow_step_actor": "flow_step",
    "flow_step_actors": "flow_step",
    "flow_step_input": "flow_step",
    "flow_step_inputs": "flow_step",
    "flow_step_output": "flow_step",
    "flow_step_outputs": "flow_step",
}
_RELATION_TARGETS = {
    "feature_actor": "actor",
    "feature_actors": "actor",
    "flow_feature": "feature",
    "flow_features": "feature",
    "flow_step_actor": "actor",
    "flow_step_actors": "actor",
    "flow_step_input": "business_object",
    "flow_step_inputs": "business_object",
    "flow_step_output": "business_object",
    "flow_step_outputs": "business_object",
}
_COLLECTION_RELATIONS = frozenset(
    {"feature_actors", "flow_features", "flow_step_actors", "flow_step_inputs", "flow_step_outputs"}
)
# 关系操作作用的对象与需要预先加载的关联集合。
_RELATION_LOADS = {
    "feature_actor": (FeatureModel, "actors"),
    "feature_actors": (FeatureModel, "actors"),
    "flow_feature": (FlowModel, "features"),
    "flow_features": (FlowModel, "features"),
    "flow_step_actor": (FlowStepModel, "actors"),
    "flow_step_actors": (FlowStepModel, "actors"),
    "flow_step_input": (FlowStepModel, "input_business_objects"),
    "flow_step_inputs": (FlowStepModel, "input_business_objects"),
    "flow_step_output": (FlowStepModel, "output_business_objects"),
    "flow_step_outputs": (FlowStepModel, "output_business_objects"),
}
# 替换整组规则关联：目标对象 + 完整规则集合。
RULE_ASSOCIATIONS = "rule_associations"

_OPERATION_KEYS = frozenset({"op", "kind", "ref", "client_ref", "fields", "target", "targets", "order"})


def _invalid(code: str, **detail: Any) -> ApplicationError:
    return ApplicationError(
        code,
        422,
        detail={"code": code, **detail},
    )


CONFIRMED_STATUS = "confirmed"


def _reject_writable_confirmed(
    fields: Mapping[str, Any],
    *,
    kind: str,
    op: str,
) -> None:
    """普通 CRUD、共享应用与外部候选不得把对象直接写成 confirmed。

    明确确认入口（任务决策、节点状态）与受信内部生成来源不经过这里；它们在各自
    的命令/执行器调用点显式声明信任，避免用户载荷伪造人工确认。
    """
    value = fields.get("confirmation_status")
    if isinstance(value, str) and value.strip().lower() == CONFIRMED_STATUS:
        raise ApplicationError(
            "confirmation_status_forbidden",
            400,
            detail={
                "code": "confirmation_status_forbidden",
                "kind": kind,
                "op": op,
            },
        )


def _not_found(kind: str, reference: str) -> ApplicationError:
    return ApplicationError(
        "requirement_target_not_found",
        404,
        detail={
            "code": "requirement_target_not_found",
            "kind": kind,
            "reference": reference,
        },
    )


def _snake_key(key: str) -> str:
    out: list[str] = []
    for char in str(key):
        if char.isupper():
            out.append("_")
            out.append(char.lower())
        else:
            out.append(char)
    return "".join(out).lstrip("_")


@dataclass(frozen=True)
class RequirementRef:
    """对象引用：既有对象用 kind + logical_uuid，同批新对象用 client_ref。

    ``row_id`` 只由 HTTP 适配器在内部翻译请求主键时使用，不进入公开操作载荷。
    """

    kind: str
    logical_uuid: str | None = None
    client_ref: str | None = None
    row_id: int | None = None

    @property
    def label(self) -> str:
        return self.client_ref or self.logical_uuid or (
            str(self.row_id) if self.row_id is not None else ""
        )


@dataclass(frozen=True)
class RequirementOperation:
    op: str
    kind: str
    ref: RequirementRef | None = None
    client_ref: str | None = None
    fields: Mapping[str, Any] = field(default_factory=dict)
    target: RequirementRef | None = None
    targets: tuple[RequirementRef, ...] = ()
    order: tuple[RequirementRef, ...] = ()


@dataclass
class OperationOutcome:
    """一次操作批次的结果：正式引用映射、影响集合、关系集合与修订。"""

    refs: dict[str, dict[str, Any]] = field(default_factory=dict)
    affected: list[dict[str, Any]] = field(default_factory=list)
    links: list[dict[str, Any]] = field(default_factory=list)
    reads: set[str] = field(default_factory=set)
    revision: int | None = None
    objects: list[Any] = field(default_factory=list)

    @property
    def primary(self) -> Any:
        return self.objects[-1] if self.objects else None

    def payload(self) -> dict[str, Any]:
        return {
            "refs": dict(self.refs),
            "affected": list(self.affected),
            "links": list(self.links),
            "read_scope": sorted(self.reads),
            "model_revision": self.revision,
        }


def _project_scope(kind: str, model, project_id: int):
    """子实体通过父实体确定项目归属；父实体自身带 project_id。"""
    if kind == "acceptance_criterion":
        return model.scenario_id.in_(
            select(ScenarioModel.id).where(ScenarioModel.project_id == project_id)
        )
    if kind == "business_object_attribute":
        return model.business_object_id.in_(
            select(BusinessObjectModel.id).where(
                BusinessObjectModel.project_id == project_id
            )
        )
    if kind in {"flow_step", "flow_transition"}:
        return model.flow_id.in_(
            select(FlowModel.id).where(FlowModel.project_id == project_id)
        )
    return model.project_id == project_id


def _workspace_scope(kind: str, model, workspace_id: int):
    """同一逻辑 UUID 在各分支工作区各有一份，定位必须限定目标工作区。"""
    if kind == "acceptance_criterion":
        return model.scenario_id.in_(
            select(ScenarioModel.id).where(ScenarioModel.workspace_id == workspace_id)
        )
    if kind == "business_object_attribute":
        return model.business_object_id.in_(
            select(BusinessObjectModel.id).where(
                BusinessObjectModel.workspace_id == workspace_id
            )
        )
    if kind in {"flow_step", "flow_transition"}:
        return model.flow_id.in_(
            select(FlowModel.id).where(FlowModel.workspace_id == workspace_id)
        )
    return model.workspace_id == workspace_id


async def stable_ref(session, *, kind: str, project_id: int, row_id: int) -> RequirementRef:
    """把 HTTP 入口的主键翻译成带稳定引用的内部引用。

    公开操作载荷只接受 kind + logical_uuid；请求主键的归属仍由各领域写入规则校验，
    因此这里不预先改变既有 404/400 语义。
    """
    model = _KIND_MODELS.get(kind)
    if model is None:
        raise _invalid("requirement_operation_invalid", reason="unknown_kind", kind=kind)
    logical_uuid = await session.scalar(
        select(model.logical_uuid).where(
            model.id == row_id,
            _project_scope(kind, model, project_id),
        )
    )
    return RequirementRef(kind=kind, logical_uuid=logical_uuid, row_id=row_id)


def _parse_ref(raw: Any, *, default_kind: str | None = None) -> RequirementRef:
    if isinstance(raw, RequirementRef):
        return raw
    if isinstance(raw, str):
        # 纯字符串只作为组内临时引用，既有对象不允许靠名字定位。
        return RequirementRef(kind=default_kind or "", client_ref=raw)
    if not isinstance(raw, Mapping):
        raise _invalid("requirement_operation_invalid", reason="invalid_ref")
    kind = raw.get("kind") or default_kind
    if not kind:
        raise _invalid("requirement_operation_invalid", reason="ref_kind_required")
    values = {_snake_key(key): value for key, value in raw.items()}
    client_ref = values.get("client_ref")
    logical_uuid = values.get("logical_uuid")
    if client_ref is None and logical_uuid is None:
        raise _invalid("requirement_operation_invalid", reason="ref_identity_required")
    return RequirementRef(
        kind=str(kind),
        logical_uuid=str(logical_uuid) if logical_uuid is not None else None,
        client_ref=str(client_ref) if client_ref is not None else None,
    )


def _parse_operations(
    raw_operations: Iterable[Mapping[str, Any]] | None,
    *,
    allow_confirmed_status: bool = False,
) -> list[RequirementOperation]:
    """把外部载荷规范化为类型化操作，并拒绝未声明的操作、对象类型与字段。"""
    operations: list[RequirementOperation] = []
    seen_refs: set[str] = set()
    for raw in raw_operations or ():
        if not isinstance(raw, Mapping):
            raise _invalid("requirement_operation_invalid", reason="operation_must_be_object")
        values = {_snake_key(key): value for key, value in raw.items()}
        unknown = set(values) - _OPERATION_KEYS
        if unknown:
            raise _invalid(
                "requirement_operation_invalid",
                reason="unknown_operation_key",
                keys=sorted(unknown),
            )
        op = str(values.get("op") or "")
        kind = str(values.get("kind") or "")
        if op not in {CREATE, UPDATE, DELETE, LINK, UNLINK, REORDER, REPLACE}:
            raise _invalid("requirement_operation_invalid", reason="unknown_op", op=op)
        if not kind:
            raise _invalid("requirement_operation_invalid", reason="kind_required")
        fields = values.get("fields") or {}
        if not isinstance(fields, Mapping):
            raise _invalid("requirement_operation_invalid", reason="fields_must_be_object")
        fields = {_snake_key(key): value for key, value in fields.items()}
        if not allow_confirmed_status:
            _reject_writable_confirmed(fields, kind=kind, op=op)

        if op == CREATE:
            allowed = _CREATE_FIELDS.get(kind)
            if kind == "rule_associations" or kind in _RELATION_PARENTS:
                raise _invalid("requirement_operation_invalid", reason="kind_cannot_create", kind=kind)
        elif op == UPDATE:
            allowed = _UPDATE_FIELDS.get(kind)
        elif op == DELETE:
            allowed = _DELETE_FIELDS.get(kind, frozenset())
        else:
            allowed = None
        if allowed is not None:
            unknown_fields = set(fields) - allowed
            if unknown_fields:
                raise _invalid(
                    "requirement_operation_invalid",
                    reason="field_not_allowed",
                    kind=kind,
                    op=op,
                    fields=sorted(unknown_fields),
                )

        ref = _parse_ref(values["ref"]) if values.get("ref") is not None else None
        target = _parse_ref(values["target"]) if values.get("target") is not None else None
        targets = tuple(
            _parse_ref(item) for item in (values.get("targets") or ())
        )
        order = tuple(_parse_ref(item) for item in (values.get("order") or ()))
        client_ref = values.get("client_ref")
        client_ref = str(client_ref) if client_ref is not None else None
        if op != CREATE and client_ref is not None:
            raise _invalid(
                "requirement_operation_invalid", reason="client_ref_only_on_create"
            )
        if client_ref is not None:
            if client_ref in seen_refs:
                raise _invalid(
                    "requirement_operation_invalid",
                    reason="duplicate_client_ref",
                    client_ref=client_ref,
                )
            seen_refs.add(client_ref)

        operations.append(
            RequirementOperation(
                op=op,
                kind=kind,
                ref=ref,
                client_ref=client_ref,
                fields=fields,
                target=target,
                targets=targets,
                order=order,
            )
        )
    if not operations:
        raise _invalid("requirement_operation_invalid", reason="empty_operation_batch")
    return operations


def normalize_requirement_operations(
    operations: Iterable[Mapping[str, Any]],
    *,
    allow_confirmed_status: bool = False,
) -> list[dict[str, Any]]:
    """校验并规范化操作集合，返回可持久化的中立载荷。

    公开载荷只保存稳定引用与组内临时引用：请求主键是不稳定身份，不允许进入候选记录。
    普通候选不接受 confirmed 状态；受信内部生成编译器显式开启。
    """
    return [
        _operation_payload(operation)
        for operation in _parse_operations(
            operations, allow_confirmed_status=allow_confirmed_status
        )
    ]


def _operation_payload(operation: RequirementOperation) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "op": operation.op,
        "kind": operation.kind,
        "fields": _plain_payload(operation.fields),
    }
    if operation.client_ref is not None:
        payload["client_ref"] = operation.client_ref
    if operation.ref is not None:
        payload["ref"] = _ref_payload(operation.ref)
    if operation.target is not None:
        payload["target"] = _ref_payload(operation.target)
    if operation.targets:
        payload["targets"] = [_ref_payload(ref) for ref in operation.targets]
    if operation.order:
        payload["order"] = [_ref_payload(ref) for ref in operation.order]
    return payload


def _ref_payload(ref: RequirementRef) -> dict[str, Any]:
    data: dict[str, Any] = {"kind": ref.kind}
    if ref.logical_uuid is not None:
        data["logical_uuid"] = ref.logical_uuid
    if ref.client_ref is not None:
        data["client_ref"] = ref.client_ref
    if "logical_uuid" not in data and "client_ref" not in data:
        raise _invalid(
            "requirement_operation_invalid",
            reason="ref_not_portable",
            kind=ref.kind,
        )
    return data


def _plain_payload(value: Any) -> Any:
    if isinstance(value, RequirementRef):
        return _ref_payload(value)
    if isinstance(value, Mapping):
        return {key: _plain_payload(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_payload(item) for item in value]
    return value


# 预览与回执展示的业务字段：取落库后的真实值，不回显用户输入。
_PREVIEW_FIELDS = (
    "name",
    "title",
    "description",
    "content",
    "statement",
    "status",
    "reason",
    "position",
)


def _model_field_values(model: Any) -> dict[str, Any]:
    columns = model.__table__.c
    return {
        name: _plain_payload(getattr(model, name))
        for name in _PREVIEW_FIELDS
        if name in columns
    }


class _Runner:
    """一次操作批次内的引用解析、领域写入与影响收集。"""

    def __init__(
        self,
        session,
        *,
        project_id: int,
        workspace_id: int,
        confirmation_status: str | None,
        actor: ActorContext | None = None,
    ) -> None:
        self.session = session
        self.project_id = project_id
        self.workspace_id = workspace_id
        self.confirmation_status = confirmation_status
        self.actor = actor
        self.created: dict[str, dict[str, Any]] = {}
        self.outcome = OperationOutcome()
        self._ref_uuid: str | None = None
        self._services = {
            "actor": ActorService(),
            "feature": FeatureService(),
            "scenario": ScenarioService(),
            "business_object": BusinessObjectService(),
            "flow": FlowService(),
            "flow_transition": FlowTransitionService(),
            "domain_rule": DomainRuleService(),
            "scope": ScopeService(),
        }

    # ---- 引用解析 ----

    async def resolve(self, ref: RequirementRef, expected_kind: str | None = None) -> Any:
        kind = expected_kind or ref.kind
        self.outcome.reads.add(kind)
        if ref.client_ref is not None:
            created = self.created.get(ref.client_ref)
            if created is None:
                raise _invalid(
                    "requirement_operation_invalid",
                    reason="unknown_client_ref",
                    client_ref=ref.client_ref,
                )
            if expected_kind is not None and created["kind"] != expected_kind:
                raise _invalid(
                    "requirement_operation_invalid",
                    reason="client_ref_kind_mismatch",
                    client_ref=ref.client_ref,
                    expected_kind=expected_kind,
                    actual_kind=created["kind"],
                )
            return await self._load(created["kind"], created["id"])
        if ref.row_id is not None:
            model = await self._load(kind, ref.row_id)
            if model is None:
                raise ValueError(f"{kind}_not_found")
            return model
        return await self.find(kind, ref.logical_uuid or "")

    async def find(self, kind: str, logical_uuid: str) -> Any:
        model = _KIND_MODELS.get(kind)
        if model is None:
            raise _invalid("requirement_operation_invalid", reason="unknown_kind", kind=kind)
        row = await self.session.scalar(
            select(model).where(
                _project_scope(kind, model, self.project_id),
                _workspace_scope(kind, model, self.workspace_id),
                model.logical_uuid == logical_uuid,
            )
        )
        if row is not None:
            return row
        elsewhere = await self.session.scalar(
            select(model.id).where(
                _project_scope(kind, model, self.project_id),
                model.logical_uuid == logical_uuid,
            )
        )
        if elsewhere is not None:
            # 同一逻辑对象只存在于项目内的其他工作区：这是跨分支引用，不是缺失对象。
            raise ApplicationError(
                "requirement_scope_mismatch",
                409,
                detail={
                    "code": "requirement_scope_mismatch",
                    "kind": kind,
                    "logical_uuid": logical_uuid,
                },
            )
        raise _not_found(kind, logical_uuid)

    async def _load(self, kind: str, row_id: int) -> Any:
        return await self.session.get(_KIND_MODELS[kind], row_id)

    async def _ids(self, refs: Iterable[Any], kind: str) -> list[int]:
        return await self._parent_values(refs, kind)

    def _record_created(self, kind: str, model: Any, response: Any, client_ref: str | None) -> None:
        entry = {
            "kind": kind,
            "id": int(model.id),
            "logical_uuid": model.logical_uuid,
        }
        self.outcome.affected.append(
            {
                "kind": kind,
                "logical_uuid": model.logical_uuid,
                "change": CREATE,
                "fields": _model_field_values(model),
            }
        )
        if client_ref is not None:
            self.created[client_ref] = entry
            self.outcome.refs[client_ref] = dict(entry)
        self.outcome.objects.append(response)

    def _record_changed(self, kind: str, model: Any, change: str, response: Any = None) -> None:
        self.outcome.affected.append(
            {
                "kind": kind,
                "logical_uuid": getattr(model, "logical_uuid", None) or self._ref_uuid,
                "change": change,
            }
        )
        if response is not None:
            self.outcome.objects.append(response)

    @staticmethod
    def _field_snapshot(operation: RequirementOperation, model: Any) -> dict[str, Any]:
        if model is None or model.id is None:
            return {}
        columns = model.__table__.c
        return {
            name: _plain_payload(getattr(model, name))
            for name in operation.fields
            if name in columns
        }

    def _record_field_diff(
        self, model: Any, mark: int, before: dict[str, Any]
    ) -> None:
        if model is None or not before:
            return
        after = {name: _plain_payload(getattr(model, name)) for name in before}
        diff = {
            name: {"before": before[name], "after": after[name]}
            for name in before
            if before[name] != after[name]
        }
        if not diff:
            return
        for entry in reversed(self.outcome.affected[mark:]):
            if entry.get("change") == UPDATE and entry.get("fields") is None:
                entry["fields"] = diff
                return

    def _status(self, kind: str) -> str | None:
        if self.confirmation_status is None:
            return None
        if kind in {"actor", "feature", "scenario", "acceptance_criterion"}:
            return self.confirmation_status
        return self.confirmation_status

    # ---- 分派 ----

    async def apply(self, operation: RequirementOperation) -> None:
        if operation.kind == "project_intent":
            await self._project_intent(operation)
            return
        if operation.kind == RULE_ASSOCIATIONS:
            await self._rule_associations(operation)
            return
        if operation.kind in _RELATION_PARENTS:
            await self._relation(operation)
            return
        if operation.kind not in _CREATE_FIELDS and operation.kind not in _UPDATE_FIELDS:
            raise _invalid(
                "requirement_operation_invalid",
                reason="unknown_kind",
                kind=operation.kind,
            )
        handler = getattr(self, f"_{operation.kind}")
        if operation.op == CREATE:
            await handler(operation, None)
        elif operation.op == UPDATE:
            # 范围按功能定位，其引用本身就指向功能，不需要先加载范围记录。
            model = None if operation.kind == "scope" else await self._target(operation)
            before = self._field_snapshot(operation, model)
            mark = len(self.outcome.affected)
            await handler(operation, model)
            self._record_field_diff(model, mark, before)
        elif operation.op == DELETE:
            await self._delete(operation)
        elif operation.op == REORDER:
            await self._reorder(operation)
        else:
            raise _invalid(
                "requirement_operation_invalid",
                reason="op_not_supported_for_kind",
                kind=operation.kind,
                op=operation.op,
            )

    async def _target(self, operation: RequirementOperation) -> Any:
        """按引用定位被操作对象。

        HTTP 适配器给出请求主键时不做预加载：缺少或越界的目标仍由领域写入规则给出原有
        错误，避免在适配层提前改变状态码与错误正文。
        """
        ref = self._require_ref(operation)
        self._ref_uuid = ref.logical_uuid
        if ref.row_id is None:
            return await self.resolve(ref, operation.kind)
        model = await self._load(operation.kind, ref.row_id)
        if model is not None:
            return model
        placeholder = _KIND_MODELS[operation.kind]()
        placeholder.id = ref.row_id
        return placeholder

    async def _parent_value(self, ref: Any, kind: str) -> int:
        """把父引用交给领域服务校验：请求主键原样传递，组内或稳定引用在此解析。"""
        self.outcome.reads.add(kind)
        parsed = ref if isinstance(ref, RequirementRef) else _parse_ref(ref)
        if parsed.row_id is not None:
            return int(parsed.row_id)
        return int((await self.resolve(parsed, kind)).id)

    async def _parent_values(self, refs: Iterable[Any], kind: str) -> list[int]:
        return [await self._parent_value(ref, kind) for ref in refs]

    async def _parent_id(
        self, operation: RequirementOperation, field: str, kind: str, fallback: Any
    ) -> int:
        ref = operation.fields.get(field)
        if ref is not None:
            return await self._parent_value(ref, kind)
        if fallback is None:
            raise _invalid(
                "requirement_operation_invalid",
                reason=f"{field}_required",
                kind=operation.kind,
            )
        return int(fallback)

    @staticmethod
    def _require_ref(operation: RequirementOperation) -> RequirementRef:
        if operation.ref is None:
            raise _invalid(
                "requirement_operation_invalid",
                reason="ref_required",
                kind=operation.kind,
                op=operation.op,
            )
        return operation.ref

    # ---- 原始意图 ----

    async def _project_intent(self, operation: RequirementOperation) -> None:
        if operation.op != UPDATE:
            raise _invalid(
                "requirement_operation_invalid",
                reason="op_not_supported_for_kind",
                kind=operation.kind,
                op=operation.op,
            )
        content = operation.fields.get("content")
        if content is None:
            raise _invalid("requirement_operation_invalid", reason="content_required")
        workspace = await self.session.get(BranchWorkspaceModel, self.workspace_id)
        if workspace is None or workspace.project_id != self.project_id:
            raise _not_found("project_intent", str(self.workspace_id))
        after = str(content)
        before = workspace.user_requirements or ""
        workspace.user_requirements = after
        await self.session.flush()
        audit_actor = (
            self.actor if self.actor is not None else get_current_actor()
        )
        refined = (
            audit_actor is not None and audit_actor.actor_type == "ai"
        )
        await AuditService().record(
            session=self.session,
            project_id=self.project_id,
            action_type=(
                "refine_user_requirements"
                if refined
                else "update_user_requirements"
            ),
            summary=(
                "通过LLM精炼优化用户需求文档"
                if refined
                else "手动更新用户需求文档"
            ),
            target_type="workspace",
            target_id=str(self.workspace_id),
            actor=audit_actor,
            diff={"user_requirements": {"before": before, "after": after}},
        )
        public_id = await self.session.scalar(
            select(ProjectModel.public_id).where(ProjectModel.id == self.project_id)
        )
        self.outcome.affected.append(
            {"kind": "project_intent", "logical_uuid": None, "change": UPDATE}
        )
        self.outcome.objects.append(
            {"project_id": public_id, "user_requirements": after}
        )

    # ---- What ----

    async def _actor(self, operation: RequirementOperation, model: Any) -> None:
        fields = operation.fields
        service = self._services["actor"]
        if model is None:
            response = await service.create_actor(
                project_id=self.project_id,
                req=ActorCreateRequest(
                    name=str(fields.get("name") or ""),
                    description=str(fields.get("description") or ""),
                ),
                session=self.session,
                confirmation_status=self._status("actor")
                or ConfirmationStatus.NEEDS_CONFIRMATION.value,
                workspace_id=self.workspace_id,
            )
            await self._attach("actor", response.actor_id, response, operation.client_ref)
            return
        response = await service.update_actor(
            project_id=self.project_id,
            actor_id=model.id,
            req=ActorUpdateRequest(
                name=fields.get("name"),
                description=fields.get("description"),
                last_seen_updated_at=fields.get("last_seen_updated_at"),
            ),
            session=self.session,
            workspace_id=self.workspace_id,
        )
        self._record_changed("actor", model, UPDATE, response)

    async def _feature(self, operation: RequirementOperation, model: Any) -> None:
        fields = operation.fields
        service = self._services["feature"]
        if model is None:
            parent_ref = fields.get("parent")
            parent_id = (
                await self._parent_value(parent_ref, "feature")
                if parent_ref is not None
                else None
            )
            response = await service.create_feature(
                project_id=self.project_id,
                req=FeatureCreateRequest(
                    name=str(fields.get("name") or ""),
                    description=str(fields.get("description") or ""),
                    parent_id=parent_id,
                ),
                session=self.session,
                confirmation_status=self._status("feature")
                or ConfirmationStatus.NEEDS_CONFIRMATION.value,
                workspace_id=self.workspace_id,
                position=fields.get("position"),
            )
            created = await self._attach(
                "feature", response.feature_id, response, operation.client_ref
            )
            actors = fields.get("actors")
            if actors:
                await self._feature_actors_op(
                    created,
                    [(_parse_ref(item)) for item in actors],
                    current=[],
                    replace=True,
                )
            return
        request = FeatureUpdateRequest(
            name=fields.get("name"),
            description=fields.get("description"),
            actor_ids=(
                await self._ids([_parse_ref(item) for item in fields["actors"]], "actor")
                if fields.get("actors") is not None
                else None
            ),
            last_seen_updated_at=fields.get("last_seen_updated_at"),
        )
        response = await service.update_feature(
            project_id=self.project_id,
            feature_id=model.id,
            req=request,
            session=self.session,
            workspace_id=self.workspace_id,
        )
        self._record_changed("feature", model, UPDATE, response)

    async def _scenario(self, operation: RequirementOperation, model: Any) -> None:
        fields = operation.fields
        service = self._services["scenario"]
        if model is None:
            if fields.get("feature") is None or fields.get("actor") is None:
                raise _invalid(
                    "requirement_operation_invalid",
                    reason="scenario_requires_feature_and_actor",
                )
            response = await service.create_scenario(
                project_id=self.project_id,
                req=ScenarioCreateRequest(
                    feature_id=await self._parent_value(fields["feature"], "feature"),
                    actor_id=await self._parent_value(fields["actor"], "actor"),
                    name=str(fields.get("name") or ""),
                    content=str(fields.get("content") or ""),
                ),
                session=self.session,
                confirmation_status=self._status("scenario")
                or ConfirmationStatus.NEEDS_CONFIRMATION.value,
                workspace_id=self.workspace_id,
            )
            await self._attach("scenario", response.scenario_id, response, operation.client_ref)
            return
        # 归属调整只在类型化操作里开放：目标功能与参与者必须先在工作区内解析成功。
        if fields.get("feature") is not None:
            feature = await self.resolve(_parse_ref(fields["feature"]), "feature")
            model.feature_id = int(feature.id)
        if fields.get("actor") is not None:
            actor = await self.resolve(_parse_ref(fields["actor"]), "actor")
            model.actor_id = int(actor.id)
        response = await service.update_scenario(
            project_id=self.project_id,
            scenario_id=model.id,
            req=ScenarioUpdateRequest(
                name=fields.get("name"),
                content=fields.get("content"),
                last_seen_updated_at=fields.get("last_seen_updated_at"),
            ),
            session=self.session,
            workspace_id=self.workspace_id,
        )
        self._record_changed("scenario", model, UPDATE, response)

    async def _acceptance_criterion(self, operation: RequirementOperation, model: Any) -> None:
        fields = operation.fields
        service = self._services["scenario"]
        if model is None:
            scenario_ref = fields.get("scenario")
            if scenario_ref is None:
                raise _invalid(
                    "requirement_operation_invalid",
                    reason="acceptance_criterion_requires_scenario",
                )
            scenario_id = await self._parent_value(scenario_ref, "scenario")
            response = await service.create_acceptance_criterion(
                project_id=self.project_id,
                scenario_id=scenario_id,
                req=AcceptanceCriterionCreateRequest(
                    content=str(fields.get("content") or ""),
                    position=fields.get("position"),
                ),
                session=self.session,
                confirmation_status=self._status("acceptance_criterion")
                or ConfirmationStatus.NEEDS_CONFIRMATION.value,
                workspace_id=self.workspace_id,
            )
            await self._attach(
                "acceptance_criterion", response.criterion_id, response, operation.client_ref
            )
            return
        if model.scenario_id is None and fields.get("scenario") is None:
            raise _invalid("requirement_operation_invalid", reason="invalid_target")
        scenario_id = await self._parent_id(
            operation, "scenario", "scenario", model.scenario_id
        )
        response = await service.update_acceptance_criterion(
            project_id=self.project_id,
            scenario_id=scenario_id,
            ac_id=model.id,
            req=AcceptanceCriterionUpdateRequest(
                content=str(fields.get("content") or ""),
                last_seen_updated_at=fields.get("last_seen_updated_at"),
            ),
            session=self.session,
            workspace_id=self.workspace_id,
        )
        self._record_changed("acceptance_criterion", model, UPDATE, response)

    # ---- How ----

    async def _business_object(self, operation: RequirementOperation, model: Any) -> None:
        fields = operation.fields
        service = self._services["business_object"]
        if model is None:
            response = await service.create_business_object(
                project_id=self.project_id,
                req=BusinessObjectCreateRequest(
                    name=str(fields.get("name") or ""),
                    description=str(fields.get("description") or ""),
                ),
                session=self.session,
                confirmation_status=self._status("business_object")
                or ConfirmationStatus.NEEDS_CONFIRMATION.value,
                workspace_id=self.workspace_id,
            )
            await self._attach(
                "business_object", response.business_object_id, response, operation.client_ref
            )
            return
        response = await service.update_business_object(
            project_id=self.project_id,
            bo_id=model.id,
            req=BusinessObjectUpdateRequest(
                name=fields.get("name"),
                description=fields.get("description"),
                last_seen_updated_at=fields.get("last_seen_updated_at"),
            ),
            session=self.session,
            workspace_id=self.workspace_id,
        )
        self._record_changed("business_object", model, UPDATE, response)

    async def _business_object_attribute(
        self, operation: RequirementOperation, model: Any
    ) -> None:
        fields = operation.fields
        service = self._services["business_object"]
        if model is None:
            business_object_ref = fields.get("business_object")
            if business_object_ref is None:
                raise _invalid(
                    "requirement_operation_invalid",
                    reason="attribute_requires_business_object",
                )
            bo_id = await self._parent_value(business_object_ref, "business_object")
            response = await service.create_business_object_attribute(
                project_id=self.project_id,
                bo_id=bo_id,
                req=BusinessObjectAttributeCreateRequest(
                    name=str(fields.get("name") or ""),
                    description=str(fields.get("description") or ""),
                    data_type=str(fields.get("data_type") or "string"),
                    example=str(fields.get("example") or ""),
                ),
                session=self.session,
                workspace_id=self.workspace_id,
            )
            await self._attach(
                "business_object_attribute",
                response.attribute_id,
                response,
                operation.client_ref,
            )
            return
        bo_id = await self._parent_id(
            operation, "business_object", "business_object", model.business_object_id
        )
        response = await service.update_business_object_attribute(
            project_id=self.project_id,
            bo_id=bo_id,
            attr_id=model.id,
            req=BusinessObjectAttributeUpdateRequest(
                name=fields.get("name"),
                description=fields.get("description"),
                data_type=fields.get("data_type"),
                example=fields.get("example"),
                last_seen_updated_at=fields.get("last_seen_updated_at"),
            ),
            session=self.session,
            workspace_id=self.workspace_id,
        )
        self._record_changed("business_object_attribute", model, UPDATE, response)

    async def _flow(self, operation: RequirementOperation, model: Any) -> None:
        fields = operation.fields
        service = self._services["flow"]
        if model is None:
            feature_ids = await self._ids(
                [_parse_ref(item) for item in fields.get("features") or ()], "feature"
            )
            response = await service.create_flow(
                project_id=self.project_id,
                req=FlowCreateRequest(
                    name=str(fields.get("name") or ""),
                    description=str(fields.get("description") or ""),
                    feature_ids=feature_ids,
                ),
                session=self.session,
                confirmation_status=self._status("flow")
                or ConfirmationStatus.NEEDS_CONFIRMATION.value,
                workspace_id=self.workspace_id,
            )
            await self._attach("flow", response.flow_id, response, operation.client_ref)
            return
        response = await service.update_flow(
            project_id=self.project_id,
            flow_id=model.id,
            req=FlowUpdateRequest(
                name=fields.get("name"),
                description=fields.get("description"),
                feature_ids=(
                    await self._ids(
                        [_parse_ref(item) for item in fields["features"]], "feature"
                    )
                    if fields.get("features") is not None
                    else None
                ),
                last_seen_updated_at=fields.get("last_seen_updated_at"),
            ),
            session=self.session,
            workspace_id=self.workspace_id,
        )
        self._record_changed("flow", model, UPDATE, response)

    async def _flow_step(self, operation: RequirementOperation, model: Any) -> None:
        fields = operation.fields
        service = self._services["flow"]
        if model is None:
            flow_ref = fields.get("flow")
            if flow_ref is None:
                raise _invalid("requirement_operation_invalid", reason="step_requires_flow")
            flow_id = await self._parent_value(flow_ref, "flow")
            response = await service.create_flow_step(
                project_id=self.project_id,
                flow_id=flow_id,
                req=FlowStepCreateRequest(
                    name=str(fields.get("name") or ""),
                    description=str(fields.get("description") or ""),
                    step_type=str(fields.get("step_type") or "action"),
                    actor_ids=await self._ids(
                        [_parse_ref(item) for item in fields.get("actors") or ()], "actor"
                    ),
                    input_business_object_ids=await self._ids(
                        [_parse_ref(item) for item in fields.get("inputs") or ()],
                        "business_object",
                    ),
                    output_business_object_ids=await self._ids(
                        [_parse_ref(item) for item in fields.get("outputs") or ()],
                        "business_object",
                    ),
                ),
                session=self.session,
                workspace_id=self.workspace_id,
            )
            await self._attach("flow_step", response.step_id, response, operation.client_ref)
            return
        flow_id = await self._parent_id(operation, "flow", "flow", model.flow_id)
        response = await service.update_flow_step(
            project_id=self.project_id,
            flow_id=flow_id,
            step_id=model.id,
            req=FlowStepUpdateRequest(
                name=fields.get("name"),
                description=fields.get("description"),
                step_type=fields.get("step_type"),
                actor_ids=(
                    await self._ids([_parse_ref(item) for item in fields["actors"]], "actor")
                    if fields.get("actors") is not None
                    else None
                ),
                input_business_object_ids=(
                    await self._ids(
                        [_parse_ref(item) for item in fields["inputs"]], "business_object"
                    )
                    if fields.get("inputs") is not None
                    else None
                ),
                output_business_object_ids=(
                    await self._ids(
                        [_parse_ref(item) for item in fields["outputs"]], "business_object"
                    )
                    if fields.get("outputs") is not None
                    else None
                ),
                last_seen_updated_at=fields.get("last_seen_updated_at"),
            ),
            session=self.session,
            workspace_id=self.workspace_id,
        )
        self._record_changed("flow_step", model, UPDATE, response)

    async def _flow_transition(self, operation: RequirementOperation, model: Any) -> None:
        fields = operation.fields
        service = self._services["flow_transition"]
        if model is None:
            flow_ref = fields.get("flow")
            if flow_ref is None or fields.get("source") is None or fields.get("target") is None:
                raise _invalid(
                    "requirement_operation_invalid",
                    reason="transition_requires_flow_source_target",
                )
            flow_id = await self._parent_value(flow_ref, "flow")
            response = await service.create_transition(
                project_id=self.project_id,
                flow_id=flow_id,
                request=FlowTransitionCreateRequest(
                    source_step_id=await self._parent_value(fields["source"], "flow_step"),
                    target_step_id=await self._parent_value(fields["target"], "flow_step"),
                    label=str(fields.get("label") or ""),
                    condition_text=str(fields.get("condition_text") or ""),
                    is_default=bool(fields.get("is_default", False)),
                    position=fields.get("position"),
                    semantic_tags=list(fields.get("semantic_tags") or ()),
                    rule_ids=await self._ids(
                        [_parse_ref(item) for item in fields.get("rule_ids") or ()],
                        "domain_rule",
                    ),
                    origin=str(fields.get("origin") or "manual"),
                    confirmation_status=str(
                        fields.get("confirmation_status")
                        or (
                            self.confirmation_status
                            if self.confirmation_status
                            else ConfirmationStatus.NEEDS_CONFIRMATION.value
                        )
                    ),
                ),
                session=self.session,
                workspace_id=self.workspace_id,
            )
            await self._attach(
                "flow_transition", response.id, response, operation.client_ref
            )
            return
        flow_id = await self._parent_id(operation, "flow", "flow", model.flow_id)
        response = await service.update_transition(
            project_id=self.project_id,
            flow_id=flow_id,
            transition_id=model.id,
            request=FlowTransitionUpdateRequest(
                label=fields.get("label"),
                condition_text=fields.get("condition_text"),
                is_default=fields.get("is_default"),
                position=fields.get("position"),
                semantic_tags=fields.get("semantic_tags"),
                rule_ids=(
                    await self._ids(
                        [_parse_ref(item) for item in fields["rule_ids"]], "domain_rule"
                    )
                    if fields.get("rule_ids") is not None
                    else None
                ),
                confirmation_status=fields.get("confirmation_status"),
                last_seen_updated_at=fields.get("last_seen_updated_at"),
            ),
            session=self.session,
            workspace_id=self.workspace_id,
        )
        self._record_changed("flow_transition", model, UPDATE, response)

    # ---- 规则 ----

    async def _domain_rule(self, operation: RequirementOperation, model: Any) -> None:
        fields = operation.fields
        service = self._services["domain_rule"]
        if model is None:
            parent_ref = fields.get("parent_rule")
            response = await service.create_rule(
                session=self.session,
                project_id=self.project_id,
                request=DomainRuleCreateRequest(
                    title=str(fields.get("title") or ""),
                    statement=str(fields.get("statement") or ""),
                    origin=str(fields.get("origin") or "manual"),
                    confirmation_status=str(
                        fields.get("confirmation_status")
                        or (
                            self.confirmation_status
                            if self.confirmation_status
                            else ConfirmationStatus.NEEDS_CONFIRMATION.value
                        )
                    ),
                    parent_rule_id=(
                        await self._parent_value(parent_ref, "domain_rule")
                        if parent_ref is not None
                        else None
                    ),
                ),
                workspace_id=self.workspace_id,
            )
            await self._attach("domain_rule", response.id, response, operation.client_ref)
            return
        parent_ref = fields.get("parent_rule")
        response = await service.update_rule(
            session=self.session,
            project_id=self.project_id,
            rule_id=model.id,
            request=DomainRuleUpdateRequest(
                title=fields.get("title"),
                statement=fields.get("statement"),
                origin=fields.get("origin"),
                confirmation_status=fields.get("confirmation_status"),
                parent_rule_id=(
                    await self._parent_value(parent_ref, "domain_rule")
                    if parent_ref is not None
                    else None
                ),
                last_seen_updated_at=fields.get("last_seen_updated_at"),
            ),
            workspace_id=self.workspace_id,
        )
        self._record_changed("domain_rule", model, UPDATE, response)

    async def _rule_link(self, operation: RequirementOperation, model: Any) -> None:
        fields = operation.fields
        service = self._services["domain_rule"]
        if model is None:
            rule_ref = fields.get("rule")
            if rule_ref is None:
                raise _invalid("requirement_operation_invalid", reason="rule_link_requires_rule")
            rule_id = await self._parent_value(rule_ref, "domain_rule")
            response = await service.create_link(
                session=self.session,
                project_id=self.project_id,
                rule_id=rule_id,
                request=RuleLinkCreateRequest(
                    target_kind=str(fields.get("target_kind") or ""),
                    target_logical_uuid=str(fields.get("target_logical_uuid") or ""),
                    link_purpose=str(fields.get("link_purpose") or "applies_to"),
                    context_text=str(fields.get("context_text") or ""),
                ),
                workspace_id=self.workspace_id,
            )
            await self._attach("rule_link", response.id, response, operation.client_ref)
            return
        rule_ref = fields.get("rule")
        if rule_ref is None:
            raise _invalid("requirement_operation_invalid", reason="rule_link_requires_rule")
        rule_id = await self._parent_value(rule_ref, "domain_rule")
        response = await service.update_link(
            session=self.session,
            project_id=self.project_id,
            rule_id=rule_id,
            link_id=model.id,
            request=RuleLinkUpdateRequest(
                target_kind=fields.get("target_kind"),
                target_logical_uuid=fields.get("target_logical_uuid"),
                link_purpose=fields.get("link_purpose"),
                context_text=fields.get("context_text"),
                last_seen_updated_at=fields.get("last_seen_updated_at"),
            ),
            workspace_id=self.workspace_id,
        )
        self._record_changed("rule_link", model, UPDATE, response)

    async def _rule_associations(self, operation: RequirementOperation) -> None:
        ref = self._require_ref(operation)
        target = await self.resolve(ref)
        rule_ids = await self._ids(list(operation.targets), "domain_rule")
        await self._services["domain_rule"].replace_target_rules(
            session=self.session,
            project_id=self.project_id,
            target_kind=ref.kind,
            target_logical_uuid=target.logical_uuid,
            rule_ids=rule_ids,
            workspace_id=self.workspace_id,
        )
        self.outcome.affected.append(
            {
                "kind": "rule_associations",
                "logical_uuid": target.logical_uuid,
                "change": REPLACE,
                "rule_ids": rule_ids,
            }
        )
        for rule_id in rule_ids:
            self.outcome.links.append(
                {"relation": "rule_association", "target": target.logical_uuid, "rule_id": rule_id}
            )

    # ---- Scope ----

    async def _scope(self, operation: RequirementOperation, model: Any) -> None:
        fields = operation.fields
        # 范围按功能唯一：create 与 update 都落到同一条范围记录上。
        if operation.op == CREATE:
            feature_ref = fields.get("feature")
            if feature_ref is None:
                raise _invalid("requirement_operation_invalid", reason="scope_requires_feature")
        else:
            feature_ref = self._require_ref(operation)
        feature_id = await self._parent_value(feature_ref, "feature")
        feature = await self.session.get(FeatureModel, feature_id)
        scope = await self.session.scalar(
            select(ScopeModel)
            .join(FeatureModel, ScopeModel.feature_id == FeatureModel.id)
            .where(
                FeatureModel.project_id == self.project_id,
                ScopeModel.feature_id == feature_id,
            )
        )
        status = str(fields.get("status") or "").strip().lower()
        if status not in {"current", "postponed", "exclude"}:
            raise _invalid(
                "requirement_operation_invalid",
                reason="scope_status_invalid",
                status=status,
            )
        response = await self._services["scope"].update_scope(
            project_id=self.project_id,
            feature_id=feature_id,
            req=ScopeUpsertCommand(
                status=status,
                reason=str(fields.get("reason") or ""),
                positive_summary=fields.get("positive_summary"),
                negative_summary=fields.get("negative_summary"),
                positive_picture_base64=fields.get("positive_picture_base64"),
                negative_picture_base64=fields.get("negative_picture_base64"),
                kano_category=fields.get("kano_category"),
                kano_category_name=fields.get("kano_category_name"),
                last_seen_updated_at=fields.get("last_seen_updated_at"),
            ),
            session=self.session,
            confirmation_status=self._status("scope")
            or ConfirmationStatus.AI_ASSUMPTION.value,
            workspace_id=self.workspace_id,
        )
        self.outcome.affected.append(
            {
                "kind": "scope",
                "logical_uuid": getattr(scope, "logical_uuid", None),
                "feature_logical_uuid": getattr(feature, "logical_uuid", None),
                "change": CREATE if operation.op == CREATE else UPDATE,
            }
        )
        self.outcome.objects.append(response)

    # ---- 关系 ----

    async def _relation(self, operation: RequirementOperation) -> None:
        parent_kind = _RELATION_PARENTS[operation.kind]
        target_kind = _RELATION_TARGETS[operation.kind]
        parent = await self._relation_parent(operation, parent_kind)
        if operation.op in {LINK, UNLINK}:
            refs = [operation.target] if operation.target is not None else list(operation.targets)
            targets = [await self.resolve(ref, target_kind) for ref in refs if ref is not None]
            replace = False
            unlink = operation.op == UNLINK
        elif operation.op == REPLACE:
            if operation.kind not in _COLLECTION_RELATIONS:
                raise _invalid(
                    "requirement_operation_invalid",
                    reason="relation_not_replaceable",
                    kind=operation.kind,
                )
            targets = [await self.resolve(ref, target_kind) for ref in operation.targets]
            replace = True
            unlink = False
        else:
            raise _invalid(
                "requirement_operation_invalid",
                reason="op_not_supported_for_kind",
                kind=operation.kind,
                op=operation.op,
            )
        await self._feature_actors_op(
            parent,
            targets,
            current=self._current_relation_ids(parent, operation.kind),
            replace=replace,
            unlink=unlink,
            kind=operation.kind,
        )

    async def _relation_parent(self, operation: RequirementOperation, parent_kind: str) -> Any:
        """关系操作需要已加载的关联集合，避免在异步会话里触发同步惰性加载。"""
        ref = self._require_ref(operation)
        model, attribute = _RELATION_LOADS[operation.kind]
        if ref.client_ref is not None:
            created = self.created.get(ref.client_ref)
            if created is None:
                raise _invalid(
                    "requirement_operation_invalid",
                    reason="unknown_client_ref",
                    client_ref=ref.client_ref,
                )
            row_id = created["id"]
        elif ref.row_id is not None:
            row_id = ref.row_id
        else:
            row_id = (await self.resolve(ref, parent_kind)).id
        row = await self.session.scalar(
            select(model)
            .options(selectinload(getattr(model, attribute)))
            .where(model.id == row_id)
        )
        if row is None:
            raise ValueError(f"{parent_kind}_not_found")
        return row

    async def _feature_actors_op(
        self,
        parent: Any,
        targets: Sequence[Any],
        *,
        current: Sequence[int],
        replace: bool = False,
        unlink: bool = False,
        kind: str | None = None,
    ) -> None:
        relation = kind or "feature_actors"
        target_kind = _RELATION_TARGETS.get(relation)
        requested = [
            int(
                (
                    await self.resolve(item, target_kind)
                    if isinstance(item, RequirementRef)
                    else item
                ).id
            )
            for item in targets
        ]
        if replace:
            merged = requested
        elif unlink:
            merged = [value for value in current if value not in requested]
        else:
            merged = current + [value for value in requested if value not in current]
        if relation.startswith("feature_actor"):
            response = await self._services["feature"].update_feature(
                project_id=self.project_id,
                feature_id=parent.id,
                req=FeatureUpdateRequest(actor_ids=merged),
                session=self.session,
                workspace_id=self.workspace_id,
            )
        elif relation.startswith("flow_feature"):
            response = await self._services["flow"].update_flow(
                project_id=self.project_id,
                flow_id=parent.id,
                req=FlowUpdateRequest(feature_ids=merged),
                session=self.session,
                workspace_id=self.workspace_id,
            )
        else:
            field = {
                "flow_step_actor": "actor_ids",
                "flow_step_input": "input_business_object_ids",
                "flow_step_output": "output_business_object_ids",
            }[relation]
            response = await self._services["flow"].update_flow_step(
                project_id=self.project_id,
                flow_id=int(parent.flow_id),
                step_id=parent.id,
                req=FlowStepUpdateRequest(**{field: merged}),
                session=self.session,
                workspace_id=self.workspace_id,
            )
        change = REPLACE if replace else (UNLINK if unlink else LINK)
        self.outcome.affected.append(
            {
                "kind": relation,
                "logical_uuid": getattr(parent, "logical_uuid", None),
                "change": change,
            }
        )
        for target_id in requested if not unlink else []:
            self.outcome.links.append(
                {"relation": relation, "source": getattr(parent, "logical_uuid", None), "target_id": target_id}
            )
        self.outcome.objects.append(response)

    @staticmethod
    def _current_relation_ids(parent: Any, relation: str) -> list[int]:
        if relation.startswith("feature_actor"):
            return [int(actor.id) for actor in parent.actors]
        if relation.startswith("flow_feature"):
            return [int(feature.id) for feature in parent.features]
        if relation.startswith("flow_step_actor"):
            return [int(actor.id) for actor in parent.actors]
        if relation.startswith("flow_step_input"):
            return [int(item.id) for item in parent.input_business_objects]
        return [int(item.id) for item in parent.output_business_objects]

    # ---- 删除与排序 ----

    async def _delete(self, operation: RequirementOperation) -> None:
        model = await self._target(operation)
        kind = operation.kind
        if kind == "actor":
            response = await self._services["actor"].delete_actor(
                project_id=self.project_id,
                actor_id=model.id,
                session=self.session,
                workspace_id=self.workspace_id,
            )
        elif kind == "feature":
            response = await self._services["feature"].delete_feature(
                project_id=self.project_id,
                feature_id=model.id,
                session=self.session,
                workspace_id=self.workspace_id,
            )
        elif kind == "scenario":
            response = await self._services["scenario"].delete_scenario(
                project_id=self.project_id,
                scenario_id=model.id,
                session=self.session,
                workspace_id=self.workspace_id,
            )
        elif kind == "acceptance_criterion":
            scenario_id = await self._parent_id(
                operation, "scenario", "scenario", model.scenario_id
            )
            response = await self._services["scenario"].delete_acceptance_criterion(
                project_id=self.project_id,
                scenario_id=scenario_id,
                ac_id=model.id,
                session=self.session,
                workspace_id=self.workspace_id,
            )
        elif kind == "business_object":
            response = await self._services["business_object"].delete_business_object(
                project_id=self.project_id,
                bo_id=model.id,
                session=self.session,
                workspace_id=self.workspace_id,
            )
        elif kind == "business_object_attribute":
            bo_id = await self._parent_id(
                operation, "business_object", "business_object", model.business_object_id
            )
            response = await self._services["business_object"].delete_business_object_attribute(
                project_id=self.project_id,
                bo_id=bo_id,
                attr_id=model.id,
                session=self.session,
                workspace_id=self.workspace_id,
            )
        elif kind == "flow":
            response = await self._services["flow"].delete_flow(
                project_id=self.project_id,
                flow_id=model.id,
                session=self.session,
                workspace_id=self.workspace_id,
            )
        elif kind == "flow_step":
            flow_id = await self._parent_id(operation, "flow", "flow", model.flow_id)
            response = await self._services["flow"].delete_flow_step(
                project_id=self.project_id,
                flow_id=flow_id,
                step_id=model.id,
                session=self.session,
                workspace_id=self.workspace_id,
            )
        elif kind == "flow_transition":
            flow_id = await self._parent_id(operation, "flow", "flow", model.flow_id)
            response = await self._services["flow_transition"].delete_transition(
                project_id=self.project_id,
                flow_id=flow_id,
                transition_id=model.id,
                session=self.session,
                workspace_id=self.workspace_id,
            )
        elif kind == "domain_rule":
            response = await self._services["domain_rule"].delete_rule(
                session=self.session,
                project_id=self.project_id,
                rule_id=model.id,
                workspace_id=self.workspace_id,
            )
        elif kind == "rule_link":
            rule_ref = operation.fields.get("rule")
            if rule_ref is None:
                raise _invalid(
                    "requirement_operation_invalid", reason="rule_link_requires_rule"
                )
            rule_id = await self._parent_value(rule_ref, "domain_rule")
            response = await self._services["domain_rule"].delete_link(
                session=self.session,
                project_id=self.project_id,
                rule_id=rule_id,
                link_id=model.id,
                workspace_id=self.workspace_id,
            )
        else:
            raise _invalid(
                "requirement_operation_invalid", reason="kind_cannot_delete", kind=kind
            )
        self.outcome.affected.append(
            {
                "kind": kind,
                "logical_uuid": getattr(model, "logical_uuid", None),
                "change": DELETE,
            }
        )
        if response is not None:
            self.outcome.objects.append(response)

    async def _reorder(self, operation: RequirementOperation) -> None:
        if operation.kind != "flow":
            raise _invalid(
                "requirement_operation_invalid",
                reason="kind_cannot_reorder",
                kind=operation.kind,
            )
        flow = await self.resolve(self._require_ref(operation), "flow")
        if not operation.order:
            raise _invalid("requirement_operation_invalid", reason="order_required")
        step_ids = await self._ids(list(operation.order), "flow_step")
        response = await self._services["flow"].reorder_flow_steps(
            project_id=self.project_id,
            flow_id=flow.id,
            req=FlowStepsReorderRequest(step_ids=step_ids),
            session=self.session,
            workspace_id=self.workspace_id,
        )
        self.outcome.affected.append(
            {
                "kind": "flow_steps",
                "logical_uuid": flow.logical_uuid,
                "change": REORDER,
                "step_ids": step_ids,
            }
        )
        self.outcome.objects.append(response)

    # ---- 记录 ----

    async def _attach(
        self, kind: str, row_id: int, response: Any, client_ref: str | None
    ) -> Any:
        model = await self.session.get(_KIND_MODELS[kind], row_id)
        self._record_created(kind, model, response, client_ref)
        return model


async def _read_revision(session, workspace_id: int) -> int | None:
    return await session.scalar(
        select(BranchWorkspaceModel.model_revision).where(
            BranchWorkspaceModel.id == workspace_id
        )
    )


async def apply_requirement_operations(
    session,
    *,
    project_id: int,
    workspace_id: int,
    operations: Iterable[Mapping[str, Any]],
    confirmation_status: str | None = None,
    actor: ActorContext | None = None,
    allow_confirmed_status: bool = False,
) -> OperationOutcome:
    """在调用方事务内执行一组类型化操作。

    - 组内 ``client_ref`` 只能在同一次调用内解析，跨批次引用是明确错误；
    - 任一操作失败时整组随调用方事务回滚，不留下部分写入；
    - 不提交、不推进修订：共同协议在 flush 前取得修订所有权、在提交边界登记事件与回执；
    - 普通用户载荷不能写 confirmed；受信内部来源显式声明 ``allow_confirmed_status``。
    """
    return await execute_requirement_operations(
        session,
        project_id=project_id,
        workspace_id=workspace_id,
        operations=_parse_operations(
            operations, allow_confirmed_status=allow_confirmed_status
        ),
        confirmation_status=confirmation_status,
        actor=actor,
        allow_confirmed_status=allow_confirmed_status,
    )


async def execute_requirement_operations(
    session,
    *,
    project_id: int,
    workspace_id: int,
    operations: Sequence[RequirementOperation],
    confirmation_status: str | None = None,
    actor: ActorContext | None = None,
    allow_confirmed_status: bool = False,
) -> OperationOutcome:
    """执行已规范化的操作序列，供内部适配器（如 GraphPatch 编译结果）复用同一执行链。"""
    if (
        not allow_confirmed_status
        and isinstance(confirmation_status, str)
        and confirmation_status.strip().lower() == CONFIRMED_STATUS
    ):
        raise ApplicationError(
            "confirmation_status_forbidden",
            400,
            detail={"code": "confirmation_status_forbidden"},
        )
    if not allow_confirmed_status:
        for operation in operations:
            _reject_writable_confirmed(
                operation.fields, kind=operation.kind, op=operation.op
            )
    runner = _Runner(
        session,
        project_id=project_id,
        workspace_id=workspace_id,
        confirmation_status=confirmation_status,
        actor=actor,
    )
    for operation in operations:
        await runner.apply(operation)
        await session.flush()
    if runner.outcome.affected:
        from backend.application.confirmation_gateway import (
            invalidate_stale_confirmations,
            invalidate_stale_open_tasks,
        )

        await invalidate_stale_confirmations(
            session,
            project_id=project_id,
            workspace_id=workspace_id,
            actor_id=actor.user_id if actor is not None else None,
        )
        await invalidate_stale_open_tasks(
            session,
            project_id=project_id,
            workspace_id=workspace_id,
            actor_id=actor.user_id if actor is not None else None,
        )
    runner.outcome.revision = await _read_revision(session, workspace_id)
    return runner.outcome


async def preview_requirement_operations(
    session,
    *,
    project_id: int,
    workspace_id: int,
    operations: Iterable[Mapping[str, Any]],
    confirmation_status: str | None = None,
    allow_confirmed_status: bool = False,
) -> OperationOutcome:
    """试运行一组操作并回滚：返回同一份引用映射与影响集合，当前模型保持不变。

    试运行使用独立事务并在其中先取得写顺序：调用方事务不被试写污染，试写持有的锁
    随预览会话关闭即时释放；试运行本身不取得修订、不登记事件与回执。
    """
    parsed = _parse_operations(
        operations, allow_confirmed_status=allow_confirmed_status
    )
    async with _preview_session(session) as trial:
        await _claim_write_order(trial, workspace_id)
        savepoint = await trial.begin_nested()
        try:
            runner = _Runner(
                trial,
                project_id=project_id,
                workspace_id=workspace_id,
                confirmation_status=confirmation_status,
            )
            for operation in parsed:
                await runner.apply(operation)
                await trial.flush()
            runner.outcome.revision = await _read_revision(trial, workspace_id)
            await _serialize_outcome(runner.outcome)
            return runner.outcome
        finally:
            await savepoint.rollback()


@asynccontextmanager
async def _preview_session(session) -> AsyncIterator[Any]:
    """预览专用会话：与调用方事务隔离，结束时关闭以释放试写持有的数据库锁。"""
    maker = async_sessionmaker(
        bind=session.bind,
        class_=type(session),
        expire_on_commit=False,
    )
    trial = maker()
    trial.info.pop("operation", None)
    try:
        yield trial
    finally:
        await trial.rollback()
        await trial.close()


async def _claim_write_order(session, workspace_id: int) -> None:
    """试运行先取写顺序：避免读快照升级为写事务，竞争时给出可重试的明确结果。"""
    try:
        await session.execute(
            text(
                "UPDATE branch_workspaces SET model_revision = model_revision "
                "WHERE id = :workspace_id"
            ),
            {"workspace_id": workspace_id},
        )
    except OperationalError as error:
        if not is_write_contention(error):
            raise
        raise ApplicationError("write_contention", 503) from error


async def _serialize_outcome(outcome: OperationOutcome) -> None:
    """把试运行结果中的响应对象转成可返回的普通数据（保存点回滚后不再持有 ORM 实例）。"""
    serialized = []
    for item in outcome.objects:
        dump = getattr(item, "model_dump", None)
        serialized.append(dump(mode="json", by_alias=True) if dump is not None else item)
    outcome.objects = serialized
