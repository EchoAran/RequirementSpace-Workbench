"""A06 confirmation metadata projected onto immutable commits and merge inheritance.

The A05 fingerprint remains the authority for ``content_hash``.  Commit metadata also
carries a canonical hash of the logical entity subtree so a three-way merge can check,
without opening an async A05 session, whether an inherited confirmation still matches
the final merged state.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from backend.database.model import (
    ActorModel,
    BusinessObjectAttributeModel,
    BusinessObjectModel,
    ChoiceGroupModel,
    ChoiceModel,
    CollaborationTaskModel,
    ConfirmationBindingModel,
    FeatureModel,
    FlowModel,
    FlowStepModel,
    ScenarioAcceptanceCriterionModel,
    ScenarioModel,
    ScopeModel,
)

METADATA_FORMAT = "a06.confirmation.v1"


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _hash(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _without_status(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _without_status(item)
            for key, item in value.items()
            if key != "confirmation_status"
        }
    if isinstance(value, list):
        return [_without_status(item) for item in value]
    return value


def _scenario_context(scenario: dict[str, Any]) -> dict[str, Any]:
    return {
        "logical_uuid": scenario.get("logical_uuid"),
        "name": scenario.get("name", ""),
        "content": scenario.get("content", ""),
        "feature_logical_uuid": scenario.get("feature_logical_uuid"),
        "actor_logical_uuid": scenario.get("actor_logical_uuid"),
    }


def _flow_context(flow: dict[str, Any]) -> dict[str, Any]:
    return {
        "logical_uuid": flow.get("logical_uuid"),
        "name": flow.get("name", ""),
        "description": flow.get("description", ""),
    }


def _actor_object(actors: dict[str, dict], logical_uuid: str | None) -> dict | None:
    actor = actors.get(logical_uuid) if logical_uuid else None
    if actor is None:
        return None
    return {
        "logical_uuid": actor.get("logical_uuid"),
        "name": actor.get("name", ""),
        "description": actor.get("description", ""),
    }


def _feature_identity(features: dict[str, dict], logical_uuid: str | None) -> dict | None:
    feature = features.get(logical_uuid) if logical_uuid else None
    if feature is None:
        return None
    return {
        "logical_uuid": feature.get("logical_uuid"),
        "name": feature.get("name", ""),
        "description": feature.get("description", ""),
    }


def _feature_object(
    feature: dict,
    features: dict[str, dict],
    actors: dict[str, dict],
    parent_by_child: dict[str, str],
) -> dict:
    parent = features.get(parent_by_child.get(feature["logical_uuid"]))
    actor_rows = [
        _actor_object(actors, actor_uuid)
        for actor_uuid in feature.get("actor_logical_uuids", [])
    ]
    return {
        "name": feature.get("name", ""),
        "description": feature.get("description", ""),
        "parent": (
            {
                "logical_uuid": parent.get("logical_uuid"),
                "name": parent.get("name", ""),
                "description": parent.get("description", ""),
            }
            if parent is not None
            else None
        ),
        "actors": sorted(
            [row for row in actor_rows if row is not None],
            key=lambda item: item["logical_uuid"],
        ),
    }


def _business_object_object(obj: dict) -> dict:
    return {
        "logical_uuid": obj.get("logical_uuid"),
        "name": obj.get("name", ""),
        "description": obj.get("description", ""),
        "attributes": [
            {
                "name": attribute.get("name", ""),
                "description": attribute.get("description", ""),
                "data_type": attribute.get("data_type", ""),
                "example": attribute.get("example", ""),
            }
            for attribute in sorted(
                obj.get("attributes", []), key=lambda item: item.get("name", "")
            )
        ],
    }


def _rule_projection(
    rule: dict | None,
    purpose: str,
    context: str,
) -> dict:
    if rule is None:
        return {
            "logical_uuid": None,
            "title": "",
            "statement": "",
            "purpose": purpose,
            "context": context or "",
        }
    return {
        "logical_uuid": rule.get("logical_uuid"),
        "title": rule.get("title", ""),
        "statement": rule.get("statement", ""),
        "purpose": purpose,
        "context": context or "",
    }


def _state_rules(
    state: dict[str, Any],
    kind: str,
    logical_uuid: str,
) -> list[dict]:
    rules = {
        rule["logical_uuid"]: rule
        for rule in state.get("domain_rules", [])
        if rule.get("logical_uuid")
    }
    rows = [
        (link, rules.get(link.get("rule_logical_uuid")))
        for link in state.get("rule_links", [])
        if link.get("target_kind") == kind
        and link.get("target_logical_uuid") == logical_uuid
    ]
    rows.sort(
        key=lambda item: (
            (item[1] or {}).get("logical_uuid") or "",
            item[0].get("link_purpose", ""),
        )
    )
    return [
        _rule_projection(
            rule,
            link.get("link_purpose", ""),
            link.get("context_text", ""),
        )
        for link, rule in rows
    ]


def state_entity_index(state: dict[str, Any] | None) -> dict[tuple[str, str], str]:
    """A05-equivalent canonical projection keyed by (kind, logical_uuid)."""
    index: dict[tuple[str, str], str] = {}
    if not state:
        return index
    actors = {
        actor["logical_uuid"]: actor for actor in state.get("actors", [])
    }
    features = {
        feature["logical_uuid"]: feature
        for feature in state.get("features", [])
    }
    parent_by_child = {
        relation["child_feature_logical_uuid"]: relation["parent_feature_logical_uuid"]
        for relation in state.get("feature_relations", [])
    }
    business_objects = {
        obj["logical_uuid"]: obj for obj in state.get("business_objects", [])
    }
    flows = {flow["logical_uuid"]: flow for flow in state.get("flows", [])}

    for actor in actors.values():
        index[("actor", actor["logical_uuid"])] = _hash(
            {"name": actor.get("name", ""), "description": actor.get("description", "")}
        )
    for feature in features.values():
        index[("feature", feature["logical_uuid"])] = _hash(
            _feature_object(feature, features, actors, parent_by_child)
        )
    for scope in state.get("scopes", []):
        index[("scope", scope["logical_uuid"])] = _hash(
            {
                "feature": _feature_identity(
                    features, scope.get("feature_logical_uuid")
                ),
                "positive_summary": scope.get("positive_summary") or "",
                "negative_summary": scope.get("negative_summary") or "",
                "positive_picture": scope.get("positive_picture"),
                "negative_picture": scope.get("negative_picture"),
                "kano_category": scope.get("kano_category") or "",
                "kano_category_name": scope.get("kano_category_name") or "",
                "status": scope.get("status") or "",
                "reason": scope.get("reason") or "",
            }
        )
    for scenario in state.get("scenarios", []):
        feature = _feature_identity(features, scenario.get("feature_logical_uuid"))
        actor = _actor_object(actors, scenario.get("actor_logical_uuid"))
        criteria = sorted(
            scenario.get("acceptance_criteria", []),
            key=lambda item: (item.get("position", 0), item.get("logical_uuid", "")),
        )
        scenario_projection = {
            "name": scenario.get("name", ""),
            "content": scenario.get("content", ""),
            "feature": feature,
            "actor": actor,
            "acceptance_criteria": [
                {"content": item.get("content", ""), "position": item.get("position", 0)}
                for item in criteria
            ],
        }
        index[("scenario", scenario["logical_uuid"])] = _hash(scenario_projection)
        for criterion in criteria:
            if criterion.get("logical_uuid"):
                index[("acceptance_criterion", criterion["logical_uuid"])] = _hash(
                    {
                        "content": criterion.get("content", ""),
                        "position": criterion.get("position", 0),
                        "scenario": {
                            "logical_uuid": scenario.get("logical_uuid"),
                            "name": scenario.get("name", ""),
                            "content": scenario.get("content", ""),
                            "feature": feature,
                            "actor": actor,
                        },
                    }
                )
    for obj in business_objects.values():
        index[("business_object", obj["logical_uuid"])] = _hash(
            {
                "name": obj.get("name", ""),
                "description": obj.get("description", ""),
                "attributes": [
                    {
                        "name": attribute.get("name", ""),
                        "description": attribute.get("description", ""),
                        "data_type": attribute.get("data_type", ""),
                        "example": attribute.get("example", ""),
                    }
                    for attribute in sorted(
                        obj.get("attributes", []),
                        key=lambda item: item.get("name", ""),
                    )
                ],
            }
        )
        for attribute in obj.get("attributes", []):
            index[("business_object_attribute", attribute["logical_uuid"])] = _hash(
                {
                    "name": attribute.get("name", ""),
                    "description": attribute.get("description", ""),
                    "data_type": attribute.get("data_type", ""),
                    "example": attribute.get("example", ""),
                    "business_object": obj["logical_uuid"],
                }
            )
    for flow in flows.values():
        step_by_uuid = {step["logical_uuid"]: step for step in flow.get("steps", [])}
        step_entries = []
        for step in sorted(
            flow.get("steps", []),
            key=lambda item: (item.get("position", 0), item.get("logical_uuid", "")),
        ):
            step_entries.append(
                {
                    "logical_uuid": step["logical_uuid"],
                    "position": step.get("position", 0),
                    "name": step.get("name", ""),
                    "description": step.get("description", ""),
                    "step_type": step.get("step_type", ""),
                    "actors": sorted(
                        [
                            _actor_object(actors, actor_uuid)
                            for actor_uuid in step.get("actor_logical_uuids", [])
                        ],
                        key=lambda item: item["logical_uuid"],
                    ),
                    "inputs": sorted(
                        [
                            _business_object_object(business_objects[uuid])
                            for uuid in step.get("input_business_object_logical_uuids", [])
                            if uuid in business_objects
                        ],
                        key=lambda item: item["logical_uuid"],
                    ),
                    "outputs": sorted(
                        [
                            _business_object_object(business_objects[uuid])
                            for uuid in step.get("output_business_object_logical_uuids", [])
                            if uuid in business_objects
                        ],
                        key=lambda item: item["logical_uuid"],
                    ),
                    "rules": _state_rules(state, "flow_step", step["logical_uuid"]),
                }
            )
        transition_entries = []
        for transition in flow.get("transitions", []):
            transition_entries.append(
                {
                    "logical_uuid": transition["logical_uuid"],
                    "source": transition.get("source_step_logical_uuid"),
                    "target": transition.get("target_step_logical_uuid"),
                    "label": transition.get("label", ""),
                    "condition": transition.get("condition_text", ""),
                    "is_default": bool(transition.get("is_default", False)),
                    "position": transition.get("position", 0),
                    "tags": sorted(
                        set(transition.get("semantic_tags", []) or [])
                    ),
                    "rules": _state_rules(
                        state, "flow_transition", transition["logical_uuid"]
                    ),
                }
            )
        index[("flow", flow["logical_uuid"])] = _hash(
            {
                "name": flow.get("name", ""),
                "description": flow.get("description", ""),
                "steps": step_entries,
                "transitions": transition_entries,
                "rules": _state_rules(state, "flow", flow["logical_uuid"]),
            }
        )
        for step in step_by_uuid.values():
            incoming = sorted(
                transition["logical_uuid"]
                for transition in flow.get("transitions", [])
                if transition.get("target_step_logical_uuid") == step["logical_uuid"]
            )
            outgoing = sorted(
                transition["logical_uuid"]
                for transition in flow.get("transitions", [])
                if transition.get("source_step_logical_uuid") == step["logical_uuid"]
            )
            index[("flow_step", step["logical_uuid"])] = _hash(
                {
                    "name": step.get("name", ""),
                    "description": step.get("description", ""),
                    "position": step.get("position", 0),
                    "step_type": step.get("step_type", ""),
                    "flow": flow["logical_uuid"],
                    "actors": sorted(
                        [
                            _actor_object(actors, actor_uuid)
                            for actor_uuid in step.get("actor_logical_uuids", [])
                        ],
                        key=lambda item: item["logical_uuid"],
                    ),
                    "inputs": sorted(
                        [
                            _business_object_object(business_objects[uuid])
                            for uuid in step.get("input_business_object_logical_uuids", [])
                            if uuid in business_objects
                        ],
                        key=lambda item: item["logical_uuid"],
                    ),
                    "outputs": sorted(
                        [
                            _business_object_object(business_objects[uuid])
                            for uuid in step.get("output_business_object_logical_uuids", [])
                            if uuid in business_objects
                        ],
                        key=lambda item: item["logical_uuid"],
                    ),
                    "incoming": incoming,
                    "outgoing": outgoing,
                    "rules": _state_rules(state, "flow_step", step["logical_uuid"]),
                }
            )
    return index


def _task_metadata(task: CollaborationTaskModel | None) -> dict[str, Any]:
    if task is None:
        return {}
    return {
        "task_id": task.id,
        "task_ref": task.public_ref,
        "decision_source": task.decision_source,
        "completed_by_user_id": task.completed_by_user_id,
        "completed_at": task.completed_at.isoformat()
        if task.completed_at is not None
        else None,
    }


def build_confirmation_entries(
    db: Session,
    workspace_id: int,
    normalized_state: dict[str, Any],
) -> list[dict[str, Any]]:
    index = state_entity_index(normalized_state)
    rows = db.execute(
        select(ConfirmationBindingModel, CollaborationTaskModel)
        .join(
            CollaborationTaskModel,
            CollaborationTaskModel.id == ConfirmationBindingModel.task_id,
        )
        .where(ConfirmationBindingModel.workspace_id == workspace_id)
        .order_by(
            ConfirmationBindingModel.kind,
            ConfirmationBindingModel.logical_uuid,
        )
    ).all()
    entries = []
    for binding, task in rows:
        entries.append(
            {
                "kind": binding.kind,
                "logical_uuid": binding.logical_uuid,
                "content_hash": binding.content_hash,
                "state_hash": index.get((binding.kind, binding.logical_uuid)),
                **_task_metadata(task),
            }
        )
    return entries


def build_commit_summary(
    counts: dict[str, int],
    entries: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        **counts,
        "metadata_format": METADATA_FORMAT,
        "confirmation_count": len(entries),
        "confirmations": entries,
    }


def candidate_entries_from_commit(commit, db: Session) -> list[dict[str, Any]]:
    if commit is None or not commit.summary_json:
        return []
    entries = commit.summary_json.get("confirmations")
    return list(entries) if isinstance(entries, list) else []


def _models_by_kind() -> dict[str, Any]:
    return {
        "actor": ActorModel,
        "feature": FeatureModel,
        "scope": ScopeModel,
        "scenario": ScenarioModel,
        "acceptance_criterion": ScenarioAcceptanceCriterionModel,
        "business_object": BusinessObjectModel,
        "business_object_attribute": BusinessObjectAttributeModel,
        "flow": FlowModel,
        "flow_step": FlowStepModel,
    }


def inherit_confirmations(
    db: Session,
    *,
    project_id: int,
    workspace_id: int,
    branch_public_id: str,
    normalized_state: dict[str, Any],
    candidates: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Keep only confirmations whose canonical subtree still matches the final state."""
    index = state_entity_index(normalized_state)
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for entry in candidates:
        if not isinstance(entry, dict):
            continue
        key = (entry.get("kind"), entry.get("logical_uuid"))
        if (
            key[0] in _models_by_kind()
            and key[1]
            and entry.get("content_hash")
            and index.get(key) == entry.get("content_hash")
        ):
            by_key[key] = entry

    # Open candidate groups no longer have a valid basis; terminal decisions stay.
    db.execute(
        update(ChoiceGroupModel)
        .where(
            ChoiceGroupModel.workspace_id == workspace_id,
            ChoiceGroupModel.status.in_(["open", "pending", "needs_confirmation"]),
        )
        .values(status="stale")
    )
    db.execute(
        update(ChoiceModel)
        .where(
            ChoiceModel.workspace_id == workspace_id,
            ChoiceModel.status == "candidate",
        )
        .values(status="stale")
    )
    # Restore/merge ends the current open work: completed tasks and their history stay.
    db.execute(
        update(CollaborationTaskModel)
        .where(
            CollaborationTaskModel.workspace_id == workspace_id,
            CollaborationTaskModel.status == "open",
        )
        .values(status="superseded")
    )

    models = _models_by_kind()
    inherited: list[dict[str, Any]] = []
    # Drop every binding first: merge/restore can only rebuild from matching evidence.
    db.execute(
        delete(ConfirmationBindingModel).where(
            ConfirmationBindingModel.workspace_id == workspace_id
        )
    )
    for (kind, logical_uuid), entry in by_key.items():
        model = models[kind]
        row = db.scalars(
            select(model).where(
                model.workspace_id == workspace_id,
                model.logical_uuid == logical_uuid,
            )
        ).first()
        if row is None:
            continue
        task = db.get(CollaborationTaskModel, entry.get("task_id"))
        if task is None:
            continue
        row.confirmation_status = "confirmed"
        db.add(
            ConfirmationBindingModel(
                project_id=project_id,
                workspace_id=workspace_id,
                kind=kind,
                logical_uuid=logical_uuid,
                content_hash=entry["content_hash"],
                task_id=task.id,
            )
        )
        inherited.append(
            {
                "kind": kind,
                "logical_uuid": logical_uuid,
                "content_hash": entry["content_hash"],
                "state_hash": index[(kind, logical_uuid)],
                **_task_metadata(task),
            }
        )

    # Confirmed entities without surviving evidence are downgraded explicitly.
    for kind, model in models.items():
        rows = db.scalars(
            select(model).where(
                model.workspace_id == workspace_id,
                model.confirmation_status == "confirmed",
            )
        ).all()
        for row in rows:
            if (kind, row.logical_uuid) not in by_key:
                row.confirmation_status = "needs_confirmation"
    db.flush()
    return inherited


def copy_workspace_confirmations(
    db: Session,
    *,
    source_workspace_id: int,
    target_workspace_id: int,
    project_id: int,
    target_branch_public_id: str,
    normalized_state: dict[str, Any],
) -> list[dict[str, Any]]:
    """Copy A05 bindings to an explicitly derived workspace; tasks are not copied."""
    entries = build_confirmation_entries(db, source_workspace_id, normalized_state)
    index = state_entity_index(normalized_state)
    rows = db.execute(
        select(ConfirmationBindingModel, CollaborationTaskModel)
        .join(
            CollaborationTaskModel,
            CollaborationTaskModel.id == ConfirmationBindingModel.task_id,
        )
        .where(ConfirmationBindingModel.workspace_id == source_workspace_id)
    ).all()
    for binding, task in rows:
        if index.get((binding.kind, binding.logical_uuid)) is None:
            continue
        exists = db.scalars(
            select(ConfirmationBindingModel.id).where(
                ConfirmationBindingModel.workspace_id == target_workspace_id,
                ConfirmationBindingModel.kind == binding.kind,
                ConfirmationBindingModel.logical_uuid == binding.logical_uuid,
            )
        ).first()
        if exists is None:
            db.add(
                ConfirmationBindingModel(
                    project_id=project_id,
                    workspace_id=target_workspace_id,
                    kind=binding.kind,
                    logical_uuid=binding.logical_uuid,
                    content_hash=binding.content_hash,
                    task_id=task.id,
                )
            )
    db.flush()
    return entries
