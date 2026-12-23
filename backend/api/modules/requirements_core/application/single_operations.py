"""Shared typed single-operation contract for requirement writes.

HTTP CRUD routes and MCP typed tools both resolve to the same action id,
canonical portable operation payload, stable resource identity and public
result shape. Batch ``apply_changes`` keeps its own action and atomic semantics;
only a single operation that is semantically one of these typed writes is routed
through the same contract.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from sqlalchemy import select

from backend.api.modules.requirements_core.application.operations import (
    _KIND_MODELS,
    _invalid,
    _not_found,
    _project_scope,
    _snake_key,
    _workspace_scope,
    apply_requirement_operations,
    normalize_requirement_operations,
    RequirementRef,
    stable_ref,
)
from backend.application.access import (
    load_principal,
    require_project_role,
    resolve_branch_access,
)
from backend.application.errors import ApplicationError
from backend.core.actor_context import ActorContext
from backend.database.model import BranchWorkspaceModel, OperationReceiptModel, RequirementBranchModel
from backend.api.modules.requirements_core.actor.schemas import ActorResponse
from backend.api.modules.requirements_core.business_object.schemas import (
    BusinessObjectAttributeResponse,
    BusinessObjectResponse,
)
from backend.api.modules.requirements_core.domain_rule.schemas import (
    DomainRuleResponse,
    RuleLinkResponse,
)
from backend.api.modules.requirements_core.feature.schemas import FeatureResponse
from backend.api.modules.requirements_core.flow.schemas import (
    FlowResponse,
    FlowStepResponse,
    FlowTransitionResponse,
)
from backend.api.modules.requirements_core.scenario.schemas import (
    AcceptanceCriterionResponse,
    ScenarioResponse,
)
from backend.api.modules.requirements_core.scope.schemas import ScopeResponse


READ_WRITE_DENIED = "Branch is read-only or protected for current user"
_REF_KIND_ALIASES = {"rule": "domain_rule"}


@dataclass(frozen=True)
class TypedSingleSpec:
    action: str
    kind: str
    op: str
    target_kind: str | None = None
    target_path_key: str | None = None
    parent_kind: str | None = None
    parent_path_key: str | None = None
    response_model: Any = None
    success_status: int = 200
    public_mode: str = "primary"
    message: str | None = None


def _spec(
    action: str,
    kind: str,
    op: str,
    *,
    target_kind: str | None = None,
    target_path_key: str | None = None,
    parent_kind: str | None = None,
    parent_path_key: str | None = None,
    response_model: Any = None,
    success_status: int = 200,
    public_mode: str = "primary",
    message: str | None = None,
) -> TypedSingleSpec:
    return TypedSingleSpec(
        action=action,
        kind=kind,
        op=op,
        target_kind=target_kind,
        target_path_key=target_path_key,
        parent_kind=parent_kind,
        parent_path_key=parent_path_key,
        response_model=response_model,
        success_status=success_status,
        public_mode=public_mode,
        message=message,
    )


TYPED_SINGLE_SPECS: dict[str, TypedSingleSpec] = {
    "requirement.actor.create": _spec(
        "requirement.actor.create", "actor", "create", response_model=ActorResponse
    ),
    "requirement.actor.update": _spec(
        "requirement.actor.update",
        "actor",
        "update",
        target_kind="actor",
        target_path_key="actor_id",
        response_model=ActorResponse,
    ),
    "requirement.actor.delete": _spec(
        "requirement.actor.delete",
        "actor",
        "delete",
        target_kind="actor",
        target_path_key="actor_id",
    ),
    "requirement.feature.create": _spec(
        "requirement.feature.create", "feature", "create", response_model=FeatureResponse
    ),
    "requirement.feature.update": _spec(
        "requirement.feature.update",
        "feature",
        "update",
        target_kind="feature",
        target_path_key="feature_id",
        response_model=FeatureResponse,
    ),
    "requirement.feature.delete": _spec(
        "requirement.feature.delete",
        "feature",
        "delete",
        target_kind="feature",
        target_path_key="feature_id",
    ),
    "requirement.feature.scope.update": _spec(
        "requirement.feature.scope.update",
        "scope",
        "create",
        parent_kind="feature",
        parent_path_key="feature_id",
        response_model=ScopeResponse,
    ),
    "requirement.scenario.create": _spec(
        "requirement.scenario.create", "scenario", "create", response_model=ScenarioResponse
    ),
    "requirement.scenario.update": _spec(
        "requirement.scenario.update",
        "scenario",
        "update",
        target_kind="scenario",
        target_path_key="scenario_id",
        response_model=ScenarioResponse,
    ),
    "requirement.scenario.delete": _spec(
        "requirement.scenario.delete",
        "scenario",
        "delete",
        target_kind="scenario",
        target_path_key="scenario_id",
    ),
    "requirement.acceptance_criterion.create": _spec(
        "requirement.acceptance_criterion.create",
        "acceptance_criterion",
        "create",
        parent_kind="scenario",
        parent_path_key="scenario_id",
        response_model=AcceptanceCriterionResponse,
    ),
    "requirement.acceptance_criterion.update": _spec(
        "requirement.acceptance_criterion.update",
        "acceptance_criterion",
        "update",
        target_kind="acceptance_criterion",
        target_path_key="ac_id",
        parent_kind="scenario",
        parent_path_key="scenario_id",
        response_model=AcceptanceCriterionResponse,
    ),
    "requirement.acceptance_criterion.delete": _spec(
        "requirement.acceptance_criterion.delete",
        "acceptance_criterion",
        "delete",
        target_kind="acceptance_criterion",
        target_path_key="ac_id",
        parent_kind="scenario",
        parent_path_key="scenario_id",
    ),
    "requirement.business_object.create": _spec(
        "requirement.business_object.create",
        "business_object",
        "create",
        response_model=BusinessObjectResponse,
    ),
    "requirement.business_object.update": _spec(
        "requirement.business_object.update",
        "business_object",
        "update",
        target_kind="business_object",
        target_path_key="bo_id",
        response_model=BusinessObjectResponse,
    ),
    "requirement.business_object.delete": _spec(
        "requirement.business_object.delete",
        "business_object",
        "delete",
        target_kind="business_object",
        target_path_key="bo_id",
    ),
    "requirement.business_object_attribute.create": _spec(
        "requirement.business_object_attribute.create",
        "business_object_attribute",
        "create",
        parent_kind="business_object",
        parent_path_key="bo_id",
        response_model=BusinessObjectAttributeResponse,
    ),
    "requirement.business_object_attribute.update": _spec(
        "requirement.business_object_attribute.update",
        "business_object_attribute",
        "update",
        target_kind="business_object_attribute",
        target_path_key="attr_id",
        parent_kind="business_object",
        parent_path_key="bo_id",
        response_model=BusinessObjectAttributeResponse,
    ),
    "requirement.business_object_attribute.delete": _spec(
        "requirement.business_object_attribute.delete",
        "business_object_attribute",
        "delete",
        target_kind="business_object_attribute",
        target_path_key="attr_id",
        parent_kind="business_object",
        parent_path_key="bo_id",
    ),
    "requirement.flow.create": _spec(
        "requirement.flow.create", "flow", "create", response_model=FlowResponse
    ),
    "requirement.flow.update": _spec(
        "requirement.flow.update",
        "flow",
        "update",
        target_kind="flow",
        target_path_key="flow_id",
        response_model=FlowResponse,
    ),
    "requirement.flow.delete": _spec(
        "requirement.flow.delete",
        "flow",
        "delete",
        target_kind="flow",
        target_path_key="flow_id",
    ),
    "requirement.flow_step.create": _spec(
        "requirement.flow_step.create",
        "flow_step",
        "create",
        parent_kind="flow",
        parent_path_key="flow_id",
        response_model=FlowStepResponse,
    ),
    "requirement.flow_step.reorder": _spec(
        "requirement.flow_step.reorder",
        "flow",
        "reorder",
        target_kind="flow",
        target_path_key="flow_id",
        response_model=FlowResponse,
    ),
    "requirement.flow_step.update": _spec(
        "requirement.flow_step.update",
        "flow_step",
        "update",
        target_kind="flow_step",
        target_path_key="step_id",
        parent_kind="flow",
        parent_path_key="flow_id",
        response_model=FlowStepResponse,
    ),
    "requirement.flow_step.delete": _spec(
        "requirement.flow_step.delete",
        "flow_step",
        "delete",
        target_kind="flow_step",
        target_path_key="step_id",
        parent_kind="flow",
        parent_path_key="flow_id",
    ),
    "requirement.flow_transition.create": _spec(
        "requirement.flow_transition.create",
        "flow_transition",
        "create",
        parent_kind="flow",
        parent_path_key="flow_id",
        response_model=FlowTransitionResponse,
    ),
    "requirement.flow_transition.update": _spec(
        "requirement.flow_transition.update",
        "flow_transition",
        "update",
        target_kind="flow_transition",
        target_path_key="transition_id",
        parent_kind="flow",
        parent_path_key="flow_id",
        response_model=FlowTransitionResponse,
    ),
    "requirement.flow_transition.delete": _spec(
        "requirement.flow_transition.delete",
        "flow_transition",
        "delete",
        target_kind="flow_transition",
        target_path_key="transition_id",
        parent_kind="flow",
        parent_path_key="flow_id",
        public_mode="status_ok",
    ),
    "requirement.rule.create": _spec(
        "requirement.rule.create",
        "domain_rule",
        "create",
        response_model=DomainRuleResponse,
        success_status=201,
        public_mode="rule",
    ),
    "requirement.rule.update": _spec(
        "requirement.rule.update",
        "domain_rule",
        "update",
        target_kind="domain_rule",
        target_path_key="rule_id",
        response_model=DomainRuleResponse,
        public_mode="rule",
    ),
    "requirement.rule.delete": _spec(
        "requirement.rule.delete",
        "domain_rule",
        "delete",
        target_kind="domain_rule",
        target_path_key="rule_id",
        public_mode="message",
        message="Domain rule deleted successfully",
    ),
    "requirement.rule_link.replace": _spec(
        "requirement.rule_link.replace",
        "rule_associations",
        "replace",
        success_status=204,
        public_mode="empty",
    ),
    "requirement.rule_link.create": _spec(
        "requirement.rule_link.create",
        "rule_link",
        "create",
        parent_kind="domain_rule",
        parent_path_key="rule_id",
        response_model=RuleLinkResponse,
        success_status=201,
        public_mode="link",
    ),
    "requirement.rule_link.update": _spec(
        "requirement.rule_link.update",
        "rule_link",
        "update",
        target_kind="rule_link",
        target_path_key="link_id",
        response_model=RuleLinkResponse,
        public_mode="link",
    ),
    "requirement.rule_link.delete": _spec(
        "requirement.rule_link.delete",
        "rule_link",
        "delete",
        target_kind="rule_link",
        target_path_key="link_id",
        public_mode="message",
        message="Rule link deleted successfully",
    ),
}

TYPED_SINGLE_ACTIONS = frozenset(TYPED_SINGLE_SPECS)

_KIND_ACTION_PREFIX = {
    "actor": "requirement.actor",
    "feature": "requirement.feature",
    "scenario": "requirement.scenario",
    "acceptance_criterion": "requirement.acceptance_criterion",
    "business_object": "requirement.business_object",
    "business_object_attribute": "requirement.business_object_attribute",
    "flow": "requirement.flow",
    "flow_step": "requirement.flow_step",
    "flow_transition": "requirement.flow_transition",
    "domain_rule": "requirement.rule",
    "rule_link": "requirement.rule_link",
}


def typed_single_contract(action: str) -> tuple[Any, int] | None:
    spec = TYPED_SINGLE_SPECS.get(action)
    if spec is None:
        return None
    return spec.response_model, spec.success_status


def action_for_single_operation(operation: Mapping[str, Any]) -> str | None:
    """Return the typed action for a canonical single operation, if any."""
    values = {_snake_key(key): value for key, value in operation.items()}
    op = str(values.get("op") or "")
    kind = str(values.get("kind") or "")
    if op == "create" and kind == "scope":
        return "requirement.feature.scope.update"
    if op == "reorder" and kind == "flow":
        return "requirement.flow_step.reorder"
    if op == "replace" and kind == "rule_associations":
        return "requirement.rule_link.replace"
    prefix = _KIND_ACTION_PREFIX.get(kind)
    if prefix is None:
        return None
    action = f"{prefix}.{op}"
    return action if action in TYPED_SINGLE_SPECS else None


@dataclass(frozen=True)
class BuiltSingleOperation:
    action: str
    payload: dict[str, Any]
    resources: tuple[tuple[str, str], ...]
    alias: str | None
    numeric_refs: dict[str, tuple[str, int]] = field(default_factory=dict)


def _ref_key(kind: str, logical_uuid: str) -> str:
    return f"{kind}:{logical_uuid}"


def _placeholder_ref(kind: str, row_id: int) -> dict[str, Any]:
    return {"kind": kind, "logical_uuid": f"__missing__:{kind}:{row_id}"}


def _identity_parts(resources: tuple[tuple[str, str], ...]) -> set[tuple[str, str]]:
    return {part for part in resources}


def _collect_identities(payload: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    identities: set[str] = set()

    def add(value: Any) -> None:
        if isinstance(value, Mapping):
            kind = value.get("kind")
            logical_uuid = value.get("logical_uuid")
            if kind and logical_uuid:
                identities.add(_ref_key(str(kind), str(logical_uuid)))
            return
        if isinstance(value, (list, tuple)):
            for item in value:
                add(item)

    def walk(value: Any) -> None:
        if isinstance(value, Mapping):
            if value.get("kind") and value.get("logical_uuid"):
                add(value)
            for key, item in value.items():
                if key in {"ref", "target", "targets", "order", "fields"}:
                    if key in {"ref", "target"}:
                        add(item)
                    elif key in {"targets", "order"}:
                        add(item)
                    else:
                        walk(item)
                elif key not in {"kind", "logical_uuid", "client_ref"}:
                    walk(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                walk(item)

    walk(payload)
    fields = payload.get("fields")
    if isinstance(fields, Mapping):
        target_kind = fields.get("target_kind")
        target_uuid = fields.get("target_logical_uuid")
        if target_kind and target_uuid:
            identities.add(_ref_key(str(target_kind), str(target_uuid)))
    return tuple(
        ("reference", identity) for identity in sorted(identities)
    )


async def _row_in_workspace(
    session,
    kind: str,
    *,
    project_id: int,
    workspace_id: int,
    row_id: int | None = None,
    logical_uuid: str | None = None,
):
    model = _KIND_MODELS.get(kind)
    if model is None:
        return None
    stmt = select(model).where(
        _project_scope(kind, model, project_id),
        _workspace_scope(kind, model, workspace_id),
    )
    if row_id is not None:
        stmt = stmt.where(model.id == row_id)
    else:
        stmt = stmt.where(model.logical_uuid == logical_uuid)
    return await session.scalar(stmt)


async def _row_exists_in_project(session, kind: str, *, project_id: int, row_id: int) -> bool:
    model = _KIND_MODELS.get(kind)
    if model is None:
        return False
    value = await session.scalar(
        select(model.id).where(
            _project_scope(kind, model, project_id),
            model.id == row_id,
        )
    )
    return value is not None


def _canonical_ref(raw: Any, expected_kind: str | None) -> dict[str, Any]:
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise _invalid("requirement_operation_invalid", reason="invalid_ref")
        if ":" in text:
            kind, logical_uuid = text.split(":", 1)
            kind = _REF_KIND_ALIASES.get(kind, kind)
            if kind not in _KIND_MODELS and kind != expected_kind:
                raise _invalid(
                    "requirement_operation_invalid",
                    reason="unknown_ref_kind",
                    kind=kind,
                )
            raw = {"kind": kind, "logical_uuid": logical_uuid}
        else:
            raise _invalid(
                "requirement_operation_invalid",
                reason="ref_identity_required",
                kind=expected_kind,
            )
    if isinstance(raw, Mapping):
        values = {_snake_key(key): value for key, value in raw.items()}
        kind = values.get("kind") or expected_kind
        if not kind:
            raise _invalid("requirement_operation_invalid", reason="ref_kind_required")
        kind = _REF_KIND_ALIASES.get(str(kind), str(kind))
        if expected_kind is not None and str(kind) != expected_kind:
            raise _invalid(
                "requirement_operation_invalid",
                reason="ref_kind_mismatch",
                expected=expected_kind,
                actual=str(kind),
            )
        if values.get("logical_uuid") is not None:
            return {"kind": str(kind), "logical_uuid": str(values["logical_uuid"])}
        if values.get("client_ref") is not None:
            raise _invalid(
                "requirement_operation_invalid",
                reason="ref_must_be_stable",
                kind=str(kind),
            )
        raise _invalid("requirement_operation_invalid", reason="ref_identity_required")
    if hasattr(raw, "kind") and hasattr(raw, "logical_uuid"):
        kind = getattr(raw, "kind")
        logical_uuid = getattr(raw, "logical_uuid")
        if logical_uuid is None:
            raise _invalid("requirement_operation_invalid", reason="ref_must_be_stable")
        return _canonical_ref(
            {"kind": kind, "logical_uuid": logical_uuid}, expected_kind
        )
    raise _invalid("requirement_operation_invalid", reason="invalid_ref")


async def _field_ref(
    session,
    value: Any,
    kind: str,
    *,
    mode: str,
    project_id: int,
    workspace_id: int,
    numeric_refs: dict[str, tuple[str, int]] | None = None,
) -> dict[str, Any]:
    if isinstance(value, bool):
        raise _invalid("requirement_operation_invalid", reason="invalid_ref", kind=kind)
    if isinstance(value, int) or (isinstance(value, str) and value.isdigit()):
        row_id = int(value)
        row = await _row_in_workspace(
            session, kind, project_id=project_id, workspace_id=workspace_id, row_id=row_id
        )
        if row is None:
            if mode == "http":
                ref = _placeholder_ref(kind, row_id)
                if numeric_refs is not None:
                    numeric_refs[_ref_key(kind, ref["logical_uuid"])] = (kind, row_id)
                return ref
            raise ApplicationError(
                "requirement_operation_invalid",
                400,
                detail={
                    "code": "requirement_reference_invalid",
                    "kind": kind,
                    "reference": str(value),
                },
            )
        ref = {"kind": kind, "logical_uuid": row.logical_uuid}
        if numeric_refs is not None:
            numeric_refs[_ref_key(kind, row.logical_uuid)] = (kind, row_id)
        return ref
    if isinstance(value, str):
        text = value.strip()
        if ":" in text:
            prefix, logical_uuid = text.split(":", 1)
            prefix = _REF_KIND_ALIASES.get(prefix, prefix)
            if prefix in _KIND_MODELS or prefix == kind:
                if prefix != kind:
                    raise _invalid(
                        "requirement_operation_invalid",
                        reason="ref_kind_mismatch",
                        expected=kind,
                        actual=prefix,
                    )
                return {"kind": kind, "logical_uuid": logical_uuid}
        if mode == "operation":
            return {"kind": kind, "client_ref": text}
        raise _invalid("requirement_operation_invalid", reason="invalid_ref", kind=kind)
    if isinstance(value, Mapping):
        return _canonical_ref(value, kind)
    if hasattr(value, "kind") and hasattr(value, "logical_uuid"):
        return _canonical_ref(value, kind)
    raise _invalid("requirement_operation_invalid", reason="invalid_ref", kind=kind)


async def _field_refs(
    session,
    values: Any,
    kind: str,
    *,
    mode: str,
    project_id: int,
    workspace_id: int,
    numeric_refs: dict[str, tuple[str, int]] | None = None,
) -> list[dict[str, Any]]:
    if not isinstance(values, (list, tuple)):
        raise _invalid("requirement_operation_invalid", reason="ref_list_required", kind=kind)
    return [
        await _field_ref(
            session,
            item,
            kind,
            mode=mode,
            project_id=project_id,
            workspace_id=workspace_id,
            numeric_refs=numeric_refs,
        )
        for item in values
    ]


def _first_present(source: Mapping[str, Any], names: tuple[str, ...]) -> tuple[bool, Any]:
    for name in names:
        if name in source and source[name] is not None:
            return True, source[name]
    return False, None


def _raw(source: Mapping[str, Any], *names: str, default: Any = None) -> Any:
    for name in names:
        if name in source and source[name] is not None:
            return source[name]
    return default


async def _normalize_fields(
    session,
    spec: TypedSingleSpec,
    source: Mapping[str, Any],
    *,
    mode: str,
    path: Mapping[str, Any],
    project_id: int,
    workspace_id: int,
    target_row: Any = None,
    numeric_refs: dict[str, tuple[str, int]] | None = None,
) -> dict[str, Any]:
    kind = spec.kind
    op = spec.op

    async def ref(value: Any, ref_kind: str) -> dict[str, Any]:
        return await _field_ref(
            session,
            value,
            ref_kind,
            mode=mode,
            project_id=project_id,
            workspace_id=workspace_id,
            numeric_refs=numeric_refs,
        )

    async def refs(
        value: Any, ref_kind: str, error_detail: str | None = None
    ) -> list[dict[str, Any]]:
        try:
            return await _field_refs(
                session,
                value,
                ref_kind,
                mode=mode,
                project_id=project_id,
                workspace_id=workspace_id,
                numeric_refs=numeric_refs,
            )
        except ApplicationError as error:
            if error_detail is not None and error.code == "requirement_operation_invalid":
                raise ApplicationError(
                    "requirement_reference_invalid", 400, detail=error_detail
                ) from error
            raise

    async def path_ref(path_key: str, ref_kind: str) -> dict[str, Any] | None:
        value = path.get(path_key)
        if value is None:
            return None
        return await ref(value, ref_kind)

    fields: dict[str, Any] = {}
    if op == "delete":
        if kind == "rule_link":
            rule_value = _raw(source, "rule")
            if rule_value is None:
                rule_value = await path_ref("rule_id", "domain_rule")
            if rule_value is None and target_row is not None:
                rule_value = await stable_ref(
                    session,
                    kind="domain_rule",
                    project_id=project_id,
                    row_id=target_row.rule_id,
                )
            if rule_value is None:
                raise _invalid(
                    "requirement_operation_invalid", reason="rule_link_requires_rule"
                )
            fields["rule"] = await ref(rule_value, "domain_rule")
        return fields

    if op == "update":
        if kind == "actor":
            for key in ("name", "description", "last_seen_updated_at"):
                present, value = _first_present(source, (key,))
                if present:
                    fields[key] = value
            return fields
        if kind == "feature":
            for key in ("name", "description", "last_seen_updated_at"):
                present, value = _first_present(source, (key,))
                if present:
                    fields[key] = value
            present, value = _first_present(source, ("actors", "actor_ids"))
            if present:
                fields["actors"] = await refs(
                    value, "actor", "invalid_actor_reference"
                )
            return fields
        if kind == "scope":
            feature_value = _raw(source, "feature")
            if feature_value is None:
                feature_value = await path_ref("feature_id", "feature")
            if feature_value is not None:
                fields["feature"] = await ref(feature_value, "feature")
            for key in ("status", "reason", "positive_summary", "negative_summary", "last_seen_updated_at"):
                present, value = _first_present(source, (key,))
                if present:
                    fields[key] = value
            return fields
        if kind == "scenario":
            for key in ("name", "content", "last_seen_updated_at"):
                present, value = _first_present(source, (key,))
                if present:
                    fields[key] = value
            present, value = _first_present(source, ("feature", "feature_id"))
            if present:
                fields["feature"] = await ref(value, "feature")
            present, value = _first_present(source, ("actor", "actor_id"))
            if present:
                fields["actor"] = await ref(value, "actor")
            return fields
        if kind == "acceptance_criterion":
            present, value = _first_present(source, ("content",))
            if present:
                fields["content"] = value
            present, value = _first_present(source, ("last_seen_updated_at",))
            if present:
                fields["last_seen_updated_at"] = value
            return fields
        if kind == "business_object":
            for key in ("name", "description", "last_seen_updated_at"):
                present, value = _first_present(source, (key,))
                if present:
                    fields[key] = value
            return fields
        if kind == "business_object_attribute":
            for key in ("name", "description", "data_type", "example", "last_seen_updated_at"):
                present, value = _first_present(source, (key,))
                if present:
                    fields[key] = value
            return fields
        if kind == "flow":
            for key in ("name", "description", "last_seen_updated_at"):
                present, value = _first_present(source, (key,))
                if present:
                    fields[key] = value
            present, value = _first_present(source, ("features", "feature_ids"))
            if present:
                fields["features"] = await refs(
                    value, "feature", "invalid_feature_ids"
                )
            return fields
        if kind == "flow_step":
            for key in ("name", "description", "step_type", "last_seen_updated_at"):
                present, value = _first_present(source, (key,))
                if present:
                    fields[key] = value
            present, value = _first_present(
                source, ("actors", "actor_ids")
            )
            if present:
                fields["actors"] = await refs(
                    value, "actor", "invalid_actor_ids"
                )
            present, value = _first_present(
                source, ("inputs", "input_business_object_ids")
            )
            if present:
                fields["inputs"] = await refs(
                    value, "business_object", "invalid_input_business_object_ids"
                )
            present, value = _first_present(
                source, ("outputs", "output_business_object_ids")
            )
            if present:
                fields["outputs"] = await refs(
                    value, "business_object", "invalid_output_business_object_ids"
                )
            return fields
        if kind == "flow_transition":
            for key in (
                "label",
                "condition_text",
                "is_default",
                "position",
                "confirmation_status",
                "last_seen_updated_at",
            ):
                present, value = _first_present(source, (key,))
                if present:
                    fields[key] = value
            present, value = _first_present(source, ("semantic_tags",))
            if present:
                fields["semantic_tags"] = value
            present, value = _first_present(source, ("rule_ids",))
            if present:
                fields["rule_ids"] = await refs(value, "domain_rule")
            return fields
        if kind == "domain_rule":
            for key in (
                "title",
                "statement",
                "origin",
                "confirmation_status",
                "last_seen_updated_at",
            ):
                present, value = _first_present(source, (key,))
                if present:
                    fields[key] = value
            present, value = _first_present(source, ("parent_rule", "parent_rule_id"))
            if present:
                fields["parent_rule"] = await ref(value, "domain_rule")
            return fields
        if kind == "rule_link":
            rule_value = _raw(source, "rule")
            if rule_value is None:
                rule_value = await path_ref("rule_id", "domain_rule")
            if rule_value is None and target_row is not None:
                rule_value = await stable_ref(
                    session,
                    kind="domain_rule",
                    project_id=project_id,
                    row_id=target_row.rule_id,
                )
            if rule_value is None:
                raise _invalid(
                    "requirement_operation_invalid", reason="rule_link_requires_rule"
                )
            fields["rule"] = await ref(rule_value, "domain_rule")
            for key in (
                "target_kind",
                "target_logical_uuid",
                "link_purpose",
                "context_text",
                "last_seen_updated_at",
            ):
                present, value = _first_present(source, (key,))
                if present:
                    fields[key] = value
            return fields
        raise _invalid(
            "requirement_operation_invalid", reason="kind_cannot_update", kind=kind
        )

    if op != "create":
        raise _invalid(
            "requirement_operation_invalid", reason="op_not_supported_for_kind", kind=kind
        )

    if kind == "actor":
        fields["name"] = str(_raw(source, "name", default="") or "")
        fields["description"] = str(_raw(source, "description", default="") or "")
        return fields
    if kind == "feature":
        fields["name"] = str(_raw(source, "name", default="") or "")
        fields["description"] = str(_raw(source, "description", default="") or "")
        present, value = _first_present(source, ("parent", "parent_id"))
        if present:
            fields["parent"] = await ref(value, "feature")
        present, value = _first_present(source, ("actors", "actor_ids"))
        if present:
            fields["actors"] = await refs(value, "actor")
        return fields
    if kind == "scope":
        feature_value = _raw(source, "feature")
        if feature_value is None:
            feature_value = await path_ref("feature_id", "feature")
        if feature_value is None:
            raise _invalid(
                "requirement_operation_invalid", reason="scope_requires_feature"
            )
        fields["feature"] = (
            await ref(feature_value, "feature")
        )
        fields["status"] = _raw(source, "status", default="")
        fields["reason"] = _raw(source, "reason", default="")
        fields["positive_summary"] = _raw(source, "positive_summary")
        fields["negative_summary"] = _raw(source, "negative_summary")
        fields["last_seen_updated_at"] = _raw(source, "last_seen_updated_at")
        return fields
    if kind == "scenario":
        fields["name"] = str(_raw(source, "name", default="") or "")
        fields["content"] = str(_raw(source, "content", default="") or "")
        feature_value = _raw(source, "feature", "feature_id")
        actor_value = _raw(source, "actor", "actor_id")
        if feature_value is None or actor_value is None:
            raise _invalid(
                "requirement_operation_invalid", reason="scenario_requires_feature_actor"
            )
        fields["feature"] = await ref(feature_value, "feature")
        fields["actor"] = await ref(actor_value, "actor")
        return fields
    if kind == "acceptance_criterion":
        scenario_value = _raw(source, "scenario")
        if scenario_value is None:
            scenario_value = await path_ref("scenario_id", "scenario")
        if scenario_value is None:
            raise _invalid(
                "requirement_operation_invalid", reason="criterion_requires_scenario"
            )
        fields["content"] = str(_raw(source, "content", default="") or "")
        fields["position"] = _raw(source, "position")
        fields["scenario"] = await ref(scenario_value, "scenario")
        return fields
    if kind == "business_object":
        fields["name"] = str(_raw(source, "name", default="") or "")
        fields["description"] = str(_raw(source, "description", default="") or "")
        return fields
    if kind == "business_object_attribute":
        bo_value = _raw(source, "business_object")
        if bo_value is None:
            bo_value = await path_ref("bo_id", "business_object")
        if bo_value is None:
            raise _invalid(
                "requirement_operation_invalid",
                reason="attribute_requires_business_object",
            )
        fields["name"] = str(_raw(source, "name", default="") or "")
        fields["description"] = str(_raw(source, "description", default="") or "")
        fields["data_type"] = str(_raw(source, "data_type", default="string") or "string")
        fields["example"] = str(_raw(source, "example", default="") or "")
        fields["business_object"] = await ref(bo_value, "business_object")
        return fields
    if kind == "flow":
        fields["name"] = str(_raw(source, "name", default="") or "")
        fields["description"] = str(_raw(source, "description", default="") or "")
        values = _raw(source, "features", "feature_ids", default=[])
        if values is None:
            values = []
        fields["features"] = await refs(values, "feature", "invalid_feature_ids")
        return fields
    if kind == "flow_step":
        flow_value = _raw(source, "flow")
        if flow_value is None:
            flow_value = await path_ref("flow_id", "flow")
        if flow_value is None:
            raise _invalid("requirement_operation_invalid", reason="step_requires_flow")
        fields["flow"] = await ref(flow_value, "flow")
        fields["name"] = str(_raw(source, "name", default="") or "")
        fields["description"] = str(_raw(source, "description", default="") or "")
        fields["step_type"] = str(_raw(source, "step_type", default="action") or "action")
        actor_values = _raw(source, "actors", "actor_ids", default=[])
        input_values = _raw(source, "inputs", "input_business_object_ids", default=[])
        output_values = _raw(source, "outputs", "output_business_object_ids", default=[])
        fields["actors"] = await refs(
            actor_values or [], "actor", "invalid_actor_ids"
        )
        fields["inputs"] = await refs(
            input_values or [],
            "business_object",
            "invalid_input_business_object_ids",
        )
        fields["outputs"] = await refs(
            output_values or [],
            "business_object",
            "invalid_output_business_object_ids",
        )
        return fields
    if kind == "flow_transition":
        flow_value = _raw(source, "flow")
        if flow_value is None:
            flow_value = await path_ref("flow_id", "flow")
        if flow_value is None:
            raise _invalid(
                "requirement_operation_invalid", reason="transition_requires_flow"
            )
        fields["flow"] = await ref(flow_value, "flow")
        source_value = _raw(source, "source", "source_step_id")
        target_value = _raw(source, "target", "target_step_id")
        if source_value is None or target_value is None:
            raise _invalid(
                "requirement_operation_invalid",
                reason="transition_requires_source_target",
            )
        fields["source"] = await ref(source_value, "flow_step")
        fields["target"] = await ref(target_value, "flow_step")
        fields["label"] = str(_raw(source, "label", default="") or "")
        fields["condition_text"] = str(_raw(source, "condition_text", default="") or "")
        fields["is_default"] = bool(_raw(source, "is_default", default=False))
        fields["position"] = _raw(source, "position")
        semantic_tags = _raw(source, "semantic_tags", default=[])
        fields["semantic_tags"] = list(semantic_tags or [])
        rule_values = _raw(source, "rule_ids", default=[])
        fields["rule_ids"] = await refs(rule_values or [], "domain_rule")
        fields["origin"] = str(_raw(source, "origin", default="manual") or "manual")
        fields["confirmation_status"] = str(
            _raw(source, "confirmation_status", default="needs_confirmation")
            or "needs_confirmation"
        )
        return fields
    if kind == "domain_rule":
        fields["title"] = str(_raw(source, "title", default="") or "")
        fields["statement"] = str(_raw(source, "statement", default="") or "")
        fields["origin"] = str(_raw(source, "origin", default="manual") or "manual")
        fields["confirmation_status"] = str(
            _raw(source, "confirmation_status", default="needs_confirmation")
            or "needs_confirmation"
        )
        present, value = _first_present(source, ("parent_rule", "parent_rule_id"))
        if present:
            fields["parent_rule"] = await ref(value, "domain_rule")
        return fields
    if kind == "rule_link":
        rule_value = _raw(source, "rule")
        if rule_value is None:
            rule_value = await path_ref("rule_id", "domain_rule")
        if rule_value is None:
            raise _invalid(
                "requirement_operation_invalid", reason="rule_link_requires_rule"
            )
        fields["rule"] = await ref(rule_value, "domain_rule")
        fields["target_kind"] = str(_raw(source, "target_kind", default="") or "")
        fields["target_logical_uuid"] = str(
            _raw(source, "target_logical_uuid", default="") or ""
        )
        fields["link_purpose"] = str(
            _raw(source, "link_purpose", default="applies_to") or "applies_to"
        )
        fields["context_text"] = str(_raw(source, "context_text", default="") or "")
        return fields
    raise _invalid(
        "requirement_operation_invalid", reason="kind_cannot_create", kind=kind
    )


async def _recover_target_from_receipt(
    session,
    *,
    action: str,
    actor_user_id: int | None,
    idempotency_key: str | None,
    project_public_id: str | None,
    branch_public_id: str | None,
    alias: str,
    target_kind: str | None,
) -> dict[str, Any] | None:
    if (
        not idempotency_key
        or actor_user_id is None
        or not project_public_id
        or not branch_public_id
    ):
        return None
    prefix = f"project={project_public_id};branch={branch_public_id};"
    receipts = (
        await session.execute(
            select(OperationReceiptModel)
            .where(
                OperationReceiptModel.operation_id == action,
                OperationReceiptModel.actor_user_id == actor_user_id,
                OperationReceiptModel.idempotency_key == idempotency_key,
                OperationReceiptModel.resource_alias == alias,
                OperationReceiptModel.resource_scope.like(prefix + "%"),
            )
            .order_by(OperationReceiptModel.id.desc())
        )
    ).scalars().all()
    for receipt in receipts:
        for part in receipt.resource_scope.split(";"):
            if not part.startswith("reference="):
                continue
            value = part[len("reference=") :]
            if ":" not in value:
                continue
            kind, logical_uuid = value.split(":", 1)
            if target_kind is None or kind == target_kind:
                return {"kind": kind, "logical_uuid": logical_uuid}
    return None


async def _resolve_http_target(
    session,
    spec: TypedSingleSpec,
    raw_target: Any,
    *,
    project_id: int,
    workspace_id: int,
    project_public_id: str | None,
    branch_public_id: str | None,
    actor_user_id: int | None,
    idempotency_key: str | None,
    numeric_refs: dict[str, tuple[str, int]] | None = None,
) -> tuple[dict[str, Any], Any, str]:
    target_kind = spec.target_kind or spec.kind
    alias = str(raw_target)
    # 数字主键只在本分支内是定位别名；删除后若主键被新对象复用，先按原动作、
    # 原键与原授权范围恢复稳定目标，避免旧键重放误伤新对象。
    recovered = await _recover_target_from_receipt(
        session,
        action=spec.action,
        actor_user_id=actor_user_id,
        idempotency_key=idempotency_key,
        project_public_id=project_public_id,
        branch_public_id=branch_public_id,
        alias=alias,
        target_kind=target_kind,
    )
    if recovered is not None:
        row = await _row_in_workspace(
            session,
            target_kind,
            project_id=project_id,
            workspace_id=workspace_id,
            logical_uuid=recovered["logical_uuid"],
        )
        return recovered, row, alias
    if isinstance(raw_target, Mapping) or (
        isinstance(raw_target, str) and not raw_target.isdigit() and ":" in raw_target
    ):
        ref = await _field_ref(
            session,
            raw_target,
            target_kind,
            mode="http",
            project_id=project_id,
            workspace_id=workspace_id,
            numeric_refs=numeric_refs,
        )
        row = await _row_in_workspace(
            session,
            target_kind,
            project_id=project_id,
            workspace_id=workspace_id,
            logical_uuid=ref["logical_uuid"],
        )
        if row is not None:
            if numeric_refs is not None:
                numeric_refs[_ref_key(target_kind, row.logical_uuid)] = (
                    target_kind,
                    int(row.id),
                )
            return ref, row, str(row.id)
        return ref, None, alias
    try:
        row_id = int(raw_target)
    except (TypeError, ValueError) as error:
        raise _invalid(
            "requirement_operation_invalid", reason="invalid_ref", kind=target_kind
        ) from error
    row = await _row_in_workspace(
        session, target_kind, project_id=project_id, workspace_id=workspace_id, row_id=row_id
    )
    if row is not None:
        ref = {"kind": target_kind, "logical_uuid": row.logical_uuid}
        if numeric_refs is not None:
            numeric_refs[_ref_key(target_kind, row.logical_uuid)] = (
                target_kind,
                int(row.id),
            )
        return ref, row, str(row.id)
    placeholder = _placeholder_ref(target_kind, row_id)
    if numeric_refs is not None:
        numeric_refs[_ref_key(target_kind, placeholder["logical_uuid"])] = (
            target_kind,
            row_id,
        )
    return placeholder, None, alias


async def _resolve_operation_target(
    session,
    spec: TypedSingleSpec,
    raw_ref: Any,
    *,
    project_id: int,
    workspace_id: int,
) -> tuple[dict[str, Any], Any, str]:
    target_kind = spec.target_kind or spec.kind
    ref = _canonical_ref(raw_ref, target_kind)
    row = await _row_in_workspace(
        session,
        ref["kind"],
        project_id=project_id,
        workspace_id=workspace_id,
        logical_uuid=ref["logical_uuid"],
    )
    if row is not None:
        return ref, row, str(row.id)
    return ref, None, _ref_key(ref["kind"], ref["logical_uuid"])


async def build_canonical_single_operation(
    session,
    *,
    action: str,
    inputs: Mapping[str, Any],
    project_id: int,
    workspace_id: int,
    project_public_id: str | None = None,
    branch_public_id: str | None = None,
    idempotency_key: str | None = None,
    actor_user_id: int | None = None,
) -> BuiltSingleOperation:
    spec = TYPED_SINGLE_SPECS.get(action)
    if spec is None:
        raise _invalid(
            "requirement_operation_invalid", reason="unknown_typed_single_action", action=action
        )
    raw_body = inputs.get("body") or {}
    if not isinstance(raw_body, Mapping):
        raw_body = {}
    body = {_snake_key(key): value for key, value in raw_body.items()}
    mode = "operation" if ("op" in body and "kind" in body) else "http"
    path = dict(inputs.get("path") or {})

    if mode == "operation":
        raw_op = str(body.get("op") or "")
        raw_kind = str(body.get("kind") or "")
        if raw_op != spec.op or raw_kind != spec.kind:
            raise _invalid(
                "requirement_operation_invalid",
                reason="operation_not_supported_for_action",
                action=action,
                op=raw_op,
                kind=raw_kind,
            )
        source = body.get("fields") or {}
        if not isinstance(source, Mapping):
            raise _invalid("requirement_operation_invalid", reason="fields_must_be_object")
        source = {_snake_key(key): value for key, value in source.items()}
    else:
        source = dict(body)

    target_ref: dict[str, Any] | None = None
    target_row = None
    alias: str | None = None
    order_refs: list[dict[str, Any]] | None = None
    replace_target_ref: dict[str, Any] | None = None
    replace_targets: list[dict[str, Any]] | None = None
    numeric_refs: dict[str, tuple[str, int]] = {}

    if spec.op in {"update", "delete", "reorder"}:
        if mode == "http":
            raw_target = path.get(spec.target_path_key or "")
            if raw_target is None:
                raise _invalid(
                    "requirement_operation_invalid", reason="ref_required", kind=spec.kind
                )
            target_ref, target_row, alias = await _resolve_http_target(
                session,
                spec,
                raw_target,
                project_id=project_id,
                workspace_id=workspace_id,
                project_public_id=project_public_id,
                branch_public_id=branch_public_id,
                actor_user_id=actor_user_id,
                idempotency_key=idempotency_key,
                numeric_refs=numeric_refs,
            )
        else:
            raw_ref = body.get("ref")
            if raw_ref is None:
                raise _invalid(
                    "requirement_operation_invalid", reason="ref_required", kind=spec.kind
                )
            target_ref, target_row, alias = await _resolve_operation_target(
                session,
                spec,
                raw_ref,
                project_id=project_id,
                workspace_id=workspace_id,
            )
        if spec.op == "reorder":
            raw_order = body.get("order") if mode == "operation" else source.get("step_ids")
            if not isinstance(raw_order, (list, tuple)):
                raise _invalid(
                    "requirement_operation_invalid", reason="order_required"
                )
            order_refs = await _field_refs(
                session,
                raw_order,
                "flow_step",
                mode=mode,
                project_id=project_id,
                workspace_id=workspace_id,
                numeric_refs=numeric_refs,
            )
    elif spec.op == "replace":
        if mode == "operation":
            raw_ref = body.get("ref")
            if raw_ref is None:
                raise _invalid("requirement_operation_invalid", reason="ref_required")
            replace_target_ref = _canonical_ref(raw_ref, None)
            raw_targets = body.get("targets") or []
            if not isinstance(raw_targets, (list, tuple)):
                raise _invalid(
                    "requirement_operation_invalid", reason="targets_required"
                )
            replace_targets = [
                _canonical_ref(item, "domain_rule") for item in raw_targets
            ]
        else:
            target_kind = _raw(source, "target_kind")
            target_uuid = _raw(source, "target_logical_uuid")
            if not target_kind or not target_uuid:
                raise _invalid(
                    "requirement_operation_invalid", reason="ref_identity_required"
                )
            replace_target_ref = {
                "kind": str(target_kind),
                "logical_uuid": str(target_uuid),
            }
            raw_rule_ids = source.get("rule_ids")
            if not isinstance(raw_rule_ids, (list, tuple)):
                raise _invalid(
                    "requirement_operation_invalid", reason="targets_required"
                )
            replace_targets = await _field_refs(
                session,
                raw_rule_ids,
                "domain_rule",
                mode="http",
                project_id=project_id,
                workspace_id=workspace_id,
                numeric_refs=numeric_refs,
            )
        alias = _ref_key(
            str(replace_target_ref["kind"]), str(replace_target_ref["logical_uuid"])
        )

    fields: dict[str, Any] = {}
    if spec.op not in {"reorder", "replace"}:
        fields = await _normalize_fields(
            session,
            spec,
            source,
            mode=mode,
            path=path,
            project_id=project_id,
            workspace_id=workspace_id,
            target_row=target_row,
            numeric_refs=numeric_refs,
        )

    if spec.op in {"create"}:
        operation = {
            "op": "create",
            "kind": spec.kind,
            "client_ref": "input",
            "fields": fields,
        }
    elif spec.op in {"update", "delete"}:
        operation = {
            "op": spec.op,
            "kind": spec.kind,
            "ref": target_ref,
            "fields": fields,
        }
    elif spec.op == "reorder":
        operation = {
            "op": "reorder",
            "kind": spec.kind,
            "ref": target_ref,
            "fields": {},
            "order": order_refs or [],
        }
    else:
        operation = {
            "op": "replace",
            "kind": "rule_associations",
            "ref": replace_target_ref,
            "fields": {},
            "targets": replace_targets or [],
        }
    normalized = normalize_requirement_operations([operation])[0]
    resources = _collect_identities(normalized)
    return BuiltSingleOperation(
        action=action,
        payload=normalized,
        resources=resources,
        alias=alias,
        numeric_refs=numeric_refs,
    )


async def resolve_typed_single_target(
    session,
    action: str,
    actor_user_id: int,
    inputs: Mapping[str, Any],
):
    """Resolve and authorize one typed single action before receipt replay."""
    from backend.application.actions import ActionTarget

    spec = TYPED_SINGLE_SPECS[action]
    path = dict(inputs.get("path") or {})
    query = dict(inputs.get("query") or {})
    project_public_id = str(path.get("project_id"))
    branch_ref = query.get("branch")
    idempotency_key = inputs.get("idempotency_key")
    await load_principal(session, actor_user_id)
    access = await require_project_role(
        session, project_public_id, actor_user_id, ["editor"]
    )
    project_id = access.project.id
    branch = await resolve_branch_access(
        session,
        project_id,
        branch_ref,
        actor_user_id,
        require_write=True,
        read_only_detail=READ_WRITE_DENIED,
    )
    canonical = await build_canonical_single_operation(
        session,
        action=action,
        inputs=inputs,
        project_id=project_id,
        workspace_id=branch.workspace.id,
        project_public_id=project_public_id,
        branch_public_id=branch.branch.public_id,
        idempotency_key=idempotency_key,
        actor_user_id=actor_user_id,
    )
    inputs["payload"] = canonical.payload
    return ActionTarget(
        project_public_id=project_public_id,
        payload=canonical.payload,
        branch_public_id=branch.branch.public_id,
        branch_ref=branch.branch.name,
        workspace_id=branch.workspace.id,
        project_db_id=project_id,
        identity_alias=canonical.alias,
        branch_exists=True,
        actor_role=access.member_role,
        resources=canonical.resources,
    )


async def _read_ref(
    session, project_id: int, workspace_id: int, revision: int | None = None
):
    branch_public_id = await session.scalar(
        select(RequirementBranchModel.public_id)
        .join(
            BranchWorkspaceModel,
            BranchWorkspaceModel.branch_id == RequirementBranchModel.id,
        )
        .where(BranchWorkspaceModel.id == workspace_id)
    )
    from backend.api.modules.version_control.public import resolve_state

    _state, read_ref = await session.run_sync(
        lambda db: resolve_state(
            db, project_id, f"workspace:{branch_public_id}"
        )
    )
    payload = read_ref.model_dump(mode="json")
    if revision is not None:
        payload["model_revision"] = revision
    return payload


def _serialize_link(link: Any) -> RuleLinkResponse:
    return RuleLinkResponse(
        id=link.id,
        logical_uuid=link.logical_uuid,
        project_id=link.project_id,
        workspace_id=link.workspace_id,
        rule_id=link.rule_id,
        target_kind=link.target_kind,
        target_logical_uuid=link.target_logical_uuid,
        link_purpose=link.link_purpose,
        context_text=link.context_text,
        created_at=link.created_at,
        updated_at=link.updated_at,
    )


def _serialize_rule(rule: Any) -> DomainRuleResponse:
    return DomainRuleResponse(
        id=rule.id,
        logical_uuid=rule.logical_uuid,
        project_id=rule.project_id,
        workspace_id=rule.workspace_id,
        parent_rule_id=rule.parent_rule_id,
        title=rule.title,
        statement=rule.statement,
        origin=rule.origin,
        confirmation_status=rule.confirmation_status,
        links=[_serialize_link(link) for link in (rule.links or [])],
        child_rule_ids=[child.id for child in (rule.child_rules or [])],
        created_at=rule.created_at,
        updated_at=rule.updated_at,
    )


def _base_fields(spec: TypedSingleSpec, outcome: Any) -> dict[str, Any]:
    primary = outcome.primary
    if spec.public_mode == "empty":
        return {}
    if spec.public_mode == "message":
        if primary is None:
            raise _not_found(spec.target_kind or spec.kind, "")
        return {"message": spec.message}
    if spec.public_mode == "status_ok":
        return {"status": "ok"}
    if primary is None:
        raise _not_found(spec.target_kind or spec.kind, "")
    if spec.public_mode == "rule":
        return _serialize_rule(primary).model_dump(mode="json", by_alias=True)
    if spec.public_mode == "link":
        return _serialize_link(primary).model_dump(mode="json", by_alias=True)
    if hasattr(primary, "model_dump"):
        return primary.model_dump(mode="json", by_alias=True)
    if isinstance(primary, Mapping):
        return dict(primary)
    raise ApplicationError(
        "requirement_operation_invalid",
        500,
        detail={"code": "requirement_operation_invalid", "reason": "unexpected_primary"},
    )


def _execution_operation(
    payload: Mapping[str, Any], numeric_refs: Mapping[str, tuple[str, int]]
) -> dict[str, Any]:
    """HTTP execution keeps the legacy physical reference form for domain errors.

    The canonical payload above uses stable refs for action identity and receipts.
    When an HTTP request used a numeric row key, execution passes that row id to
    the same A04 runner so the existing domain service produces its original
    status/detail (including foreign or missing references).
    """

    def convert(value: Any) -> Any:
        if isinstance(value, Mapping):
            kind = value.get("kind")
            logical_uuid = value.get("logical_uuid")
            if kind and logical_uuid:
                key = _ref_key(str(kind), str(logical_uuid))
                if key in numeric_refs:
                    ref_kind, row_id = numeric_refs[key]
                    return RequirementRef(
                        kind=ref_kind,
                        logical_uuid=(
                            None
                            if str(logical_uuid).startswith("__missing__:")
                            else str(logical_uuid)
                        ),
                        row_id=row_id,
                    )
            return {key: convert(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [convert(item) for item in value]
        return value

    return convert(payload)


async def execute_typed_single_operation(
    session,
    *,
    action: str,
    project_id: int,
    workspace_id: int,
    body: Mapping[str, Any],
    path: Mapping[str, Any] | None = None,
    actor_user_id: int | None = None,
    project_public_id: str | None = None,
    branch_ref: str | None = None,
    idempotency_key: str | None = None,
    result_client_ref: str | None = None,
) -> dict[str, Any]:
    spec = TYPED_SINGLE_SPECS[action]
    inputs = {
        "path": {**(path or {}), "project_id": project_public_id or project_id},
        "query": {"branch": branch_ref},
        "body": body,
        "idempotency_key": idempotency_key,
        "actor_user_id": actor_user_id,
    }
    is_operation = (
        isinstance(body, Mapping) and "op" in body and "kind" in body
    )
    canonical = await build_canonical_single_operation(
        session,
        action=action,
        inputs=inputs,
        project_id=project_id,
        workspace_id=workspace_id,
        project_public_id=project_public_id,
        branch_public_id=None,
        idempotency_key=idempotency_key,
        actor_user_id=actor_user_id,
    )
    operation = dict(canonical.payload)
    if not is_operation and canonical.numeric_refs:
        operation = _execution_operation(operation, canonical.numeric_refs)
    raw_target_ref = canonical.payload.get("ref")
    missing_target = (
        isinstance(raw_target_ref, Mapping)
        and str(raw_target_ref.get("logical_uuid", "")).startswith("__missing__:")
    )
    if (
        not is_operation
        and missing_target
        and spec.parent_kind
        and spec.parent_path_key
        and spec.kind
        in {
            "acceptance_criterion",
            "business_object_attribute",
            "flow_step",
            "flow_transition",
        }
    ):
        raw_parent = (path or {}).get(spec.parent_path_key)
        if raw_parent is not None:
            field_name = {
                "acceptance_criterion": "scenario",
                "business_object_attribute": "business_object",
                "flow_step": "flow",
                "flow_transition": "flow",
            }[spec.kind]
            operation.setdefault("fields", {})[field_name] = RequirementRef(
                kind=spec.parent_kind,
                logical_uuid=None,
                row_id=int(raw_parent),
            )
    if spec.op == "create":
        operation["client_ref"] = result_client_ref or "input"
    else:
        operation.pop("client_ref", None)
    outcome = await apply_requirement_operations(
        session,
        project_id=project_id,
        workspace_id=workspace_id,
        operations=[operation],
        actor=(
            ActorContext.user(actor_user_id) if actor_user_id is not None else None
        ),
    )
    base = _base_fields(spec, outcome)
    payload = outcome.payload()
    links = payload.pop("links", [])
    operation = session.info.get("operation")
    http_unkeyed = (
        operation is not None
        and str(getattr(operation, "path", "")).startswith("/api/")
        and not getattr(operation, "idempotency_key", None)
    )
    if http_unkeyed:
        return base
    read_ref = await _read_ref(
        session, project_id, workspace_id, revision=payload.get("model_revision")
    )
    if spec.public_mode == "empty":
        return {
            "refs": payload.get("refs", {}),
            "affected": payload.get("affected", []),
            "link_effects": links,
            "read_scope": payload.get("read_scope", []),
            "model_revision": payload.get("model_revision"),
            "read_ref": read_ref,
        }
    return {
        **base,
        "refs": payload.get("refs", {}),
        "affected": payload.get("affected", []),
        "link_effects": links,
        "read_scope": payload.get("read_scope", []),
        "model_revision": payload.get("model_revision"),
        "read_ref": read_ref,
    }
