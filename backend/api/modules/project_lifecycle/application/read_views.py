"""Shared read views for project projection and export payloads.

Moved from HTTP routes so MCP capability adapters and Web routes build projection
and export payloads from the same implementation.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime

from sqlalchemy import select

from backend.application.errors import ApplicationError
from backend.database.model import BEIJING_TZ, KnowledgeDocumentModel


async def _build_export_basis(session, project, read_ref, payload: dict) -> dict:
    import hashlib
    import json
    from datetime import datetime

    from sqlalchemy import select

    from backend.database.model import BEIJING_TZ, KnowledgeDocumentModel

    documents = (
        await session.execute(
            select(KnowledgeDocumentModel)
            .where(
                KnowledgeDocumentModel.project_id == project.id,
                KnowledgeDocumentModel.status == "ready",
            )
            .order_by(KnowledgeDocumentModel.id)
        )
    ).scalars().all()
    read_ref_payload = (
        read_ref.model_dump(mode="json")
        if hasattr(read_ref, "model_dump")
        else read_ref
    )
    basis_payload = {key: value for key, value in payload.items() if key != "exportBasis"}
    input_hash = hashlib.sha256(
        json.dumps(
            basis_payload,
            sort_keys=True,
            ensure_ascii=False,
            default=str,
        ).encode("utf-8")
    ).hexdigest()
    return {
        "readRef": read_ref_payload,
        "modelRevision": payload.get("modelRevision"),
        "inputHash": input_hash,
        "knowledgeRefs": [
            {
                "documentId": document.public_id,
                "fileName": document.original_filename,
                "sha256": document.sha256,
                "status": document.status,
            }
            for document in documents
        ],
        "capturedAt": datetime.now(BEIJING_TZ).isoformat(),
    }


PROJECTION_COLLECTIONS = {
    "actors",
    "features",
    "feature_relations",
    "scenarios",
    "business_objects",
    "flows",
    "scopes",
    "domain_rules",
    "rule_links",
}


PROJECTION_OBJECT_FIELDS = [
    "actors",
    "features",
    "scenarios",
    "businessObjects",
    "flows",
    "scopes",
    "domainRules",
]


def _projection_scenarios(full_data: dict) -> list[dict]:
    scenarios = list(full_data.get("scenarios", []) or [])
    if scenarios:
        return scenarios
    for feature in full_data.get("features", []) or []:
        for scenario in feature.get("scenarios", []) or []:
            scenarios.append(
                {
                    **scenario,
                    "featureId": scenario.get("featureId", feature.get("featureId")),
                    "featureLogicalUuid": scenario.get(
                        "featureLogicalUuid",
                        feature.get("logicalUuid"),
                    ),
                }
            )
    return scenarios


def _projection_rule_links(full_data: dict) -> list[dict]:
    links: list[dict] = list(full_data.get("ruleLinks", []) or [])
    for rule in full_data.get("domainRules", []) or []:
        for link in rule.get("links", []) or []:
            links.append(
                {
                    **link,
                    "ruleId": link.get("ruleId", rule.get("ruleId") or rule.get("id")),
                    "ruleLogicalUuid": link.get(
                        "ruleLogicalUuid", rule.get("logicalUuid")
                    ),
                }
            )
    return links


def _projection_relations(full_data: dict) -> list[dict]:
    relations: list[dict] = []
    for feature in full_data.get("features", []) or []:
        parent = feature.get("parentLogicalUuid")
        if parent is None and feature.get("parentId") is not None:
            parent = next(
                (
                    candidate.get("logicalUuid")
                    for candidate in full_data.get("features", []) or []
                    if candidate.get("featureId") == feature.get("parentId")
                ),
                None,
            )
        if parent:
            relations.append(
                {
                    "kind": "feature_relation",
                    "parentLogicalUuid": parent,
                    "childLogicalUuid": feature.get("logicalUuid"),
                    "change": "contains",
                }
            )
    actors_by_id = {
        actor.get("actorId"): actor
        for actor in full_data.get("actors", []) or []
    }
    for scenario in _projection_scenarios(full_data):
        actor_ref = scenario.get("actorLogicalUuid")
        if actor_ref is None:
            actor = actors_by_id.get(scenario.get("actorId"))
            actor_ref = actor.get("logicalUuid") if actor else None
        relations.append(
            {
                "kind": "scenario_relation",
                "scenarioLogicalUuid": scenario.get("logicalUuid"),
                "featureLogicalUuid": scenario.get(
                    "featureLogicalUuid"
                ),
                "actorLogicalUuid": actor_ref,
                "actorName": (actors_by_id.get(scenario.get("actorId")) or {}).get(
                    "actorName"
                ),
            }
        )
    for link in _projection_rule_links(full_data):
        relations.append({"kind": "rule_link", **link})
    return relations


def _projection_cursor_binding(read_ref: dict, model_revision: int) -> str:
    kind = read_ref.get("kind") if read_ref else "workspace"
    if kind == "branch":
        ref = f"branch:{read_ref.get('branch_ref')}:{read_ref.get('branch_head_public_id')}"
    elif kind == "commit":
        ref = f"commit:{read_ref.get('public_id') or read_ref.get('commit_id')}"
    else:
        ref = f"workspace:{read_ref.get('branch_ref')}"
    return f"{ref}:{model_revision}"


def _projection_payload(
    full_data: dict,
    scope: str,
    limit: int | None,
    cursor: str | None,
    binding: str,
) -> tuple[dict, list[str], bool, str | None]:
    
    if scope == "full":
        return full_data, list(full_data.keys()), True, None
    if scope == "summary":
        summary = {
            "projectId": full_data["projectId"],
            "projectName": full_data["projectName"],
            "counts": {
                "actors": len(full_data.get("actors", [])),
                "features": len(full_data.get("features", [])),
                "scenarios": len(_projection_scenarios(full_data)),
                "businessObjects": len(full_data.get("businessObjects", [])),
                "flows": len(full_data.get("flows", [])),
                "domainRules": len(full_data.get("domainRules", [])),
            },
        }
        return summary, ["project", "counts"], True, None
    if scope == "objects":
        selected = {
            key: full_data[key]
            for key in PROJECTION_OBJECT_FIELDS
            if key in full_data
        }
        selected["scenarios"] = _projection_scenarios(full_data)
        return selected, list(selected.keys()), True, None
    if scope == "relations":
        relations = _projection_relations(full_data)
        selected = {
            "relations": relations,
            "featureRelations": [
                relation
                for relation in relations
                if relation["kind"] == "feature_relation"
            ],
            "scenarioRelations": [
                relation
                for relation in relations
                if relation["kind"] == "scenario_relation"
            ],
        }
        return selected, list(selected.keys()), True, None
    output_key = {
        "business_objects": "businessObjects",
        "domain_rules": "domainRules",
        "rule_links": "ruleLinks",
        "feature_relations": "featureRelations",
    }.get(scope, scope)
    if scope == "scenarios":
        values = _projection_scenarios(full_data)
    elif scope == "rule_links":
        values = _projection_rule_links(full_data)
    elif scope == "feature_relations":
        values = [
            relation
            for relation in _projection_relations(full_data)
            if relation["kind"] == "feature_relation"
        ]
    elif scope in PROJECTION_COLLECTIONS:
        values = list(full_data.get(output_key, []) or [])
    else:
        raise ApplicationError("invalid_projection_scope", 400)
    offset = 0
    if cursor:
        parts = cursor.split("|")
        if (
            len(parts) != 4
            or parts[0] != "a07p1"
            or parts[1] != binding
            or parts[2] != scope
        ):
            raise ApplicationError("projection_cursor_stale", 409)
        try:
            offset = int(parts[3])
        except ValueError as error:
            raise ApplicationError(
                "projection_cursor_stale", 409
            ) from error
        if offset < 0:
            raise ApplicationError("projection_cursor_stale", 409)
    page_size = limit if limit is not None else len(values)
    page = values[offset : offset + page_size]
    next_offset = offset + len(page)
    next_cursor = (
        f"a07p1|{binding}|{scope}|{next_offset}"
        if next_offset < len(values)
        else None
    )
    return {output_key: page}, [scope], next_cursor is None, next_cursor


async def build_shared_projection(
    *,
    session,
    project,
    parsed_ref,
    branch_ref,
    scope: str,
    limit: int | None,
    cursor: str | None,
    user_id: int,
    project_service,
):
    """Build the shared projection response used by Web and MCP."""
    from backend.api.modules.project_lifecycle.schemas.project import (
        SharedProjectionResponse,
    )
    from backend.api.modules.version_control.public import (
        BranchNotFoundError,
        CommitNotFoundError,
        InvalidDiffRefError,
        resolve_branch_context,
        resolve_state,
    )

    if parsed_ref is not None and parsed_ref[0] == "workspace":
        branch_ref = parsed_ref[1]
    if parsed_ref is not None and parsed_ref[0] != "workspace":
        try:
            state, read_ref = await session.run_sync(
                lambda s: resolve_state(
                    s, project.id, f"{parsed_ref[0]}:{parsed_ref[1]}"
                )
            )
        except (CommitNotFoundError, BranchNotFoundError) as error:
            raise ApplicationError(error.code, 404, str(error)) from error
        except InvalidDiffRefError as error:
            raise ApplicationError(error.code, 400, str(error)) from error
        data = _readref_historical_content(project, state, read_ref)
        projection_data, covered, complete, next_cursor = _projection_payload(
            data,
            scope,
            limit,
            cursor,
            _projection_cursor_binding(read_ref.model_dump(mode="json"), 0),
        )
        return SharedProjectionResponse(
            project_id=project.public_id,
            scope=scope,
            read_ref=read_ref.model_dump(mode="json"),
            model_revision=0,
            activity_cursor=f"history:{parsed_ref[0]}:{parsed_ref[1]}",
            covered=covered,
            data=projection_data,
            complete=complete,
            next_cursor=next_cursor,
        )
    try:
        await session.run_sync(
            lambda s: resolve_branch_context(
                s, project.id, branch_ref, user_id
            )
        )
        detail = await project_service.get_project_detail(
            project_id=project.id,
            session=session,
            branch_ref=branch_ref,
            user_id=user_id,
        )
        ready = await project_service.get_sync_ready(
            project_id=project.id,
            session=session,
            branch_ref=branch_ref,
            user_id=user_id,
            after=None,
        )
    except PermissionError as error:
        raise ApplicationError("branch_forbidden", 403, str(error)) from error
    except ValueError as error:
        message = str(error)
        lowered = message.lower()
        status = (
            404
            if "not found" in lowered or "not_found" in lowered
            else 400
        )
        raise ApplicationError("invalid_branch", status, message) from error
    payload = _localize_timestamps(detail.model_dump(mode="python", by_alias=True))
    read_ref_payload = ready.read_ref
    payload["readRef"] = read_ref_payload
    projection_data, covered, complete, next_cursor = _projection_payload(
        payload,
        scope,
        limit,
        cursor,
        _projection_cursor_binding(read_ref_payload, ready.model_revision),
    )
    return SharedProjectionResponse(
        project_id=project.public_id,
        scope=scope,
        read_ref=read_ref_payload,
        model_revision=ready.model_revision,
        activity_cursor=ready.cursor,
        covered=covered,
        data=projection_data,
        complete=complete,
        next_cursor=next_cursor,
    )


async def build_project_json_export(
    *,
    session,
    project,
    parsed_ref,
    branch_ref: str | None,
    user_id: int,
    project_service,
) -> tuple[dict, str]:
    """Build the JSON export payload and attachment filename."""
    from backend.api.modules.version_control.public import (
        BranchNotFoundError,
        CommitNotFoundError,
        InvalidDiffRefError,
        resolve_branch_context,
        resolve_state,
    )
    from backend.database.model import RequirementCommitModel

    safe_name = re.sub(r'[\\/*?:"<>|]', "", project.name or "").strip() or "requirement-space"
    if parsed_ref is not None and parsed_ref[0] == "workspace":
        branch_ref = parsed_ref[1]
    elif parsed_ref is not None:
        try:
            state, read_ref = await session.run_sync(
                lambda s: resolve_state(
                    s, project.id, f"{parsed_ref[0]}:{parsed_ref[1]}"
                )
            )
        except (CommitNotFoundError, BranchNotFoundError) as error:
            raise ApplicationError(error.code, 404, str(error)) from error
        except InvalidDiffRefError as error:
            raise ApplicationError(error.code, 400, str(error)) from error
        payload = _readref_historical_content(project, state, read_ref)
        payload["exportBasis"] = await _build_export_basis(
            session, project, read_ref, payload
        )
        return payload, f"{safe_name}_{read_ref.kind}.json"
    try:
        branch_obj, _workspace, _permissions = await session.run_sync(
            lambda s: resolve_branch_context(
                s, project.id, branch_ref, user_id
            )
        )
    except ValueError as error:
        raise ApplicationError(
            "branch_not_found", 404, str(error)
        ) from error
    try:
        detail = await project_service.get_project_detail(
            project_id=project.id,
            session=session,
            branch_ref=branch_obj.name if branch_obj else None,
            user_id=user_id,
        )
        _state, read_ref = await session.run_sync(
            lambda s: resolve_state(
                s, project.id, f"workspace:{branch_obj.public_id}"
            )
        )
        payload = detail.model_dump(mode="python", by_alias=True)
        payload["readRef"] = read_ref.model_dump(mode="json")
        payload["exportBasis"] = await _build_export_basis(
            session, project, read_ref, payload
        )
        safe_branch = re.sub(
            r'[\\/*?:"<>|]', "_", branch_obj.name if branch_obj else "main"
        )
        commit_short = "head"
        if branch_obj and branch_obj.head_commit_id:
            head_public = await session.scalar(
                select(RequirementCommitModel.public_id).where(
                    RequirementCommitModel.id == branch_obj.head_commit_id
                )
            )
            if head_public:
                commit_short = head_public[:7]
        return _localize_timestamps(payload), f"{safe_name}_{safe_branch}_{commit_short}.json"
    except ValueError as error:
        if str(error) == "project_not_found":
            raise ApplicationError(
                "project_not_found", 404, "project_not_found"
            ) from error
        raise


def _localize_timestamps(value):
    from datetime import datetime

    from backend.database.model import BEIJING_TZ

    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=BEIJING_TZ)
        else:
            value = value.astimezone(BEIJING_TZ)
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _localize_timestamps(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_localize_timestamps(item) for item in value]
    return value


def _readref_historical_content(project, state, read_ref) -> dict:
    """Type-safe historical snapshot view: logical identity only, no synthetic IDs/times."""
    metadata = state.get("project_metadata", {}) or {}
    unlocked = metadata.get("unlocked_stages", "") or ""
    actors = state.get("actors", [])
    features = state.get("features", [])
    scenarios = state.get("scenarios", [])
    objects = state.get("business_objects", [])
    flows = state.get("flows", [])
    rules = state.get("domain_rules", [])
    scopes = state.get("scopes", [])
    links = state.get("rule_links", [])
    scenario_by_feature: dict[str, list[dict]] = {}
    for scenario in scenarios:
        scenario_by_feature.setdefault(
            scenario.get("feature_logical_uuid"), []
        ).append(scenario)
    parent_by_child = {
        rel["child_feature_logical_uuid"]: rel["parent_feature_logical_uuid"]
        for rel in state.get("feature_relations", [])
    }
    children_by_parent: dict[str, list[str]] = {}
    for child, parent in parent_by_child.items():
        children_by_parent.setdefault(parent, []).append(child)
    scope_by_feature = {
        scope.get("feature_logical_uuid"): scope for scope in scopes
    }

    def ac_detail(ac):
        return {
            "kind": "acceptance_criterion",
            "logicalUuid": ac.get("logical_uuid"),
            "criterionId": None,
            "criterionContent": ac.get("content", ""),
            "confirmationStatus": ac.get("confirmation_status"),
            "updatedAt": None,
        }

    def scenario_detail(scenario):
        return {
            "kind": "scenario",
            "logicalUuid": scenario.get("logical_uuid"),
            "scenarioId": None,
            "scenarioName": scenario.get("name", ""),
            "scenarioContent": scenario.get("content", ""),
            "featureId": None,
            "actorId": None,
            "featureLogicalUuid": scenario.get("feature_logical_uuid"),
            "actorLogicalUuid": scenario.get("actor_logical_uuid"),
            "acceptanceCriteria": [
                ac_detail(ac)
                for ac in scenario.get("acceptance_criteria", [])
            ],
            "confirmationStatus": scenario.get("confirmation_status"),
            "updatedAt": None,
        }

    def scope_detail(scope):
        return {
            "kind": "scope",
            "logicalUuid": scope.get("logical_uuid"),
            "scopeId": None,
            "featureLogicalUuid": scope.get("feature_logical_uuid"),
            "scopeStatus": scope.get("status", ""),
            "reason": scope.get("reason", ""),
            "positiveSummary": scope.get("positive_summary"),
            "negativeSummary": scope.get("negative_summary"),
            "positivePictureBase64": scope.get("positive_picture"),
            "negativePictureBase64": scope.get("negative_picture"),
            "kanoCategory": scope.get("kano_category"),
            "kanoCategoryName": scope.get("kano_category_name"),
            "confirmationStatus": scope.get("confirmation_status"),
            "updatedAt": None,
        }

    actor_details = [
        {
            "kind": "actor",
            "logicalUuid": actor.get("logical_uuid"),
            "actorId": None,
            "actorName": actor.get("name", ""),
            "actorDescription": actor.get("description", ""),
            "confirmationStatus": actor.get("confirmation_status"),
            "updatedAt": None,
        }
        for actor in actors
    ]
    feature_details = []
    for feature in features:
        logical = feature["logical_uuid"]
        feature_details.append(
            {
                "kind": "feature",
                "logicalUuid": logical,
                "featureId": None,
                "featureName": feature.get("name", ""),
                "featureDescription": feature.get("description", ""),
                "actorIds": [],
                "actorLogicalUuids": feature.get("actor_logical_uuids", []),
                "parentId": None,
                "parentLogicalUuid": parent_by_child.get(logical),
                "childrenIds": [],
                "childLogicalUuids": children_by_parent.get(logical, []),
                "scenarios": [
                    scenario_detail(scenario)
                    for scenario in scenario_by_feature.get(logical, [])
                ],
                "scope": (
                    scope_detail(scope_by_feature[logical])
                    if logical in scope_by_feature
                    else None
                ),
                "confirmationStatus": feature.get("confirmation_status"),
                "updatedAt": None,
            }
        )
    object_details = []
    for obj in objects:
        object_details.append(
            {
                "kind": "business_object",
                "logicalUuid": obj.get("logical_uuid"),
                "businessObjectId": None,
                "businessObjectName": obj.get("name", ""),
                "businessObjectDescription": obj.get("description", ""),
                "businessObjectAttributes": [
                    {
                        "kind": "business_object_attribute",
                        "logicalUuid": attribute.get("logical_uuid"),
                        "businessObjectAttributeId": None,
                        "businessObjectAttributeName": attribute.get("name", ""),
                        "businessObjectAttributeDescription": attribute.get(
                            "description", ""
                        ),
                        "businessObjectAttributeType": attribute.get(
                            "data_type", ""
                        ),
                        "businessObjectAttributeExample": attribute.get(
                            "example", ""
                        ),
                        "confirmationStatus": attribute.get(
                            "confirmation_status"
                        ),
                        "updatedAt": None,
                    }
                    for attribute in obj.get("attributes", [])
                ],
                "confirmationStatus": obj.get("confirmation_status"),
                "updatedAt": None,
            }
        )
    flow_details = []
    for flow in flows:
        steps = []
        for step in flow.get("steps", []):
            steps.append(
                {
                    "kind": "flow_step",
                    "logicalUuid": step.get("logical_uuid"),
                    "stepId": None,
                    "stepName": step.get("name", ""),
                    "stepDescription": step.get("description", ""),
                    "stepType": step.get("step_type", ""),
                    "position": step.get("position", 0),
                    "actorIds": [],
                    "actorLogicalUuids": step.get(
                        "actor_logical_uuids", []
                    ),
                    "inputBusinessObjectIds": [],
                    "inputBusinessObjectLogicalUuids": step.get(
                        "input_business_object_logical_uuids", []
                    ),
                    "outputBusinessObjectIds": [],
                    "outputBusinessObjectLogicalUuids": step.get(
                        "output_business_object_logical_uuids", []
                    ),
                    "confirmationStatus": step.get("confirmation_status"),
                    "updatedAt": None,
                }
            )
        transitions = []
        for transition in flow.get("transitions", []):
            transition_links = [
                link
                for link in links
                if link.get("target_kind") == "flow_transition"
                and link.get("target_logical_uuid")
                == transition.get("logical_uuid")
            ]
            transitions.append(
                {
                    "kind": "flow_transition",
                    "logicalUuid": transition.get("logical_uuid"),
                    "transitionId": None,
                    "sourceStepId": None,
                    "targetStepId": None,
                    "sourceStepLogicalUuid": transition.get(
                        "source_step_logical_uuid"
                    ),
                    "targetStepLogicalUuid": transition.get(
                        "target_step_logical_uuid"
                    ),
                    "label": transition.get("label", ""),
                    "conditionText": transition.get("condition_text", ""),
                    "isDefault": bool(transition.get("is_default", False)),
                    "position": transition.get("position", 0),
                    "semanticTags": transition.get("semantic_tags", []),
                    "ruleIds": [],
                    "ruleLogicalUuids": sorted(
                        link.get("rule_logical_uuid") for link in transition_links
                    ),
                    "origin": transition.get("origin", "manual"),
                    "confirmationStatus": transition.get(
                        "confirmation_status"
                    ),
                    "updatedAt": None,
                }
            )
        flow_details.append(
            {
                "kind": "flow",
                "logicalUuid": flow.get("logical_uuid"),
                "flowId": None,
                "flowName": flow.get("name", ""),
                "flowDescription": flow.get("description", ""),
                "featureIds": [],
                "featureLogicalUuids": flow.get("feature_logical_uuids", []),
                "flowSteps": steps,
                "transitions": transitions,
                "confirmationStatus": flow.get("confirmation_status"),
                "updatedAt": None,
            }
        )
    rule_details = []
    for rule in rules:
        rule_links = [
            link
            for link in links
            if link.get("rule_logical_uuid") == rule.get("logical_uuid")
        ]
        rule_details.append(
            {
                "kind": "domain_rule",
                "logicalUuid": rule.get("logical_uuid"),
                "ruleId": None,
                "id": None,
                "parentRuleId": None,
                "parentRuleLogicalUuid": rule.get(
                    "parent_rule_logical_uuid"
                ),
                "title": rule.get("title", ""),
                "statement": rule.get("statement", ""),
                "origin": rule.get("origin", "manual"),
                "confirmationStatus": rule.get(
                    "confirmation_status", "needs_confirmation"
                ),
                "links": [
                    {
                        "id": None,
                        "logicalUuid": link.get("logical_uuid"),
                        "ruleId": None,
                        "ruleLogicalUuid": link.get("rule_logical_uuid"),
                        "targetKind": link.get("target_kind", ""),
                        "targetLogicalUuid": link.get(
                            "target_logical_uuid", ""
                        ),
                        "linkPurpose": link.get("link_purpose", "applies_to"),
                        "contextText": link.get("context_text", ""),
                        "createdAt": None,
                        "updatedAt": None,
                    }
                    for link in rule_links
                ],
                "childRuleIds": [],
                "childRuleLogicalUuids": [
                    child["logical_uuid"]
                    for child in rules
                    if child.get("parent_rule_logical_uuid")
                    == rule.get("logical_uuid")
                ],
                "createdAt": None,
                "updatedAt": None,
            }
        )
    return {
        "kind": "requirement_space",
        "projectId": project.public_id,
        "projectName": project.name,
        "projectDescription": project.description,
        "userRequirements": metadata.get("user_requirements", "") or "",
        "perceptionSlot": None,
        "actors": actor_details,
        "features": feature_details,
        "businessObjects": object_details,
        "flows": flow_details,
        "domainRules": rule_details,
        "kanoStatus": metadata.get("kano_status", "missing") or "missing",
        "unlockedStages": [item for item in str(unlocked).split(",") if item],
        "unresolvedGates": [],
        "statusCode": "not_started",
        "status": "",
        "issueCount": 0,
        "currentUserRole": None,
        "membersSummary": [],
        "readRef": read_ref.model_dump(mode="json"),
    }


async def build_project_json_export_for_member(
    *,
    session,
    project_public_id: str,
    parsed_ref,
    branch_ref: str | None,
    user_id: int,
    delegation=None,
    project_service=None,
) -> tuple[dict, str]:
    """Resolve membership/delegation then build the shared JSON export."""
    from backend.application.access import require_project_member

    if delegation is None:
        access = await require_project_member(
            session, project_public_id, user_id
        )
    else:
        access = await require_project_member(
            session,
            project_public_id,
            user_id,
            delegation=delegation,
        )
    if project_service is None:
        from backend.api.modules.project_lifecycle.public import ProjectService

        project_service = ProjectService()
    return await build_project_json_export(
        session=session,
        project=access.project,
        parsed_ref=parsed_ref,
        branch_ref=branch_ref,
        user_id=user_id,
        project_service=project_service,
    )
