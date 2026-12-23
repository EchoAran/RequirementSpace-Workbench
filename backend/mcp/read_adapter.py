"""Read-only application adapter used by the MCP tools.

Tools do not call HTTP routes.  This module resolves the same public application
services and authorization helpers as the Web API, then normalizes results into
stable public refs, ReadRef, pagination, source and Web links.
"""

from __future__ import annotations

import base64
import json
from dataclasses import asdict, dataclass, is_dataclass
from datetime import datetime
from typing import Any

from backend.api.modules.auth_account import public as auth_account_public
from backend.api.modules.collaboration.public import (
    list_account_tasks,
    list_project_tasks,
)
from backend.api.modules.project_lifecycle.public import ProjectService
from backend.api.modules.version_control import public as version_control
from backend.application.access import (
    require_project_member,
    resolve_branch_access,
)
from backend.application.context import ProjectAccess
from backend.application.delegation import account_aggregate_allowed
from backend.core.config import PUBLIC_WEB_URL
from backend.mcp.auth import MCPPrincipalContext, MCPToolError, require_scope


def _cursor(offset: int) -> str:
    return base64.urlsafe_b64encode(
        json.dumps({"offset": offset}).encode("utf-8")
    ).decode("ascii")


def _offset(cursor: str | None) -> int:
    if not cursor:
        return 0
    try:
        raw = json.loads(base64.urlsafe_b64decode(cursor.encode("ascii")))
        value = int(raw.get("offset", 0))
        if value < 0:
            raise ValueError
        return value
    except (ValueError, TypeError, json.JSONDecodeError) as error:
        raise MCPToolError("invalid_cursor", 400, "Invalid pagination cursor") from error


def _changes_cursor(
    *,
    offset: int,
    kind: str,
    branch_ref: str | None,
    head_commit_public_id: str | None,
    commit_ref: str | None = None,
) -> str:
    return base64.urlsafe_b64encode(
        json.dumps(
            {
                "offset": offset,
                "read_kind": kind,
                "branch_ref": branch_ref,
                "head_commit_public_id": head_commit_public_id,
                "commit_ref": commit_ref,
            }
        ).encode("utf-8")
    ).decode("ascii")


def _decode_changes_cursor(cursor: str | None) -> dict | None:
    if not cursor:
        return None
    try:
        raw = json.loads(base64.urlsafe_b64decode(cursor.encode("ascii")))
        offset = int(raw.get("offset", 0))
        if offset < 0:
            raise ValueError
        return {
            "offset": offset,
            "read_kind": raw.get("read_kind", "workspace"),
            "branch_ref": raw.get("branch_ref"),
            "head_commit_public_id": raw.get("head_commit_public_id"),
            "commit_ref": raw.get("commit_ref"),
        }
    except (ValueError, TypeError, json.JSONDecodeError) as error:
        raise MCPToolError("invalid_cursor", 400, "Invalid pagination cursor") from error


def _page(items: list[Any], limit: int, cursor: str | None) -> dict:
    limit = max(1, min(100, int(limit)))
    offset = _offset(cursor)
    selected = items[offset : offset + limit]
    next_offset = offset + len(selected)
    return {
        "items": selected,
        "limit": limit,
        "next_cursor": _cursor(next_offset) if next_offset < len(items) else None,
        "has_more": next_offset < len(items),
    }


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _dump(value):
    if value is None:
        return None
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, dict):
        return value
    if isinstance(value, (list, tuple)):
        return [_dump(item) for item in value]
    return value


def _raise_value_error(error: ValueError) -> None:
    message = str(error)
    code = message.split(":", 1)[0].strip() or "invalid_request"
    lowered = message.lower()
    if "not_found" in lowered or "not found" in lowered:
        status = 404
    elif any(
        token in lowered
        for token in ("already", "conflict", "stale", "mismatch", "drift", "resolved")
    ):
        status = 409
    elif any(
        token in lowered
        for token in ("forbidden", "not_authorized", "permission", "read_only", "readonly", "protected")
    ):
        status = 403
    else:
        status = 400
    raise MCPToolError(code, status, message) from error


def _web_url(project_ref: str, branch_ref: str | None, view: str) -> str:
    base = PUBLIC_WEB_URL.rstrip("/")
    suffix = f"?branch={branch_ref}" if branch_ref else ""
    return f"{base}/projects/{project_ref}/{view}{suffix}"


def _read_ref_payload(value) -> dict:
    return value.model_dump(mode="json") if hasattr(value, "model_dump") else dict(value)


def _normalize_read_ref(read_ref) -> tuple[str, str] | None:
    if read_ref is None:
        return None
    if isinstance(read_ref, str):
        if ":" not in read_ref:
            raise MCPToolError("invalid_read_ref", 400, "Invalid ReadRef")
        kind, value = read_ref.split(":", 1)
    elif isinstance(read_ref, dict):
        declared = read_ref.get("read_kind") or read_ref.get("kind")
        if declared == "branch_head":
            kind = "branch"
        elif declared in {"workspace", "branch", "commit"}:
            kind = declared
        else:
            kind = declared
        if kind == "commit":
            value = (
                read_ref.get("public_id")
                or read_ref.get("commit_ref")
                or read_ref.get("commit_id")
                or read_ref.get("value")
            )
        elif kind in {"branch", "workspace"}:
            value = (
                read_ref.get("branch_ref")
                or read_ref.get("public_id")
                or read_ref.get("value")
            )
        else:
            value = None
    else:
        raise MCPToolError("invalid_read_ref", 400, "Invalid ReadRef")
    if kind not in {"workspace", "branch", "commit"}:
        raise MCPToolError(
            "unsupported_read_ref",
            400,
            f"Unsupported ReadRef kind: {kind}",
        )
    if not isinstance(value, str) or not value.strip():
        raise MCPToolError("invalid_read_ref", 400, "ReadRef value is required")
    return kind, value.strip()


async def _workspace_read_ref(session, project: ResolvedProject, branch) -> dict:
    _state, read_ref = await session.run_sync(
        lambda db: version_control.resolve_state(
            db, project.internal_id, f"workspace:{branch.branch.public_id}"
        )
    )
    return _read_ref_payload(read_ref)


async def _historical_read(session, project: ResolvedProject, kind: str, value: str):
    try:
        state, read_ref = await session.run_sync(
            lambda db: version_control.resolve_state(
                db, project.internal_id, f"{kind}:{value}"
            )
        )
    except version_control.CommitNotFoundError as error:
        raise MCPToolError("commit_not_found", 404, str(error)) from error
    except version_control.BranchNotFoundError as error:
        raise MCPToolError("branch_not_found", 404, str(error)) from error
    except version_control.InvalidDiffRefError as error:
        raise MCPToolError("invalid_read_ref", 400, str(error)) from error
    return state, _read_ref_payload(read_ref)



@dataclass(frozen=True)
class ResolvedProject:
    public_id: str
    name: str
    internal_id: int
    access: ProjectAccess


async def _project(session, principal, project_ref: str) -> ResolvedProject:
    access = await require_project_member(
        session,
        project_ref,
        principal.user_id,
        delegation=principal.delegation,
    )
    return ResolvedProject(
        public_id=access.project.public_id,
        name=access.project.name,
        internal_id=access.project.id,
        access=access,
    )


async def _branch(session, principal, project: ResolvedProject, branch_ref: str | None):
    branch = await resolve_branch_access(
        session,
        project.internal_id,
        branch_ref,
        principal.user_id,
    )
    return branch


def _source(tool: str, project_ref: str | None = None, branch_ref: str | None = None) -> dict:
    return {
        "system": "mcp",
        "tool": tool,
        "project_ref": project_ref,
        "branch_ref": branch_ref,
    }


async def get_connection_context(context: MCPPrincipalContext) -> dict:
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        account = await auth_account_public.get_account_identity(
            session, context.principal.user_id
        )
        return {
            "account_ref": f"account:{account.user_id}",
            "email": account.email,
            "connection_ref": f"connection:{context.principal.delegation.connection_public_id}",
            "client_id": context.access_token.client_id,
            "resource": context.access_token.resource,
            "scopes": sorted(context.access_token.scopes),
            "project_access_mode": context.principal.delegation.project_access_mode,
            "project_refs": sorted(context.principal.delegation.project_ids),
            "source": _source("get_connection_context"),
            "links": {"connections": f"{PUBLIC_WEB_URL.rstrip('/')}/connections"},
        }


async def list_projects(
    context: MCPPrincipalContext,
    limit: int = 20,
    cursor: str | None = None,
) -> dict:
    require_scope(context, "projects:read")
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        rows = await ProjectService().list_projects(context.principal.user_id, session)
        items = []
        for row in rows:
            data = row.model_dump(mode="json")
            ref = data["project_id"]
            if not context.principal.delegation.allows_project(ref):
                continue
            data.pop("id", None)
            items.append(
                {
                    "ref": f"project:{ref}",
                    "project_ref": ref,
                    "name": data.get("name", ""),
                    "description": data.get("description", ""),
                    "status": data.get("status", ""),
                    "status_code": data.get("status_code", ""),
                    "model_revision": None,
                    "updated_at": data.get("updated_at"),
                    "membership_role": data.get("membership_role"),
                    "source": _source("list_projects", project_ref=ref),
                    "links": {"web": _web_url(ref, None, "overview")},
                }
            )
        page = _page(items, limit, cursor)
        return {
            "items": page["items"],
            "pagination": {
                key: value for key, value in page.items() if key != "items"
            },
            "source": _source("list_projects"),
        }


async def list_branches(
    context: MCPPrincipalContext,
    project_ref: str,
    limit: int = 20,
    cursor: str | None = None,
) -> dict:
    require_scope(context, "versions:read")
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        rows = await session.run_sync(
            lambda db: version_control.list_branches(
                db, project.internal_id, context.principal.user_id
            )
        )
        items = [
            {
                "ref": f"branch:{row.public_id}",
                "branch_ref": row.public_id,
                "project_ref": project.public_id,
                "name": row.name,
                "description": row.description or "",
                "is_default": row.is_default,
                "is_protected": row.is_protected,
                "head_commit_ref": (
                    f"commit:{row.head_commit_public_id}"
                    if row.head_commit_public_id
                    else None
                ),
                "permissions": row.permissions.model_dump(mode="json")
                if row.permissions
                else {},
                "updated_at": _iso(row.updated_at),
                "links": {
                    "web": _web_url(project.public_id, row.public_id, "overview")
                },
            }
            for row in rows
        ]
        page = _page(items, limit, cursor)
        return {
            "items": page["items"],
            "pagination": {
                key: value for key, value in page.items() if key != "items"
            },
            "source": _source("list_branches", project.public_id),
        }


def _flatten_objects(detail: Any) -> list[dict]:
    objects: list[dict] = []

    def add(
        kind: str,
        raw: Any,
        *,
        parent_ref: str | None = None,
        name_key: str = "name",
        description_key: str = "description",
        extra: dict | None = None,
    ) -> str:
        data = raw.model_dump(mode="json")
        logical = data.get("logical_uuid")
        ref = f"{kind}:{logical or data.get('id') or data.get(name_key)}"
        item = {
            "ref": ref,
            "kind": kind,
            "logical_uuid": logical,
            "name": data.get(name_key, ""),
            "description": data.get(description_key, ""),
            "parent_ref": parent_ref,
            "confirmation_status": data.get("confirmation_status"),
            "updated_at": data.get("updated_at"),
        }
        if extra:
            item.update(extra)
        objects.append(item)
        return ref

    for actor in detail.actors:
        add("actor", actor, name_key="actor_name", description_key="actor_description")
    for feature in detail.features:
        feature_ref = add(
            "feature",
            feature,
            name_key="feature_name",
            description_key="feature_description",
        )
        for scenario in feature.scenarios:
            scenario_ref = add(
                "scenario",
                scenario,
                parent_ref=feature_ref,
                name_key="scenario_name",
                description_key="scenario_content",
            )
            for criterion in scenario.acceptance_criteria:
                add(
                    "acceptance_criterion",
                    criterion,
                    parent_ref=scenario_ref,
                    name_key="criterion_content",
                    description_key="criterion_content",
                )
        if feature.scope:
            add(
                "scope",
                feature.scope,
                parent_ref=feature_ref,
                name_key="scope_status",
                description_key="reason",
            )
    for obj in detail.business_objects:
        object_ref = add(
            "business_object",
            obj,
            name_key="business_object_name",
            description_key="business_object_description",
        )
        for attribute in obj.business_object_attributes:
            add(
                "business_object_attribute",
                attribute,
                parent_ref=object_ref,
                name_key="business_object_attribute_name",
                description_key="business_object_attribute_description",
                extra={
                    "attribute_type": attribute.business_object_attribute_type,
                    "example": attribute.business_object_attribute_example,
                },
            )
    for flow in detail.flows:
        flow_ref = add(
            "flow", flow, name_key="flow_name", description_key="flow_description"
        )
        for step in flow.flow_steps:
            add(
                "flow_step",
                step,
                parent_ref=flow_ref,
                name_key="step_name",
                description_key="step_description",
            )
        for transition in flow.transitions:
            add(
                "flow_transition",
                transition,
                parent_ref=flow_ref,
                name_key="label",
                description_key="condition_text",
            )
    for rule in detail.domain_rules:
        add("domain_rule", rule, name_key="title", description_key="statement")
    return objects


def _flatten_state_objects(state: dict) -> list[dict]:
    objects: list[dict] = []

    def add(
        kind: str,
        logical_uuid: str | None,
        name: str,
        description: str = "",
        *,
        parent_ref: str | None = None,
        confirmation_status: str | None = None,
        extra: dict | None = None,
    ) -> str:
        ref = f"{kind}:{logical_uuid or name}"
        item = {
            "ref": ref,
            "kind": kind,
            "logical_uuid": logical_uuid,
            "name": name,
            "description": description,
            "parent_ref": parent_ref,
            "confirmation_status": confirmation_status,
            "updated_at": None,
        }
        if extra:
            item.update(extra)
        objects.append(item)
        return ref

    for actor in state.get("actors", []) or []:
        add(
            "actor",
            actor.get("logical_uuid"),
            actor.get("name", ""),
            actor.get("description", ""),
            confirmation_status=actor.get("confirmation_status"),
        )
    scenario_by_feature: dict[str, list[dict]] = {}
    for scenario in state.get("scenarios", []) or []:
        scenario_by_feature.setdefault(
            scenario.get("feature_logical_uuid"), []
        ).append(scenario)
    scope_by_feature = {
        scope.get("feature_logical_uuid"): scope
        for scope in state.get("scopes", []) or []
    }
    parent_by_child = {
        relation.get("child_feature_logical_uuid"): relation.get(
            "parent_feature_logical_uuid"
        )
        for relation in state.get("feature_relations", []) or []
    }
    for feature in state.get("features", []) or []:
        feature_ref = add(
            "feature",
            feature.get("logical_uuid"),
            feature.get("name", ""),
            feature.get("description", ""),
            parent_ref=(
                f"feature:{parent_by_child[feature.get('logical_uuid')]}"
                if feature.get("logical_uuid") in parent_by_child
                else None
            ),
            confirmation_status=feature.get("confirmation_status"),
        )
        for scenario in scenario_by_feature.get(feature.get("logical_uuid"), []):
            scenario_ref = add(
                "scenario",
                scenario.get("logical_uuid"),
                scenario.get("name", ""),
                scenario.get("content", ""),
                parent_ref=feature_ref,
                confirmation_status=scenario.get("confirmation_status"),
            )
            for criterion in scenario.get("acceptance_criteria", []) or []:
                add(
                    "acceptance_criterion",
                    criterion.get("logical_uuid"),
                    criterion.get("content", ""),
                    criterion.get("content", ""),
                    parent_ref=scenario_ref,
                    confirmation_status=criterion.get("confirmation_status"),
                )
        scope = scope_by_feature.get(feature.get("logical_uuid"))
        if scope:
            add(
                "scope",
                scope.get("logical_uuid"),
                scope.get("status", ""),
                scope.get("reason", ""),
                parent_ref=feature_ref,
                confirmation_status=scope.get("confirmation_status"),
            )
    for obj in state.get("business_objects", []) or []:
        object_ref = add(
            "business_object",
            obj.get("logical_uuid"),
            obj.get("name", ""),
            obj.get("description", ""),
            confirmation_status=obj.get("confirmation_status"),
        )
        for attribute in obj.get("attributes", []) or []:
            add(
                "business_object_attribute",
                attribute.get("logical_uuid"),
                attribute.get("name", ""),
                attribute.get("description", ""),
                parent_ref=object_ref,
                confirmation_status=attribute.get("confirmation_status"),
                extra={
                    "attribute_type": attribute.get("data_type", ""),
                    "example": attribute.get("example", ""),
                },
            )
    for flow in state.get("flows", []) or []:
        flow_ref = add(
            "flow",
            flow.get("logical_uuid"),
            flow.get("name", ""),
            flow.get("description", ""),
            confirmation_status=flow.get("confirmation_status"),
        )
        for step in flow.get("steps", flow.get("flow_steps", [])) or []:
            add(
                "flow_step",
                step.get("logical_uuid"),
                step.get("name", ""),
                step.get("description", ""),
                parent_ref=flow_ref,
                confirmation_status=step.get("confirmation_status"),
            )
        for transition in flow.get("transitions", []) or []:
            add(
                "flow_transition",
                transition.get("logical_uuid"),
                transition.get("label", ""),
                transition.get("condition_text", ""),
                parent_ref=flow_ref,
                confirmation_status=transition.get("confirmation_status"),
            )
    for rule in state.get("domain_rules", []) or []:
        add(
            "domain_rule",
            rule.get("logical_uuid"),
            rule.get("title", ""),
            rule.get("statement", ""),
            confirmation_status=rule.get("confirmation_status"),
        )
    return objects


def _state_counts(state: dict) -> dict:
    features = state.get("features", []) or []
    scenarios = state.get("scenarios", []) or []
    return {
        "actors": len(state.get("actors", []) or []),
        "features": len(features),
        "scenarios": len(scenarios),
        "acceptance_criteria": sum(
            len(scenario.get("acceptance_criteria", []) or [])
            for scenario in scenarios
        ),
        "business_objects": len(state.get("business_objects", []) or []),
        "flows": len(state.get("flows", []) or []),
        "domain_rules": len(state.get("domain_rules", []) or []),
        "findings": 0,
    }


async def _hydrate(
    session,
    principal,
    project_ref: str,
    branch_ref: str | None,
):
    project = await _project(session, principal, project_ref)
    branch = await _branch(session, principal, project, branch_ref)
    hydration = await ProjectService().get_workspace_hydration(
        project.internal_id,
        session,
        branch_ref=branch.branch.public_id,
        user_id=principal.user_id,
    )
    detail = hydration.project_detail
    if detail is None:
        raise MCPToolError("workspace_unavailable", 404, "Workspace is unavailable")
    read_ref = await _workspace_read_ref(session, project, branch)
    return project, branch, hydration, detail, read_ref


async def _load_read(
    session,
    principal,
    project_ref: str,
    branch_ref: str | None,
    read_ref,
):
    project = await _project(session, principal, project_ref)
    parsed = _normalize_read_ref(read_ref)
    if parsed is None:
        branch = await _branch(session, principal, project, branch_ref)
        hydration = await ProjectService().get_workspace_hydration(
            project.internal_id,
            session,
            branch_ref=branch.branch.public_id,
            user_id=principal.user_id,
        )
        detail = hydration.project_detail
        if detail is None:
            raise MCPToolError("workspace_unavailable", 404, "Workspace is unavailable")
        read_ref_payload = await _workspace_read_ref(session, project, branch)
        return project, branch, hydration, detail, read_ref_payload, None
    kind, value = parsed
    if kind == "workspace":
        if branch_ref is not None and branch_ref != value:
            raise MCPToolError(
                "read_ref_conflict",
                400,
                "branch_ref and ReadRef workspace refer to different branches",
            )
        branch = await _branch(session, principal, project, value)
        hydration = await ProjectService().get_workspace_hydration(
            project.internal_id,
            session,
            branch_ref=branch.branch.public_id,
            user_id=principal.user_id,
        )
        detail = hydration.project_detail
        if detail is None:
            raise MCPToolError("workspace_unavailable", 404, "Workspace is unavailable")
        read_ref_payload = await _workspace_read_ref(session, project, branch)
        return project, branch, hydration, detail, read_ref_payload, None
    if branch_ref is not None:
        raise MCPToolError(
            "read_ref_conflict",
            400,
            "branch_ref cannot be combined with a fixed ReadRef",
        )
    state, read_ref_payload = await _historical_read(session, project, kind, value)
    return project, None, None, None, read_ref_payload, state


def _historical_workspace(
    project: ResolvedProject,
    state: dict,
    read_ref: dict,
) -> dict:
    metadata = state.get("project_metadata", {}) or {}
    profile = state.get("project", {}) or {}
    objects = _flatten_state_objects(state)
    branch_ref = read_ref.get("branch_ref")
    return {
        "project": {
            "name": profile.get("name") or project.name,
            "description": profile.get("description", ""),
            "user_requirements": metadata.get("user_requirements", ""),
            "status": "historical",
            "status_code": "historical",
            "unlocked_stages": metadata.get("unlocked_stages", ""),
            "model_revision": 0,
            "head_commit_ref": (
                f"commit:{read_ref.get('public_id')}"
                if read_ref.get("kind") == "commit"
                else None
            ),
            "activity_cursor": f"history:{read_ref.get('kind')}:{read_ref.get('public_id')}",
        },
        "read_ref": read_ref,
        "counts": _state_counts(state),
        "objects": objects,
        "branch_ref": branch_ref,
    }


async def get_workspace_context(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str | None = None,
    include_objects: bool = False,
    read_ref: dict[str, Any] | str | None = None,
) -> dict:
    require_scope(context, "requirements:read")
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project, branch, hydration, detail, read_ref_payload, state = await _load_read(
            session, context.principal, project_ref, branch_ref, read_ref
        )
        if state is not None:
            historical = _historical_workspace(project, state, read_ref_payload)
            historical["project_ref"] = project.public_id
            historical["objects"] = (
                historical["objects"] if include_objects else None
            )
            historical["source"] = _source(
                "get_workspace_context", project.public_id, historical["branch_ref"]
            )
            historical["links"] = {
                "web": _web_url(project.public_id, historical["branch_ref"], "repo")
            }
            return historical
        objects = _flatten_objects(detail)
        return {
            "project_ref": project.public_id,
            "branch_ref": branch.branch.public_id,
            "project": {
                "name": detail.project_name,
                "description": detail.project_description,
                "user_requirements": detail.user_requirements,
                "status": detail.status,
                "status_code": detail.status_code,
                "unlocked_stages": detail.unlocked_stages,
                "model_revision": hydration.model_revision,
                "head_commit_ref": (
                    f"commit:{hydration.head_commit_public_id}"
                    if hydration.head_commit_public_id
                    else None
                ),
                "activity_cursor": hydration.activity_cursor,
            },
            "read_ref": read_ref_payload,
            "counts": {
                "actors": len(detail.actors),
                "features": len(detail.features),
                "scenarios": sum(len(f.scenarios) for f in detail.features),
                "acceptance_criteria": sum(
                    len(s.acceptance_criteria)
                    for f in detail.features
                    for s in f.scenarios
                ),
                "business_objects": len(detail.business_objects),
                "flows": len(detail.flows),
                "domain_rules": len(detail.domain_rules),
                "findings": len(hydration.backend_findings),
            },
            "objects": objects if include_objects else None,
            "source": _source(
                "get_workspace_context", project.public_id, branch.branch.public_id
            ),
            "links": {
                "web": _web_url(project.public_id, branch.branch.public_id, "overview")
            },
        }


async def query_objects(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str | None = None,
    kind: str | None = None,
    query: str | None = None,
    limit: int = 20,
    cursor: str | None = None,
    read_ref: dict[str, Any] | str | None = None,
) -> dict:
    require_scope(context, "requirements:read")
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project, branch, _hydration, detail, read_ref_payload, state = await _load_read(
            session, context.principal, project_ref, branch_ref, read_ref
        )
        items = (
            _flatten_state_objects(state)
            if state is not None
            else _flatten_objects(detail)
        )
        branch_public_id = branch.branch.public_id if branch is not None else None
        if kind:
            items = [item for item in items if item["kind"] == kind]
        if query:
            needle = query.casefold()
            items = [
                item
                for item in items
                if needle in item["name"].casefold()
                or needle in item["description"].casefold()
            ]
        page = _page(items, limit, cursor)
        return {
            "items": page["items"],
            "pagination": {
                key: value for key, value in page.items() if key != "items"
            },
            "read_ref": read_ref_payload,
            "source": _source("query_objects", project.public_id, branch_public_id),
            "links": {
                "web": _web_url(project.public_id, branch_public_id, "what")
            },
        }


async def get_object_context(
    context: MCPPrincipalContext,
    project_ref: str,
    object_ref: str,
    branch_ref: str | None = None,
    read_ref: dict[str, Any] | str | None = None,
) -> dict:
    require_scope(context, "requirements:read")
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project, branch, _hydration, detail, read_ref_payload, state = await _load_read(
            session, context.principal, project_ref, branch_ref, read_ref
        )
        objects = (
            _flatten_state_objects(state)
            if state is not None
            else _flatten_objects(detail)
        )
        branch_public_id = branch.branch.public_id if branch is not None else None
        target = next((item for item in objects if item["ref"] == object_ref), None)
        if target is None:
            raise MCPToolError("object_not_found", 404, "Object ref was not found")
        related = [
            item
            for item in objects
            if item["ref"] != object_ref
            and (
                item.get("parent_ref") == object_ref
                or target.get("parent_ref") == item["ref"]
            )
        ]
        return {
            "object": target,
            "related": related,
            "read_ref": read_ref_payload,
            "source": _source("get_object_context", project.public_id, branch_public_id),
            "links": {
                "web": _web_url(project.public_id, branch_public_id, "what")
            },
        }


async def list_findings(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str | None = None,
    stage: str | None = None,
    view: str = "all",
    limit: int = 20,
    cursor: str | None = None,
    read_ref: dict[str, Any] | str | None = None,
) -> dict:
    require_scope(context, "diagnostics:read")
    parsed = _normalize_read_ref(read_ref)
    if parsed is not None and parsed[0] != "workspace":
        raise MCPToolError(
            "unsupported_read_ref",
            400,
            "Findings require an active workspace ReadRef",
        )
    if parsed is not None and branch_ref not in (None, parsed[1]):
        raise MCPToolError(
            "read_ref_conflict",
            400,
            "branch_ref does not match the workspace ReadRef",
        )
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project, branch, hydration, _detail, read_ref_payload, _state = await _load_read(
            session, context.principal, project_ref, branch_ref, read_ref
        )
        groups = hydration.findings_by_view
        buckets = {
            "issues": groups.issues,
            "next_action": groups.next_action,
            "gate": groups.gate,
            "health": groups.health,
        }
        selected = []
        wanted = buckets if view == "all" else {view: buckets.get(view, [])}
        for bucket, values in wanted.items():
            for finding in values:
                data = finding.model_dump(mode="json")
                if stage and data.get("stage") != stage:
                    continue
                metadata = data.get("metadata") or {}
                selected.append(
                    {
                        "ref": f"finding:{data.get('finding_id')}",
                        "finding_id": data.get("finding_id"),
                        "bucket": bucket,
                        "code": data.get("code"),
                        "title": data.get("title"),
                        "description": data.get("description"),
                        "stage": data.get("stage"),
                        "type": data.get("type"),
                        "severity": data.get("severity"),
                        "source_type": metadata.get("source_type"),
                        "action": metadata.get("action"),
                    }
                )
        page = _page(selected, limit, cursor)
        return {
            "items": page["items"],
            "pagination": {
                key: value for key, value in page.items() if key != "items"
            },
            "read_ref": read_ref_payload,
            "source": _source("list_findings", project.public_id, branch.branch.public_id),
            "links": {
                "web": _web_url(project.public_id, branch.branch.public_id, "what")
            },
        }


async def list_candidates(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str | None = None,
    limit: int = 20,
    cursor: str | None = None,
) -> dict:
    require_scope(context, "requirements:read")
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project, branch, hydration, _detail, read_ref_payload, _state = await _load_read(
            session, context.principal, project_ref, branch_ref, None
        )
        items = []
        for group in hydration.choice_groups:
            data = group.model_dump(mode="json")
            group_ref = data.get("logical_uuid") or data.get("group_id") or data.get("id")
            items.append(
                {
                    "ref": f"choice_group:{group_ref}",
                    "group_ref": f"choice_group:{group_ref}",
                    "kind": data.get("kind"),
                    "status": data.get("status"),
                    "title": data.get("title") or data.get("name"),
                    "choice_count": len(data.get("choices") or []),
                    "created_at": data.get("created_at"),
                }
            )
        page = _page(items, limit, cursor)
        return {
            "items": page["items"],
            "pagination": {
                key: value for key, value in page.items() if key != "items"
            },
            "read_ref": read_ref_payload,
            "source": _source("list_candidates", project.public_id, branch.branch.public_id),
            "links": {
                "web": _web_url(project.public_id, branch.branch.public_id, "what")
            },
        }


def _task_item(task, project) -> dict:
    branch_ref = task.branch_public_id
    return {
        "ref": f"task:{task.stable_public_ref}",
        "task_ref": task.stable_public_ref,
        "project_ref": project.public_id if project else None,
        "branch_ref": branch_ref,
        "type": task.task_type,
        "title": task.title,
        "status": task.status,
        "priority": task.priority,
        "target": {
            "type": task.target_type,
            "logical_uuid": task.target_logical_uuid,
        },
        "assigned_to_user_id": task.assigned_to_user_id,
        "created_by_user_id": task.created_by_user_id,
        "created_at": _iso(task.created_at),
        "updated_at": _iso(task.updated_at),
        "links": {
            "web": _web_url(
                project.public_id if project else "",
                branch_ref,
                "what",
            )
        },
    }


async def list_my_tasks(
    context: MCPPrincipalContext,
    project_ref: str | None = None,
    status: str | None = None,
    role: str | None = None,
    limit: int = 20,
    cursor: str | None = None,
) -> dict:
    require_scope(context, "collaboration:read")
    from backend.database.database import AsyncSessionLocal

    if project_ref is None and not account_aggregate_allowed(
        context.principal.delegation
    ):
        raise MCPToolError(
            "account_scope_restricted",
            403,
            "Account-wide task reads require an all-project delegation",
        )
    async with AsyncSessionLocal() as session:
        project = None
        if project_ref is not None:
            project = await _project(session, context.principal, project_ref)
        tasks, projects = await list_account_tasks(
            session,
            user_id=context.principal.user_id,
            role=role,
            status=status,
            project_public_id=project.public_id if project else None,
        )
        items = [
            _task_item(task, projects.get(task.project_id))
            for task in tasks
            if task.project_id in projects
        ]
        page = _page(items, limit, cursor)
        return {
            "items": page["items"],
            "pagination": {
                key: value for key, value in page.items() if key != "items"
            },
            "source": _source(
                "list_my_tasks", project.public_id if project else None
            ),
        }


async def list_tasks(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str | None = None,
    status: str | None = None,
    limit: int = 20,
    cursor: str | None = None,
) -> dict:
    require_scope(context, "collaboration:read")
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        workspace_id = None
        if branch_ref is not None:
            branch = await _branch(session, context.principal, project, branch_ref)
            workspace_id = branch.workspace.id
        tasks = await list_project_tasks(
            session,
            project_id=project.internal_id,
            workspace_id=workspace_id,
            status=status,
        )
        projects = {project.internal_id: project.access.project}
        items = [_task_item(task, projects.get(task.project_id)) for task in tasks]
        page = _page(items, limit, cursor)
        return {
            "items": page["items"],
            "pagination": {
                key: value for key, value in page.items() if key != "items"
            },
            "source": _source("list_tasks", project.public_id, branch_ref),
        }



async def get_changes(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str | None = None,
    limit: int = 20,
    cursor: str | None = None,
    read_ref: dict[str, Any] | str | None = None,
) -> dict:
    require_scope(context, "versions:read")
    from backend.database.database import AsyncSessionLocal

    parsed = _normalize_read_ref(read_ref)
    cursor_data = _decode_changes_cursor(cursor)
    if parsed is not None and branch_ref not in (None, parsed[1]) and parsed[0] in {
        "workspace",
        "branch",
    }:
        raise MCPToolError(
            "read_ref_conflict",
            400,
            "branch_ref does not match the ReadRef",
        )
    if parsed is not None and parsed[0] == "commit" and branch_ref is not None:
        raise MCPToolError(
            "read_ref_conflict",
            400,
            "branch_ref cannot be combined with a commit ReadRef",
        )
    if parsed is None and cursor_data is not None:
        kind = cursor_data["read_kind"]
        value = cursor_data.get("branch_ref") or cursor_data.get("commit_ref")
        if value is None:
            raise MCPToolError("invalid_cursor", 400, "Cursor has no ReadRef binding")
    elif parsed is not None:
        kind, value = parsed
    else:
        kind, value = "workspace", branch_ref
    if kind in {"workspace", "branch"}:
        effective_branch = branch_ref or value
        if cursor_data is not None and cursor_data.get("branch_ref") not in (
            None,
            effective_branch,
        ):
            raise MCPToolError(
                "cursor_stale",
                409,
                "Cursor is bound to a different branch",
            )
    else:
        effective_branch = None

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        if kind == "commit":
            if cursor_data is not None:
                raise MCPToolError(
                    "cursor_stale",
                    409,
                    "Commit history does not support a moving-page cursor",
                )
            try:
                detail = await session.run_sync(
                    lambda db: version_control.get_commit_detail(
                        db, project.internal_id, value
                    )
                )
            except version_control.CommitNotFoundError as error:
                raise MCPToolError("commit_not_found", 404, str(error)) from error
            _state, read_ref_payload = await _historical_read(
                session, project, "commit", value
            )
            items = [
                {
                    "ref": f"commit:{detail.public_id}",
                    "commit_ref": detail.public_id,
                    "short_id": detail.short_id,
                    "message": detail.message,
                    "author_email": detail.author_email,
                    "created_at": _iso(detail.created_at),
                    "is_merge": detail.is_merge,
                    "parent_refs": [
                        f"commit:{parent}"
                        for parent in detail.parent_public_ids
                    ],
                    "read_ref": read_ref_payload,
                    "links": {
                        "web": _web_url(project.public_id, None, "repo")
                    },
                }
            ]
            return {
                "items": items,
                "pagination": {"limit": 1, "has_more": False, "next_cursor": None},
                "read_ref": read_ref_payload,
                "source": _source("get_changes", project.public_id),
                "links": {"web": _web_url(project.public_id, None, "repo")},
            }

        if kind == "branch":
            branch = await _branch(session, context.principal, project, value)
            _state, read_ref_payload = await _historical_read(
                session, project, "branch", value
            )
            branch_public_id = branch.branch.public_id
            head_commit = read_ref_payload.get("branch_head_public_id")
        else:
            branch = await _branch(
                session, context.principal, project, effective_branch
            )
            read_ref_payload = await _workspace_read_ref(session, project, branch)
            branch_public_id = branch.branch.public_id
            head_commit = read_ref_payload.get("branch_head_public_id")

        if cursor_data is not None:
            expected_head = cursor_data.get("head_commit_public_id")
            if expected_head != head_commit:
                raise MCPToolError(
                    "cursor_stale",
                    409,
                    "The branch HEAD changed since the cursor was issued",
                )
            offset = cursor_data["offset"]
        else:
            offset = 0

        commits = await session.run_sync(
            lambda db: version_control.list_commits(
                db,
                project.internal_id,
                branch_public_id,
                False,
                min(100, max(1, limit)),
                offset,
            )
        )
        items = [
            {
                "ref": f"commit:{commit.public_id}",
                "commit_ref": commit.public_id,
                "short_id": commit.short_id,
                "message": commit.message,
                "author_email": commit.author_email,
                "created_at": _iso(commit.created_at),
                "is_merge": commit.is_merge,
                "parent_refs": [
                    f"commit:{parent}" for parent in commit.parent_public_ids
                ],
                "read_ref": {
                    "kind": "commit",
                    "read_kind": "commit",
                    "public_id": commit.public_id,
                },
                "links": {
                    "web": _web_url(project.public_id, branch_public_id, "repo")
                },
            }
            for commit in commits.commits
        ]
        next_offset = offset + len(items)
        next_cursor = (
            _changes_cursor(
                offset=next_offset,
                kind=kind,
                branch_ref=branch_public_id,
                head_commit_public_id=head_commit,
            )
            if next_offset < commits.total
            else None
        )
        return {
            "items": items,
            "pagination": {
                "limit": commits.limit,
                "has_more": next_offset < commits.total,
                "next_cursor": next_cursor,
            },
            "read_ref": read_ref_payload,
            "source": _source("get_changes", project.public_id, branch_public_id),
            "links": {
                "web": _web_url(project.public_id, branch_public_id, "repo")
            },
        }


async def get_view_link(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str | None = None,
    view: str = "overview",
    object_ref: str | None = None,
) -> dict:
    require_scope(context, "requirements:read")
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        branch = await _branch(session, context.principal, project, branch_ref)
        route = _web_url(project.public_id, branch.branch.public_id, view)
        if object_ref:
            route += f"&object_ref={object_ref}"
        return {
            "project_ref": project.public_id,
            "branch_ref": branch.branch.public_id,
            "object_ref": object_ref,
            "view": view,
            "links": {"web": route},
            "source": _source("get_view_link", project.public_id, branch.branch.public_id),
        }

async def list_merge_requests(
    context: MCPPrincipalContext,
    project_ref: str,
    status: str | None = None,
    limit: int = 20,
    cursor: str | None = None,
) -> dict:
    require_scope(context, "versions:read")
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        offset = _offset(cursor)
        data = await session.run_sync(
            lambda db: version_control.list_merge_requests(
                db,
                project.internal_id,
                status=status,
                limit=max(1, min(100, int(limit))),
                offset=offset,
            )
        )
        items = [
            {
                "ref": f"merge_request:{item.public_id}",
                "mr_ref": item.public_id,
                "title": item.title,
                "status": item.status,
                "source_branch_name": item.source_branch_name,
                "target_branch_name": item.target_branch_name,
                "source_branch_ref": item.source_branch_public_id,
                "target_branch_ref": item.target_branch_public_id,
            }
            for item in data.items
        ]
        next_offset = offset + len(items)
        return {
            "items": items,
            "pagination": {
                "limit": limit,
                "has_more": next_offset < data.total,
                "next_cursor": _cursor(next_offset) if next_offset < data.total else None,
            },
            "project_ref": project.public_id,
            "branch_ref": None,
            "source": _source("list_merge_requests", project.public_id, None),
        }


async def get_project(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str | None = None,
) -> dict:
    require_scope(context, "projects:read")
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        branch = await _branch(session, context.principal, project, branch_ref)
        detail = await ProjectService().get_project_detail(
            project.internal_id,
            session,
            branch_ref=branch.branch.public_id,
            user_id=context.principal.user_id,
        )
        payload = _dump(detail)
        read_ref = await _workspace_read_ref(session, project, branch)
        payload["read_ref"] = read_ref
        return {
            "project": payload,
            "project_ref": project.public_id,
            "branch_ref": branch.branch.public_id,
            "read_ref": read_ref,
            "source": _source("get_project", project.public_id, branch.branch.public_id),
            "links": {
                "web": _web_url(project.public_id, branch.branch.public_id, "overview")
            },
        }


async def list_project_members(
    context: MCPPrincipalContext,
    project_ref: str,
    limit: int = 100,
    cursor: str | None = None,
) -> dict:
    require_scope(context, "projects:read")
    from backend.api.modules.project_lifecycle.public import ProjectMemberService
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        members = await ProjectMemberService().list_members(
            project_id=project.internal_id, session=session
        )
        items = [
            {
                "ref": f"member:{member.id}",
                "member_id": member.id,
                "user_id": member.user_id,
                "email": member.user.email if member.user else None,
                "role": member.role,
                "status": member.status,
                "joined_at": _iso(member.joined_at),
                "created_at": _iso(member.created_at),
                "updated_at": _iso(member.updated_at),
            }
            for member in members
        ]
        page = _page(items, limit, cursor)
        return {
            "items": page["items"],
            "pagination": {k: v for k, v in page.items() if k != "items"},
            "project_ref": project.public_id,
            "source": _source("list_project_members", project.public_id),
        }


async def get_project_configuration(
    context: MCPPrincipalContext,
    project_ref: str,
) -> dict:
    require_scope(context, "projects:read")
    from backend.api.modules.project_configuration.public import (
        GenerationStrategyConfigService,
        ProjectConfigurationService,
    )
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        row = project.access.project
        configuration = await ProjectConfigurationService().get_configuration(
            project_id=project.internal_id,
            project_public_id=project.public_id,
            content_locale=row.content_locale,
            user_id=context.principal.user_id,
            session=session,
        )
        strategies = await GenerationStrategyConfigService().get_for_project(
            project.internal_id, session
        )
        return {
            "project_ref": project.public_id,
            "result": {
                "configuration": _dump(configuration),
                "generation_strategies": _dump(strategies),
            },
            "source": _source("get_project_configuration", project.public_id),
        }


async def get_project_stage(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str | None = None,
) -> dict:
    require_scope(context, "projects:read")
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        branch = await _branch(session, context.principal, project, branch_ref)
        try:
            result = await ProjectService().get_stage_progress(
                project_id=project.internal_id,
                public_project_id=project.public_id,
                session=session,
                branch_ref=branch.branch.public_id,
                user_id=context.principal.user_id,
            )
        except ValueError as error:
            _raise_value_error(error)
        return {
            "project_ref": project.public_id,
            "branch_ref": branch.branch.public_id,
            "result": _dump(result),
            "source": _source("get_project_stage", project.public_id, branch.branch.public_id),
        }


async def list_project_audit_logs(
    context: MCPPrincipalContext,
    project_ref: str,
    actor_user_id: int | None = None,
    actor_type: str | None = None,
    action_type: str | None = None,
    target_type: str | None = None,
    task_id: int | None = None,
    limit: int = 100,
    cursor: str | None = None,
) -> dict:
    require_scope(context, "projects:read")
    from backend.api.modules.project_lifecycle.public import ProjectRequirementsService
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        logs = await ProjectRequirementsService().list_audit_logs(
            project_id=project.internal_id,
            session=session,
            actor_user_id=actor_user_id,
            actor_type=actor_type,
            action_type=action_type,
            target_type=target_type,
            task_id=task_id,
        )
        items = [
            {"ref": f"audit:{entry.id}", **_dump(entry)} for entry in logs
        ]
        page = _page(items, limit, cursor)
        return {
            "items": page["items"],
            "pagination": {k: v for k, v in page.items() if k != "items"},
            "project_ref": project.public_id,
            "source": _source("list_project_audit_logs", project.public_id),
        }


async def list_actors(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str | None = None,
    limit: int = 100,
    cursor: str | None = None,
) -> dict:
    require_scope(context, "requirements:read")
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project, branch, _hydration, detail, read_ref_payload, _state = await _load_read(
            session, context.principal, project_ref, branch_ref, None
        )
        items = []
        for actor in detail.actors:
            data = _dump(actor)
            data["ref"] = f"actor:{data.get('logical_uuid')}"
            data["actor_ref"] = data.get("logical_uuid")
            items.append(data)
        page = _page(items, limit, cursor)
        return {
            "items": page["items"],
            "pagination": {k: v for k, v in page.items() if k != "items"},
            "read_ref": read_ref_payload,
            "project_ref": project.public_id,
            "branch_ref": branch.branch.public_id,
            "source": _source("list_actors", project.public_id, branch.branch.public_id),
        }


async def list_features(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str | None = None,
    limit: int = 100,
    cursor: str | None = None,
) -> dict:
    require_scope(context, "requirements:read")
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project, branch, _hydration, detail, read_ref_payload, _state = await _load_read(
            session, context.principal, project_ref, branch_ref, None
        )
        items = []
        for feature in detail.features:
            data = _dump(feature)
            data["ref"] = f"feature:{data.get('logical_uuid')}"
            data["feature_ref"] = data.get("logical_uuid")
            items.append(data)
        page = _page(items, limit, cursor)
        return {
            "items": page["items"],
            "pagination": {k: v for k, v in page.items() if k != "items"},
            "read_ref": read_ref_payload,
            "project_ref": project.public_id,
            "branch_ref": branch.branch.public_id,
            "source": _source("list_features", project.public_id, branch.branch.public_id),
        }


def _rule_payload(rule) -> dict:
    return {
        "ref": f"rule:{rule.logical_uuid}",
        "rule_ref": rule.logical_uuid,
        "rule_id": rule.id,
        "logical_uuid": rule.logical_uuid,
        "title": rule.title,
        "statement": rule.statement,
        "origin": rule.origin,
        "confirmation_status": rule.confirmation_status,
        "parent_rule_id": rule.parent_rule_id,
        "child_rule_ids": [child.id for child in (rule.child_rules or [])],
        "links": [
            {
                "ref": f"rule_link:{link.logical_uuid}",
                "id": link.id,
                "logical_uuid": link.logical_uuid,
                "target_kind": link.target_kind,
                "target_logical_uuid": link.target_logical_uuid,
                "link_purpose": link.link_purpose,
                "context_text": link.context_text,
                "created_at": _iso(link.created_at),
                "updated_at": _iso(link.updated_at),
            }
            for link in (rule.links or [])
        ],
        "created_at": _iso(rule.created_at),
        "updated_at": _iso(rule.updated_at),
    }


async def list_rules(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str | None = None,
    rule_ref: str | None = None,
    confirmation_status: str | None = None,
    origin: str | None = None,
    limit: int = 100,
    cursor: str | None = None,
) -> dict:
    require_scope(context, "requirements:read")
    from backend.api.modules.requirements_core.public import DomainRuleService
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        branch = await _branch(session, context.principal, project, branch_ref)
        rules, _total = await DomainRuleService().list_rules(
            session=session,
            project_id=project.internal_id,
            workspace_id=branch.workspace.id,
            confirmation_status=confirmation_status,
            origin=origin,
        )
        items = [_rule_payload(rule) for rule in rules]
        read_ref = await _workspace_read_ref(session, project, branch)
        if rule_ref is not None:
            wanted = rule_ref.split(":", 1)[1] if rule_ref.startswith("rule:") else rule_ref
            target = next(
                (item for item in items if item["logical_uuid"] == wanted), None
            )
            if target is None:
                raise MCPToolError("rule_not_found", 404, "Rule ref was not found")
            return {
                "object": target,
                "read_ref": read_ref,
                "project_ref": project.public_id,
                "branch_ref": branch.branch.public_id,
                "source": _source("list_rules", project.public_id, branch.branch.public_id),
            }
        page = _page(items, limit, cursor)
        return {
            "items": page["items"],
            "pagination": {k: v for k, v in page.items() if k != "items"},
            "read_ref": read_ref,
            "project_ref": project.public_id,
            "branch_ref": branch.branch.public_id,
            "source": _source("list_rules", project.public_id, branch.branch.public_id),
        }


async def get_flow(
    context: MCPPrincipalContext,
    project_ref: str,
    flow_ref: str,
    branch_ref: str | None = None,
    view: str = "paths",
    transition_ref: str | None = None,
) -> dict:
    require_scope(context, "requirements:read")
    if view not in {"paths", "object_usage", "transitions", "transition"}:
        raise MCPToolError("unsupported_flow_view", 400, view)
    if view == "transition" and not transition_ref:
        raise MCPToolError(
            "transition_ref_required", 422, "transition_ref is required for view=transition"
        )
    from backend.api.modules.requirements_core.public import (
        FlowObjectUsageService,
        FlowTransitionService,
        PathProjectionService,
    )
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project, branch, _hydration, detail, read_ref_payload, _state = await _load_read(
            session, context.principal, project_ref, branch_ref, None
        )
        wanted_flow = (
            flow_ref.split(":", 1)[1] if flow_ref.startswith("flow:") else flow_ref
        )
        flow = next(
            (item for item in detail.flows if item.logical_uuid == wanted_flow), None
        )
        if flow is None:
            raise MCPToolError("flow_not_found", 404, "Flow ref was not found")
        workspace_id = branch.workspace.id
        if view == "paths":
            result = await PathProjectionService().get_path_projections(
                project.internal_id, flow.flow_id, session, workspace_id
            )
        elif view == "object_usage":
            result = await FlowObjectUsageService().get_flow_object_usage(
                project.internal_id, flow.flow_id, session, workspace_id
            )
        elif view == "transitions":
            result = await FlowTransitionService().list_transitions(
                project.internal_id, flow.flow_id, session, workspace_id
            )
        else:
            wanted_transition = (
                transition_ref.split(":", 1)[1]
                if transition_ref and transition_ref.startswith("flow_transition:")
                else transition_ref
            )
            transition = next(
                (
                    item
                    for item in flow.transitions
                    if item.logical_uuid == wanted_transition
                ),
                None,
            )
            if transition is None:
                raise MCPToolError(
                    "transition_not_found", 404, "Flow transition ref was not found"
                )
            result = await FlowTransitionService().get_transition(
                project.internal_id,
                flow.flow_id,
                transition.transition_id,
                session,
                workspace_id,
            )
        payload = _dump(result)
        return {
            "flow_ref": flow.logical_uuid,
            "project_ref": project.public_id,
            "branch_ref": branch.branch.public_id,
            "view": view,
            "result": payload if isinstance(payload, dict) else {"items": payload},
            "read_ref": read_ref_payload,
            "source": _source("get_flow", project.public_id, branch.branch.public_id),
        }


async def list_notifications(
    context: MCPPrincipalContext,
    limit: int = 50,
    cursor: str | None = None,
) -> dict:
    require_scope(context, "collaboration:read")
    if not account_aggregate_allowed(context.principal.delegation):
        raise MCPToolError(
            "account_scope_restricted",
            403,
            "Account-wide notification reads require an all-project delegation",
        )
    from backend.api.modules.collaboration.public import NotificationService
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        notifications = await NotificationService().list_notifications(
            context.principal.user_id, session
        )
        items = [_dump(item) for item in notifications]
        page = _page(items, limit, cursor)
        return {
            "items": page["items"],
            "pagination": {k: v for k, v in page.items() if k != "items"},
            "source": _source("list_notifications"),
        }


async def get_merge_policy(
    context: MCPPrincipalContext,
    project_ref: str,
) -> dict:
    require_scope(context, "versions:read")
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        row = project.access.project
        return {
            "project_ref": project.public_id,
            "result": {
                "policy": row.merge_policy or "owner_managed",
                "policy_revision": int(row.policy_revision or 1),
            },
            "source": _source("get_merge_policy", project.public_id),
        }


def _int_ref(value: str | int, *prefixes: str) -> int:
    text = str(value)
    for prefix in prefixes:
        if text.startswith(prefix):
            text = text[len(prefix) :]
            break
    if not text.isdigit():
        raise MCPToolError("invalid_ref", 400, f"Invalid numeric reference: {value}")
    return int(text)


async def get_candidate_group(
    context: MCPPrincipalContext,
    project_ref: str,
    group_ref: str,
    branch_ref: str | None = None,
) -> dict:
    require_scope(context, "requirements:read")
    from backend.api.modules.decision_workflow.public import ChoiceService
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        branch = await _branch(session, context.principal, project, branch_ref)
        group_id = _int_ref(group_ref, "choice_group:")
        try:
            group = await ChoiceService().get_choice_group(
                project.internal_id, group_id, session, branch.workspace.id
            )
        except ValueError as error:
            _raise_value_error(error)
        return {
            "object": _dump(group),
            "object_ref": f"choice_group:{group_id}",
            "read_ref": await _workspace_read_ref(session, project, branch),
            "project_ref": project.public_id,
            "branch_ref": branch.branch.public_id,
            "source": _source("get_candidate_group", project.public_id, branch.branch.public_id),
        }


async def preview_candidate(
    context: MCPPrincipalContext,
    project_ref: str,
    choice_ref: str,
    branch_ref: str | None = None,
) -> dict:
    require_scope(context, "requirements:read")
    from backend.application.requirement_candidates import (
        preview_operations_candidate,
    )
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        branch = await _branch(session, context.principal, project, branch_ref)
        choice_id = _int_ref(choice_ref, "choice:")
        result = await preview_operations_candidate(
            session,
            project_id=project.internal_id,
            workspace_id=branch.workspace.id,
            choice_id=choice_id,
        )
        return {
            "result": _dump(result),
            "read_ref": await _workspace_read_ref(session, project, branch),
            "project_ref": project.public_id,
            "branch_ref": branch.branch.public_id,
            "source": _source("preview_candidate", project.public_id, branch.branch.public_id),
        }


async def get_merge_request(
    context: MCPPrincipalContext,
    project_ref: str,
    mr_ref: str,
    view: str = "detail",
) -> dict:
    require_scope(context, "versions:read")
    if view not in {"detail", "preview"}:
        raise MCPToolError("unsupported_merge_request_view", 400, view)
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        try:
            if view == "detail":
                result = await session.run_sync(
                    lambda db: version_control.get_mr_detail(
                        db,
                        project.internal_id,
                        mr_ref,
                        context.principal.user_id,
                    )
                )
            else:
                result = await session.run_sync(
                    lambda db: version_control.get_merge_preview(
                        db, project.internal_id, mr_ref
                    )
                )
        except ValueError as error:
            _raise_value_error(error)
        payload = _dump(result)
        return {
            "merge_request": payload if view == "detail" else None,
            "result": payload if view == "preview" else None,
            "mr_ref": mr_ref,
            "view": view,
            "project_ref": project.public_id,
            "source": _source("get_merge_request", project.public_id),
        }


async def preview_merge_request(
    context: MCPPrincipalContext,
    project_ref: str,
    source_branch_ref: str,
    target_branch_ref: str,
) -> dict:
    require_scope(context, "versions:read")
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        try:
            result = await session.run_sync(
                lambda db: version_control.compute_mr_preview(
                    db,
                    project.internal_id,
                    source_branch_ref,
                    target_branch_ref,
                )
            )
        except ValueError as error:
            _raise_value_error(error)
        return {
            "result": _dump(result),
            "project_ref": project.public_id,
            "source": _source("preview_merge_request", project.public_id),
        }


async def get_diff(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str | None = None,
    base_ref: str | None = None,
    target_ref: str | None = None,
    entity_type: str | None = None,
    change_type: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> dict:
    require_scope(context, "versions:read")
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        try:
            result = await session.run_sync(
                lambda db: version_control.get_diff(
                    db=db,
                    project_id=project.internal_id,
                    base_ref=base_ref,
                    target_ref=target_ref,
                    branch_ref=branch_ref,
                    entity_type=entity_type,
                    change_type=change_type,
                    limit=limit,
                    offset=offset,
                )
            )
        except version_control.CommitNotFoundError as error:
            raise MCPToolError("commit_not_found", 404, str(error)) from error
        except version_control.BranchNotFoundError as error:
            raise MCPToolError("branch_not_found", 404, str(error)) from error
        except version_control.InvalidDiffRefError as error:
            raise MCPToolError("invalid_diff_ref", 400, str(error)) from error
        return {
            "result": _dump(result),
            "project_ref": project.public_id,
            "source": _source("get_diff", project.public_id, branch_ref),
        }


async def get_entity_diff(
    context: MCPPrincipalContext,
    project_ref: str,
    entity_uuid: str,
    branch_ref: str | None = None,
    base_ref: str | None = None,
    target_ref: str | None = None,
) -> dict:
    require_scope(context, "versions:read")
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        try:
            result = await session.run_sync(
                lambda db: version_control.get_entity_diff(
                    db=db,
                    project_id=project.internal_id,
                    entity_uuid=entity_uuid,
                    base_ref=base_ref,
                    target_ref=target_ref,
                    branch_ref=branch_ref,
                )
            )
        except version_control.CommitNotFoundError as error:
            raise MCPToolError("commit_not_found", 404, str(error)) from error
        except version_control.BranchNotFoundError as error:
            raise MCPToolError("branch_not_found", 404, str(error)) from error
        except version_control.InvalidDiffRefError as error:
            raise MCPToolError("invalid_diff_ref", 400, str(error)) from error
        return {
            "result": _dump(result),
            "project_ref": project.public_id,
            "source": _source("get_entity_diff", project.public_id, branch_ref),
        }


async def preview_scope_impact(
    context: MCPPrincipalContext,
    project_ref: str,
    feature_ref: str,
    next_status: str,
    branch_ref: str | None = None,
) -> dict:
    require_scope(context, "versions:read")
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project, branch, _hydration, detail, read_ref_payload, _state = await _load_read(
            session, context.principal, project_ref, branch_ref, None
        )
        wanted = (
            feature_ref.split(":", 1)[1]
            if feature_ref.startswith("feature:")
            else feature_ref
        )
        feature = next(
            (item for item in detail.features if item.logical_uuid == wanted), None
        )
        if feature is None:
            raise MCPToolError("feature_not_found", 404, "Feature ref was not found")
        try:
            result = await ProjectService().preview_scope_impact(
                project_id=project.internal_id,
                feature_id=feature.feature_id,
                next_status=next_status,
                session=session,
                branch_ref=branch.branch.public_id,
                user_id=context.principal.user_id,
            )
        except ValueError as error:
            _raise_value_error(error)
        return {
            "result": _dump(result),
            "read_ref": read_ref_payload,
            "project_ref": project.public_id,
            "branch_ref": branch.branch.public_id,
            "source": _source("preview_scope_impact", project.public_id, branch.branch.public_id),
        }


async def get_branch(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str,
) -> dict:
    require_scope(context, "versions:read")
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        try:
            branch = await session.run_sync(
                lambda db: version_control.get_branch_detail(
                    db, project.internal_id, branch_ref, context.principal.user_id
                )
            )
        except ValueError as error:
            _raise_value_error(error)
        return {
            "object": _dump(branch),
            "branch_ref": branch_ref,
            "project_ref": project.public_id,
            "source": _source("get_branch", project.public_id, branch_ref),
        }


async def get_active_branch(
    context: MCPPrincipalContext,
    project_ref: str,
) -> dict:
    require_scope(context, "versions:read")
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        active_branch = (
            await version_control.get_active_branch_preference_for_member(
                session,
                project_public_id=project_ref,
                user_id=context.principal.user_id,
                delegation=context.principal.delegation,
            )
        )
        return {
            "project_ref": project_ref,
            "result": {
                "project_ref": project_ref,
                "active_branch": active_branch,
            },
            "source": _source("get_active_branch", project_ref),
        }


async def get_task(
    context: MCPPrincipalContext,
    project_ref: str,
    task_ref: str,
) -> dict:
    require_scope(context, "collaboration:read")
    if str(task_ref).strip().isdigit():
        raise MCPToolError(
            "invalid_task_reference",
            400,
            "task_ref must be a stable task reference",
        )
    from backend.api.modules.collaboration.public import list_project_tasks
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        tasks = await list_project_tasks(
            session, project_id=project.internal_id
        )
        target = next(
            (
                task
                for task in tasks
                if task.stable_public_ref == task_ref
                or task.public_ref == task_ref
            ),
            None,
        )
        if target is None:
            raise MCPToolError("task_not_found", 404, "Task was not found")
        item = _task_item(target, project.access.project)
        item.update(
            {
                "description": target.description,
                "decision_source": target.decision_source,
                "content_hash": target.content_hash,
                "completed_by_user_id": target.completed_by_user_id,
            }
        )
        return {
            "object": item,
            "object_ref": f"task:{target.stable_public_ref}",
            "project_ref": project.public_id,
            "branch_ref": target.branch_public_id,
            "source": _source("get_task", project.public_id, target.branch_public_id),
        }


async def get_quality_metrics(
    context: MCPPrincipalContext,
    project_ref: str,
) -> dict:
    require_scope(context, "diagnostics:read")
    from backend.api.modules.diagnosis_quality.public import get_repair_metrics
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        result = await get_repair_metrics(project.internal_id, session)
        return {
            "project_ref": project.public_id,
            "result": _dump(result),
            "source": _source("get_quality_metrics", project.public_id),
        }


async def get_next_suggestion(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str | None = None,
    stage: str = "what",
    view: str = "suggestion",
    execution_ref: str | None = None,
) -> dict:
    require_scope(context, "diagnostics:read")
    if view not in {"suggestion", "status"}:
        raise MCPToolError("unsupported_next_suggestion_view", 400, view)
    from backend.api.modules.diagnosis_quality.public import NextSuggestionService
    from backend.database.database import AsyncSessionLocal
    from backend.mcp.runtime import llm_context_scope

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        branch = await _branch(session, context.principal, project, branch_ref)
        service = NextSuggestionService()
        try:
            if view == "suggestion":
                async with llm_context_scope(
                    context,
                    session,
                    project_id=project.internal_id,
                    require_config=False,
                ):
                    result = await service.get_next_suggestion(
                        project_id=project.internal_id,
                        stage=stage,
                        session=session,
                        workspace_id=branch.workspace.id,
                        public_project_id=project.public_id,
                    )
            else:
                result = await service.get_rediagnose_status(
                    project_id=project.internal_id,
                    stage=stage,
                    session=session,
                    workspace_id=branch.workspace.id,
                    public_project_id=project.public_id,
                    execution_ref=execution_ref,
                )
        except ValueError as error:
            _raise_value_error(error)
        return {
            "result": _dump(result),
            "project_ref": project.public_id,
            "branch_ref": branch.branch.public_id,
            "source": _source(
                "get_next_suggestion", project.public_id, branch.branch.public_id
            ),
        }


async def get_prototype_preview(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str | None = None,
) -> dict:
    require_scope(context, "requirements:read")
    from backend.api.modules.preview_convergence.public import PrototypeGenerationService
    from backend.database.database import AsyncSessionLocal
    from backend.mcp.runtime import llm_context_scope

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        branch = await _branch(session, context.principal, project, branch_ref)
        service = PrototypeGenerationService()
        latest = await service.get_latest_preview(
            project_id=project.internal_id,
            branch_ref=branch.branch.public_id,
            session=session,
            raise_if_missing=False,
        )
        if latest is None:
            return {
                "project_ref": project.public_id,
                "branch_ref": branch.branch.public_id,
                "result": {"exists": False, "project_id": project.public_id},
                "source": _source(
                    "get_prototype_preview", project.public_id, branch.branch.public_id
                ),
            }
        if latest.status == "generating":
            async with llm_context_scope(
                context,
                session,
                project_id=project.internal_id,
                require_config=False,
            ) as llm_ctx:
                service.ensure_generation_running(
                    latest.prototype_id,
                    project.internal_id,
                    llm_context=llm_ctx,
                )
        return {
            "result": _dump(latest),
            "project_ref": project.public_id,
            "branch_ref": branch.branch.public_id,
            "source": _source(
                "get_prototype_preview", project.public_id, branch.branch.public_id
            ),
        }


async def get_ai_session(
    context: MCPPrincipalContext,
    project_ref: str,
    session_id: int,
    include_messages: bool = True,
) -> dict:
    require_scope(context, "requirements:read")
    from backend.api.modules.ai_interaction.public import AIAddSessionService
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        service = AIAddSessionService()
        try:
            info = await service.get_session(session_id=session_id, session=session)
            if info.get("project_id") != project.public_id:
                raise MCPToolError("session_not_found", 404, "AI session was not found")
            messages = []
            if include_messages:
                messages = await service.get_session_messages(
                    session_id=session_id, session=session
                )
        except ValueError as error:
            _raise_value_error(error)
        return {
            "object": info,
            "items": messages,
            "project_ref": project.public_id,
            "source": _source("get_ai_session", project.public_id),
        }


async def get_knowledge_config(context: MCPPrincipalContext) -> dict:
    require_scope(context, "knowledge:read")
    from backend.core.config import KNOWLEDGE_BASE_ENABLED

    return {
        "result": {"enabled": KNOWLEDGE_BASE_ENABLED},
        "source": _source("get_knowledge_config"),
    }


async def list_account_knowledge_documents(
    context: MCPPrincipalContext,
    workspace_id: str,
    limit: int = 100,
    cursor: str | None = None,
) -> dict:
    require_scope(context, "knowledge:read")
    from backend.api.modules.project_knowledge.public import (
        KnowledgeApplicationService,
    )
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        documents = await KnowledgeApplicationService.list_workspace_documents(
            session, context.principal, workspace_id
        )
        items = [_dump(item) for item in documents]
        page = _page(items, limit, cursor)
        return {
            "items": page["items"],
            "pagination": {k: v for k, v in page.items() if k != "items"},
            "source": _source("list_account_knowledge_documents"),
        }


async def list_project_knowledge_documents(
    context: MCPPrincipalContext,
    project_ref: str,
    limit: int = 100,
    cursor: str | None = None,
) -> dict:
    require_scope(context, "knowledge:read")
    from backend.api.modules.project_knowledge.public import (
        KnowledgeApplicationService,
    )
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        documents = await KnowledgeApplicationService.list_project_documents(
            session, context.principal, project.public_id
        )
        items = [_dump(item) for item in documents]
        page = _page(items, limit, cursor)
        return {
            "items": page["items"],
            "pagination": {k: v for k, v in page.items() if k != "items"},
            "project_ref": project.public_id,
            "source": _source("list_project_knowledge_documents", project.public_id),
        }


async def list_project_creation_choices(
    context: MCPPrincipalContext,
    group_id: str | None = None,
    status: str | None = None,
) -> dict:
    require_scope(context, "project.create")
    from backend.api.modules.project_lifecycle.public import (
        ProjectCreationChoiceGroupService,
    )
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        service = ProjectCreationChoiceGroupService()
        if group_id is None:
            if status and status != "open":
                return {
                    "items": [],
                    "pagination": {"limit": 0, "has_more": False, "next_cursor": None},
                    "source": _source("list_project_creation_choices"),
                }
            groups = await service.list_open_choice_groups(
                context.principal.user_id, session
            )
            items = [_dump(group) for group in groups]
            return {
                "items": items,
                "pagination": {"limit": len(items), "has_more": False, "next_cursor": None},
                "source": _source("list_project_creation_choices"),
            }
        try:
            group = await service.get_choice_group(
                group_id, context.principal.user_id, session
            )
        except ValueError as error:
            _raise_value_error(error)
        return {
            "object": _dump(group),
            "object_ref": f"project_creation_choice:{group_id}",
            "source": _source("list_project_creation_choices"),
        }


async def get_activity(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str | None = None,
    after: str | None = None,
    limit: int = 100,
) -> dict:
    require_scope(context, "requirements:read")
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        branch = await _branch(session, context.principal, project, branch_ref)
        try:
            result = await ProjectService().list_activity_events(
                project_id=project.internal_id,
                session=session,
                branch_ref=branch.branch.public_id,
                user_id=context.principal.user_id,
                after=after,
                limit=min(500, max(1, int(limit))),
            )
        except ValueError as error:
            _raise_value_error(error)
        payload = _dump(result)
        events = payload.get("events", [])
        return {
            "items": events,
            "pagination": {
                "limit": limit,
                "has_more": False,
                "next_cursor": payload.get("next_cursor"),
            },
            "result": payload,
            "project_ref": project.public_id,
            "branch_ref": branch.branch.public_id,
            "source": _source("get_activity", project.public_id, branch.branch.public_id),
        }


async def list_jobs(
    context: MCPPrincipalContext,
    project_ref: str,
) -> dict:
    require_scope(context, "requirements:read")
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        result = await ProjectService().list_job_projections(
            project.internal_id,
            project.public_id,
            context.principal.user_id,
            session,
        )
        payload = _dump(result)
        jobs = payload.get("jobs", []) if isinstance(payload, dict) else payload
        return {
            "items": jobs,
            "pagination": {
                "limit": len(jobs),
                "has_more": False,
                "next_cursor": None,
            },
            "result": payload,
            "project_ref": project.public_id,
            "source": _source("list_jobs", project.public_id),
        }


async def get_confirmation_basis(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str | None = None,
) -> dict:
    require_scope(context, "requirements:read")
    from backend.api.modules.collaboration.public import load_confirmation_basis
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        branch = await _branch(session, context.principal, project, branch_ref)
        rows = await load_confirmation_basis(
            session,
            project_id=project.internal_id,
            workspace_id=branch.workspace.id,
        )
        items = [_dump(row) for row in rows]
        return {
            "items": items,
            "pagination": {
                "limit": len(items),
                "has_more": False,
                "next_cursor": None,
            },
            "project_ref": project.public_id,
            "branch_ref": branch.branch.public_id,
            "source": _source(
                "get_confirmation_basis", project.public_id, branch.branch.public_id
            ),
        }


async def get_confirmation_summary(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str | None = None,
) -> dict:
    require_scope(context, "requirements:read")
    from backend.api.modules.collaboration.public import load_confirmation_summary
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        branch = await _branch(session, context.principal, project, branch_ref)
        result = await load_confirmation_summary(
            session,
            project_id=project.internal_id,
            user_id=context.principal.user_id,
            workspace_id=branch.workspace.id,
        )
        return {
            "result": _dump(result),
            "project_ref": project.public_id,
            "branch_ref": branch.branch.public_id,
            "source": _source(
                "get_confirmation_summary",
                project.public_id,
                branch.branch.public_id,
            ),
        }


async def get_projection(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str | None = None,
    read_ref: dict[str, Any] | str | None = None,
    scope: str = "full",
    limit: int | None = None,
    cursor: str | None = None,
) -> dict:
    require_scope(context, "requirements:read")
    parsed_ref = _normalize_read_ref(read_ref)
    from backend.api.modules.project_lifecycle.public import build_shared_projection
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context.principal, project_ref)
        try:
            result = await build_shared_projection(
                session=session,
                project=project.access.project,
                parsed_ref=parsed_ref,
                branch_ref=branch_ref,
                scope=scope,
                limit=limit,
                cursor=cursor,
                user_id=context.principal.user_id,
                project_service=ProjectService(),
            )
        except ValueError as error:
            _raise_value_error(error)
        payload = _dump(result)
        return {
            "result": payload,
            "read_ref": payload.get("read_ref") or payload.get("readRef"),
            "project_ref": project.public_id,
            "branch_ref": branch_ref,
            "source": _source("get_projection", project.public_id, branch_ref),
        }
