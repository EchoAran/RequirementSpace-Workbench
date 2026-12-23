from __future__ import annotations

import hashlib
import json

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.base_schema import CamelModel
from backend.api.dependencies.auth import get_current_user
from backend.api.dependencies.llm import llm_context_manager
from backend.api.modules.project_lifecycle.schemas.capabilities import (
    InlineAcceptanceCriteriaRequest,
    InlineGenerationNode,
    InlineScenarioNode,
)
from backend.database.database import get_session
from backend.database.model import UserModel

router = APIRouter(prefix="/api/capabilities", tags=["capabilities"])


class InlineEntity(BaseModel):
    model_config = {"extra": "allow"}

    logical_uuid: str = Field(min_length=1)

    @field_validator("logical_uuid")
    @classmethod
    def _non_blank_uuid(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("logical_uuid must not be blank")
        return value.strip()


class InlineState(BaseModel):
    model_config = {"extra": "forbid"}

    schema_version: str | None = None
    actors: list[InlineEntity] = Field(default_factory=list)
    features: list[InlineEntity] = Field(default_factory=list)
    feature_relations: list[InlineEntity] = Field(default_factory=list)
    scenarios: list[InlineEntity] = Field(default_factory=list)
    business_objects: list[InlineEntity] = Field(default_factory=list)
    flows: list[InlineEntity] = Field(default_factory=list)
    scopes: list[InlineEntity] = Field(default_factory=list)
    domain_rules: list[InlineEntity] = Field(default_factory=list)
    rule_links: list[InlineEntity] = Field(default_factory=list)
    project_metadata: dict = Field(default_factory=dict)


class InlineSemanticCompareRequest(BaseModel):
    left: InlineState = Field(description="First normalized structured input")
    right: InlineState = Field(description="Second normalized structured input")


class InlineCapabilityResponse(BaseModel):
    capability_id: str
    schema_version: str = "a07.inline-capability.v1"
    input_hash: str
    result: dict


def _validate_inline_state(state: dict, side: str) -> None:
    from fastapi import HTTPException

    def valid_uuid(value) -> bool:
        return isinstance(value, str) and bool(value.strip())

    def fail(path: str, reason: str = "invalid_inline_state") -> None:
        raise HTTPException(
            status_code=422,
            detail={"message": reason, "side": side, "path": path},
        )

    def require_ref(value, path: str, optional: bool = False) -> str | None:
        if value is None and optional:
            return None
        if not valid_uuid(value):
            fail(path, "invalid_inline_reference")
        return value.strip()

    def require_ref_list(value, path: str) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list):
            fail(path, "invalid_inline_collection")
        result = []
        for item in value:
            if not valid_uuid(item):
                fail(path, "invalid_inline_reference")
            result.append(item.strip())
        return result

    def require_entities(collection: str, path: str) -> list[dict]:
        value = state.get(collection, [])
        if not isinstance(value, list):
            fail(path, "invalid_inline_collection")
        seen: set[str] = set()
        for index, entity in enumerate(value):
            if not isinstance(entity, dict):
                fail(f"{path}[{index}]", "invalid_inline_entity")
            uuid = entity.get("logical_uuid")
            if not valid_uuid(uuid):
                fail(f"{path}[{index}].logical_uuid", "missing_logical_uuid")
            uuid = uuid.strip()
            if uuid in seen:
                fail(f"{path}[{index}].logical_uuid", "duplicate_logical_uuid")
            seen.add(uuid)
        return value

    actors = {
        entity["logical_uuid"].strip()
        for entity in require_entities("actors", "actors")
    }
    feature_entities = require_entities("features", "features")
    features = {entity["logical_uuid"].strip() for entity in feature_entities}
    object_ids = {
        entity["logical_uuid"].strip()
        for entity in require_entities("business_objects", "business_objects")
    }
    require_entities("feature_relations", "feature_relations")
    require_entities("scenarios", "scenarios")
    object_entities = require_entities("business_objects", "business_objects")
    flow_entities = require_entities("flows", "flows")
    require_entities("scopes", "scopes")
    require_entities("domain_rules", "domain_rules")
    require_entities("rule_links", "rule_links")

    for index, feature in enumerate(feature_entities):
        for field in ("scenarios", "children"):
            nested = feature.get(field, [])
            if not isinstance(nested, list):
                fail(f"features[{index}].{field}", "invalid_inline_collection")
        actor_refs = feature.get("actor_logical_uuids", [])
        if not isinstance(actor_refs, list):
            fail(f"features[{index}].actor_logical_uuids", "invalid_inline_collection")
        for actor_ref in actor_refs:
            if not valid_uuid(actor_ref):
                fail(
                    f"features[{index}].actor_logical_uuids",
                    "invalid_inline_reference",
                )
            if actor_ref.strip() not in actors:
                fail(
                    f"features[{index}].actor_logical_uuids",
                    "unresolved_inline_reference",
                )
        for child_ref in feature.get("children", []):
            child_uuid = require_ref(child_ref, f"features[{index}].children")
            if child_uuid not in features:
                fail(f"features[{index}].children", "unresolved_inline_reference")
        parent_ref = require_ref(
            feature.get("parent_logical_uuid"),
            f"features[{index}].parent_logical_uuid",
            optional=True,
        )
        if parent_ref is not None and parent_ref not in features:
            fail(
                f"features[{index}].parent_logical_uuid",
                "unresolved_inline_reference",
            )
        for scenario_index, scenario in enumerate(feature.get("scenarios", [])):
            if not isinstance(scenario, dict):
                fail(
                    f"features[{index}].scenarios[{scenario_index}]",
                    "invalid_inline_entity",
                )
            if not valid_uuid(scenario.get("logical_uuid")):
                fail(
                    f"features[{index}].scenarios[{scenario_index}].logical_uuid",
                    "missing_logical_uuid",
                )
            if scenario["logical_uuid"].strip() in {
                item.get("logical_uuid", "").strip()
                for item in feature.get("scenarios", [])[:scenario_index]
                if isinstance(item, dict)
            }:
                fail(
                    f"features[{index}].scenarios[{scenario_index}].logical_uuid",
                    "duplicate_logical_uuid",
                )
            feature_ref = require_ref(
                scenario.get("feature_logical_uuid"),
                f"features[{index}].scenarios[{scenario_index}].feature_logical_uuid",
                optional=True,
            )
            actor_ref = require_ref(
                scenario.get("actor_logical_uuid"),
                f"features[{index}].scenarios[{scenario_index}].actor_logical_uuid",
                optional=True,
            )
            if feature_ref is not None and feature_ref not in features:
                fail(
                    f"features[{index}].scenarios[{scenario_index}].feature_logical_uuid",
                    "unresolved_inline_reference",
                )
            if actor_ref is not None and actor_ref not in actors:
                fail(
                    f"features[{index}].scenarios[{scenario_index}].actor_logical_uuid",
                    "unresolved_inline_reference",
                )
            criteria = scenario.get("acceptance_criteria", [])
            if not isinstance(criteria, list):
                fail(
                    f"features[{index}].scenarios[{scenario_index}].acceptance_criteria",
                    "invalid_inline_collection",
                )
            for criterion_index, criterion in enumerate(criteria):
                if not isinstance(criterion, dict) or not valid_uuid(
                    criterion.get("logical_uuid")
                ):
                    fail(
                        f"features[{index}].scenarios[{scenario_index}]."
                        f"acceptance_criteria[{criterion_index}]",
                        "missing_logical_uuid",
                    )
    for index, obj in enumerate(object_entities):
        attributes = obj.get("attributes", [])
        if not isinstance(attributes, list):
            fail(f"business_objects[{index}].attributes", "invalid_inline_collection")
        for attribute_index, attribute in enumerate(attributes):
            if not isinstance(attribute, dict) or not valid_uuid(
                attribute.get("logical_uuid")
            ):
                fail(
                    f"business_objects[{index}].attributes[{attribute_index}]",
                    "missing_logical_uuid",
                )
    for index, flow in enumerate(flow_entities):
        steps = flow.get("steps", [])
        transitions = flow.get("transitions", [])
        if not isinstance(steps, list):
            fail(f"flows[{index}].steps", "invalid_inline_collection")
        if not isinstance(transitions, list):
            fail(f"flows[{index}].transitions", "invalid_inline_collection")
        flow_step_ids: set[str] = set()
        for step_index, step in enumerate(steps):
            if not isinstance(step, dict) or not valid_uuid(step.get("logical_uuid")):
                fail(f"flows[{index}].steps[{step_index}]", "missing_logical_uuid")
            step_uuid = step["logical_uuid"].strip()
            if step_uuid in flow_step_ids:
                fail(f"flows[{index}].steps[{step_index}].logical_uuid", "duplicate_logical_uuid")
            flow_step_ids.add(step_uuid)
            for actor_ref in require_ref_list(
                step.get("actor_logical_uuids", []),
                f"flows[{index}].steps[{step_index}].actor_logical_uuids",
            ):
                if actor_ref not in actors:
                    fail(f"flows[{index}].steps[{step_index}].actor_logical_uuids", "unresolved_inline_reference")
            for field in (
                "input_business_object_logical_uuids",
                "output_business_object_logical_uuids",
            ):
                for object_ref in require_ref_list(
                    step.get(field, []),
                    f"flows[{index}].steps[{step_index}].{field}",
                ):
                    if object_ref not in object_ids:
                        fail(
                            f"flows[{index}].steps[{step_index}].{field}",
                            "unresolved_inline_reference",
                        )
        transition_ids: set[str] = set()
        for transition_index, transition in enumerate(transitions):
            if not isinstance(transition, dict) or not valid_uuid(
                transition.get("logical_uuid")
            ):
                fail(
                    f"flows[{index}].transitions[{transition_index}]",
                    "missing_logical_uuid",
                )
            transition_uuid = transition["logical_uuid"].strip()
            if transition_uuid in transition_ids:
                fail(
                    f"flows[{index}].transitions[{transition_index}].logical_uuid",
                    "duplicate_logical_uuid",
                )
            transition_ids.add(transition_uuid)
            for field in ("source_step_logical_uuid", "target_step_logical_uuid"):
                ref = transition.get(field)
                if not valid_uuid(ref):
                    fail(
                        f"flows[{index}].transitions[{transition_index}].{field}",
                        "missing_inline_reference",
                    )
                if ref.strip() not in flow_step_ids:
                    fail(
                        f"flows[{index}].transitions[{transition_index}].{field}",
                        "unresolved_inline_reference",
                    )
    for index, flow in enumerate(flow_entities):
        flow_feature_refs = require_ref_list(
            flow.get("feature_logical_uuids", []),
            f"flows[{index}].feature_logical_uuids",
        )
        for feature_ref in flow_feature_refs:
            if feature_ref not in features:
                fail(
                    f"flows[{index}].feature_logical_uuids",
                    "unresolved_inline_reference",
                )
    scenario_ids: set[str] = set()
    for index, scenario in enumerate(state.get("scenarios", [])):
        scenario_uuid = scenario.get("logical_uuid")
        if not valid_uuid(scenario_uuid):
            fail(f"scenarios[{index}].logical_uuid", "missing_logical_uuid")
        if scenario_uuid.strip() in scenario_ids:
            fail(f"scenarios[{index}].logical_uuid", "duplicate_logical_uuid")
        scenario_ids.add(scenario_uuid.strip())
        feature_ref = require_ref(
            scenario.get("feature_logical_uuid"),
            f"scenarios[{index}].feature_logical_uuid",
            optional=True,
        )
        actor_ref = require_ref(
            scenario.get("actor_logical_uuid"),
            f"scenarios[{index}].actor_logical_uuid",
            optional=True,
        )
        if feature_ref is not None and feature_ref not in features:
            fail(f"scenarios[{index}].feature_logical_uuid", "unresolved_inline_reference")
        if actor_ref is not None and actor_ref not in actors:
            fail(f"scenarios[{index}].actor_logical_uuid", "unresolved_inline_reference")
        criteria = scenario.get("acceptance_criteria", [])
        if not isinstance(criteria, list):
            fail(f"scenarios[{index}].acceptance_criteria", "invalid_inline_collection")
        criterion_ids: set[str] = set()
        for criterion_index, criterion in enumerate(criteria):
            if not isinstance(criterion, dict) or not valid_uuid(
                criterion.get("logical_uuid")
            ):
                fail(
                    f"scenarios[{index}].acceptance_criteria[{criterion_index}]",
                    "missing_logical_uuid",
                )
            criterion_uuid = criterion["logical_uuid"].strip()
            if criterion_uuid in criterion_ids:
                fail(
                    f"scenarios[{index}].acceptance_criteria[{criterion_index}]",
                    "duplicate_logical_uuid",
                )
            criterion_ids.add(criterion_uuid)
    for index, relation in enumerate(state.get("feature_relations", [])):
        parent = require_ref(
            relation.get("parent_feature_logical_uuid"),
            f"feature_relations[{index}].parent_feature_logical_uuid",
        )
        child = require_ref(
            relation.get("child_feature_logical_uuid"),
            f"feature_relations[{index}].child_feature_logical_uuid",
        )
        if parent not in features:
            fail(
                f"feature_relations[{index}].parent_feature_logical_uuid",
                "unresolved_inline_reference",
            )
        if child not in features:
            fail(
                f"feature_relations[{index}].child_feature_logical_uuid",
                "unresolved_inline_reference",
            )
    rule_ids = {
        rule["logical_uuid"].strip()
        for rule in state.get("domain_rules", [])
        if isinstance(rule, dict) and valid_uuid(rule.get("logical_uuid"))
    }
    for index, rule in enumerate(state.get("domain_rules", [])):
        parent_ref = require_ref(
            rule.get("parent_rule_logical_uuid"),
            f"domain_rules[{index}].parent_rule_logical_uuid",
            optional=True,
        )
        if parent_ref is not None and parent_ref not in rule_ids:
            fail(
                f"domain_rules[{index}].parent_rule_logical_uuid",
                "unresolved_inline_reference",
            )
    target_ids = features | actors | object_ids
    scenario_ids = {
        scenario["logical_uuid"].strip()
        for scenario in state.get("scenarios", [])
        if isinstance(scenario, dict) and valid_uuid(scenario.get("logical_uuid"))
    }
    criterion_ids_all: set[str] = set()
    for scenario in state.get("scenarios", []):
        for criterion in scenario.get("acceptance_criteria", []) if isinstance(scenario, dict) else []:
            if isinstance(criterion, dict) and valid_uuid(criterion.get("logical_uuid")):
                criterion_ids_all.add(criterion["logical_uuid"].strip())
    for feature in feature_entities:
        for scenario in feature.get("scenarios", []):
            if not isinstance(scenario, dict) or not valid_uuid(scenario.get("logical_uuid")):
                continue
            scenario_ids.add(scenario["logical_uuid"].strip())
            for criterion in scenario.get("acceptance_criteria", []):
                if isinstance(criterion, dict) and valid_uuid(criterion.get("logical_uuid")):
                    criterion_ids_all.add(criterion["logical_uuid"].strip())
    for flow in flow_entities:
        target_ids.add(flow["logical_uuid"].strip())
        for step in flow.get("steps", []):
            target_ids.add(step["logical_uuid"].strip())
        for transition in flow.get("transitions", []):
            target_ids.add(transition["logical_uuid"].strip())
    target_ids |= scenario_ids | criterion_ids_all
    for index, scope in enumerate(state.get("scopes", [])):
        path = f"scopes[{index}].feature_logical_uuid"
        scope_feature = require_ref(
            scope.get("feature_logical_uuid"), path, optional=True
        )
        if scope_feature is not None and scope_feature not in features:
            fail(path, "unresolved_inline_reference")
    kind_sets = {
        "feature": features,
        "actor": actors,
        "business_object": object_ids,
        "scenario": scenario_ids,
        "acceptance_criterion": criterion_ids_all,
        "flow": {flow["logical_uuid"].strip() for flow in flow_entities},
        "flow_step": {
            step["logical_uuid"].strip()
            for flow in flow_entities
            for step in flow.get("steps", [])
        },
        "flow_transition": {
            transition["logical_uuid"].strip()
            for flow in flow_entities
            for transition in flow.get("transitions", [])
        },
    }
    for index, link in enumerate(state.get("rule_links", [])):
        rule_ref = require_ref(
            link.get("rule_logical_uuid"),
            f"rule_links[{index}].rule_logical_uuid",
        )
        if rule_ref not in rule_ids:
            fail(
                f"rule_links[{index}].rule_logical_uuid",
                "unresolved_inline_reference",
            )
        target_kind = link.get("target_kind")
        if not isinstance(target_kind, str) or target_kind not in kind_sets:
            fail(
                f"rule_links[{index}].target_kind",
                "invalid_inline_reference",
            )
        target_ref = require_ref(
            link.get("target_logical_uuid"),
            f"rule_links[{index}].target_logical_uuid",
        )
        if target_ref not in kind_sets[target_kind]:
            fail(
                f"rule_links[{index}].target_logical_uuid",
                "unresolved_inline_reference",
            )


def _flatten(value, prefix=""):
    result = {}
    if isinstance(value, dict):
        for key, child in value.items():
            child_prefix = f"{prefix}.{key}" if prefix else str(key)
            result.update(_flatten(child, child_prefix))
    elif isinstance(value, list):
        result[prefix] = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    else:
        result[prefix] = value
    return result


@router.post("/semantic-compare", response_model=InlineCapabilityResponse)
async def inline_semantic_compare(
    payload: InlineSemanticCompareRequest,
    user: UserModel = Depends(get_current_user),
):
    """Pure comparison of two caller-provided states; creates no project/commit/candidate."""
    left_data = payload.left.model_dump(exclude_none=True)
    right_data = payload.right.model_dump(exclude_none=True)
    _validate_inline_state(left_data, "left")
    _validate_inline_state(right_data, "right")
    from backend.api.modules.version_control.public import (
        compute_semantic_diff,
    )

    COLLECTION_KEYS = [
        "actors",
        "features",
        "feature_relations",
        "scenarios",
        "business_objects",
        "flows",
        "scopes",
        "domain_rules",
        "rule_links",
    ]

    canonical = json.dumps(
        {"left": left_data, "right": right_data},
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    ).encode("utf-8")
    diff = compute_semantic_diff(left_data, right_data)
    collection_by_entity = {
        "actor": "actors",
        "feature": "features",
        "feature_relation": "feature_relations",
        "scenario": "scenarios",
        "business_object": "business_objects",
        "flow": "flows",
        "scope": "scopes",
        "domain_rule": "domain_rules",
        "rule_link": "rule_links",
    }
    changed = sorted(
        {
            collection_by_entity.get(entry["entity_type"], entry["entity_type"])
            for entry in diff["entries"]
            if entry["entity_type"] in collection_by_entity
        }
    )
    return InlineCapabilityResponse(
        capability_id="semantic_compare",
        input_hash=hashlib.sha256(canonical).hexdigest(),
        result={
            "changed": changed,
            "summary": diff["summary"],
            "entries": diff["entries"],
            "equal": not diff["entries"],
            "supportedCollections": list(COLLECTION_KEYS),
        },
    )


@router.post(
    "/generate/acceptance-criteria",
    response_model=InlineCapabilityResponse,
)
async def inline_generate_acceptance_criteria(
    payload: InlineAcceptanceCriteriaRequest,
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """结构化场景直接生成验收建议；不要求项目，也不写项目/候选/草稿表。"""
    from backend.api.modules.requirements_core.public import (
        generate_inline_acceptance_criteria,
    )

    canonical = json.dumps(
        payload.model_dump(exclude_none=True),
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    ).encode("utf-8")
    async with llm_context_manager(user, session, project_id=None):
        try:
            criteria = await generate_inline_acceptance_criteria(
                scenario_name=payload.scenario.name,
                scenario_content=payload.scenario.content,
                actor_name=payload.actor.name if payload.actor else "",
                actor_description=payload.actor.description if payload.actor else "",
                feature_name=payload.feature.name if payload.feature else "",
                feature_description=(
                    payload.feature.description if payload.feature else ""
                ),
                user_requirements=payload.user_requirements,
                user_feedback=payload.user_feedback,
            )
        except ValueError as error:
            raise HTTPException(status_code=502, detail=str(error)) from error
    return InlineCapabilityResponse(
        capability_id="acceptance_criteria_generation",
        schema_version="a08.inline-generation.v1",
        input_hash=hashlib.sha256(canonical).hexdigest(),
        result={
            "scenario": {
                "name": payload.scenario.name,
                "content": payload.scenario.content,
            },
            "actor": payload.actor.name if payload.actor else None,
            "feature": payload.feature.name if payload.feature else None,
            "acceptance_criteria": criteria,
        },
    )


@router.post("/export/json", response_model=InlineCapabilityResponse)
async def inline_export_json(
    payload: dict,
    user: UserModel = Depends(get_current_user),
):
    """Serialize caller-provided structured input without creating a project or version."""
    if not payload:
        raise HTTPException(status_code=422, detail="inline_input_required")
    canonical = json.dumps(
        payload, sort_keys=True, ensure_ascii=False, default=str
    ).encode("utf-8")
    return InlineCapabilityResponse(
        capability_id="export_json",
        input_hash=hashlib.sha256(canonical).hexdigest(),
        result={"mediaType": "application/json", "data": payload},
    )
