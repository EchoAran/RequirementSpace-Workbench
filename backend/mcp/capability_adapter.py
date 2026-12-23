"""MCP adapters for generation, diagnostics and auxiliary business capabilities.

Each function translates protocol arguments into the same public application
service calls used by HTTP routes.  No business state is mutated here.
"""

from __future__ import annotations

import os
from dataclasses import asdict, is_dataclass
from typing import Any

from sqlalchemy import select

from backend.api.modules.version_control import public as version_control
from backend.application.errors import ApplicationError
from backend.database.database import AsyncSessionLocal
from backend.mcp.auth import MCPPrincipalContext, MCPToolError, require_scope
from backend.mcp.runtime import llm_context_scope
from backend.mcp.write_adapter import (
    _Replay,
    _action,
    _project,
    _stable,
    _task_creation_summary,
    apply_changes,
)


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


def _tool_error(error: Exception) -> MCPToolError:
    message = str(error)
    code = message.split(":", 1)[0].strip() or "invalid_request"
    lowered = message.lower()
    if "generation_run_invalidated" in lowered:
        status = 409
    elif "not_found" in lowered or "not found" in lowered:
        status = 404
    elif any(
        token in lowered
        for token in ("already", "conflict", "stale", "mismatch", "drift", "resolved")
    ):
        status = 409
    elif any(
        token in lowered
        for token in (
            "forbidden",
            "not_authorized",
            "permission",
            "read_only",
            "readonly",
            "protected",
            "insufficient_scope",
            "only_",
        )
    ):
        status = 403
    else:
        status = 400
    return MCPToolError(code, status, message)


async def _branch_access(
    session,
    project_internal_id: int,
    branch_ref: str | None,
    user_id: int,
    *,
    require_write: bool = False,
):
    from backend.application.access import resolve_branch_access

    return await resolve_branch_access(
        session,
        project_internal_id,
        branch_ref,
        user_id,
        require_write=require_write,
    )


def _ensure_role(project, allowed: list[str]) -> None:
    from backend.application.access import resolve_allowed_roles

    if project.member_role not in resolve_allowed_roles(allowed):
        raise ApplicationError("insufficient_project_role", 403)


async def _record_draft(session, draft_id: str):
    from backend.api.modules.decision_workflow.public import GenerativeDraftStore

    record = await GenerativeDraftStore.get_record(draft_id, session)
    if record is None:
        raise MCPToolError("draft_not_found", 404, "Draft not found")
    return record


def _connection_id(context: MCPPrincipalContext) -> int | None:
    return (context.access_token.claims or {}).get("connection_internal_id")


def _stable_ref_dict(value: str, default_kind: str | None = None) -> dict:
    if isinstance(value, dict):
        return value
    if not isinstance(value, str) or not value.strip():
        raise MCPToolError("invalid_ref", 400, "Stable reference is required")
    text = value.strip()
    if ":" in text:
        kind, logical_uuid = text.split(":", 1)
    else:
        if default_kind is None:
            raise MCPToolError("invalid_ref", 400, "Reference must be kind:<logical_uuid>")
        kind, logical_uuid = default_kind, text
    if not logical_uuid:
        raise MCPToolError("invalid_ref", 400, "Reference identity is required")
    return {"kind": kind, "logical_uuid": logical_uuid}


def _ref_or_list(values, kind: str | None = None):
    if values is None:
        return None
    if isinstance(values, list):
        return [
            _stable_ref_dict(item, kind) if isinstance(item, str) else item
            for item in values
        ]
    return _stable_ref_dict(values, kind) if isinstance(values, str) else values


async def _workspace_detail(session, project, branch, user_id: int):
    from backend.api.modules.project_lifecycle.public import ProjectService

    hydration = await ProjectService().get_workspace_hydration(
        project.internal_id,
        session,
        branch_ref=branch.branch.public_id,
        user_id=user_id,
    )
    return hydration.project_detail


def _find_by_logical(items, ref: str, kind: str):
    wanted = ref.split(":", 1)[1] if ref.startswith(f"{kind}:") else ref
    return next(
        (item for item in items if getattr(item, "logical_uuid", None) == wanted), None
    )


async def get_shadow_draft(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str | None = None,
    draft_id: str | None = None,
) -> dict:
    require_scope(context, "requirements:read")
    from backend.api.modules.preview_convergence.public import ShadowPreviewService

    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        service = ShadowPreviewService()
        try:
            if draft_id is not None:
                result = await service.get_draft(
                    session,
                    project_id=project.internal_id,
                    branch_ref=branch_ref,
                    user_id=context.principal.user_id,
                    draft_id=draft_id,
                )
            else:
                result = await service.get_active(
                    session,
                    project_id=project.internal_id,
                    branch_ref=branch_ref,
                    user_id=context.principal.user_id,
                )
        except ValueError as error:
            raise _tool_error(error) from error
        return {
            "result": _dump(result),
            "project_ref": project.public_id,
            "source": {
                "system": "mcp",
                "tool": "get_shadow_draft",
                "project_ref": project.public_id,
                "branch_ref": branch_ref,
            },
        }


async def generate_shadow_draft(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str | None = None,
) -> dict:
    require_scope(context, "generation:invoke")
    from backend.api.modules.preview_convergence.public import ShadowPreviewService

    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        _ensure_role(project, ["editor"])
        service = ShadowPreviewService()
        try:
            async with llm_context_scope(
                context, session, project_id=project.internal_id
            ) as llm_ctx:
                result = await service.prepare(
                    session,
                    project_id=project.internal_id,
                    branch_ref=branch_ref,
                    user_id=context.principal.user_id,
                    connection_id=_connection_id(context),
                    llm_context=llm_ctx,
                )
            await session.commit()
        except ValueError as error:
            await session.rollback()
            raise _tool_error(error) from error
        return {
            "result": _dump(result),
            "project_ref": project.public_id,
        }


async def commit_shadow_draft(
    context: MCPPrincipalContext,
    project_ref: str,
    draft_id: str,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "requirements:write")
    from backend.api.modules.preview_convergence.public import ShadowPreviewService

    async def mutate(session, operation, project):
        try:
            await ShadowPreviewService().commit(
                session, project_id=project.internal_id, draft_id=draft_id
            )
        except ValueError as error:
            raise _tool_error(error) from error
        return {"message": "shadow_draft_committed", "draft_id": draft_id}

    result = await _action(
        context,
        action="requirement.shadow.commit",
        project_ref=project_ref,
        branch_ref=None,
        payload={},
        resources={"draft_id": draft_id},
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result)


async def discard_shadow_draft(
    context: MCPPrincipalContext,
    project_ref: str,
    draft_id: str,
    branch_ref: str | None = None,
) -> dict:
    require_scope(context, "requirements:write")
    from backend.api.modules.preview_convergence.public import ShadowPreviewService

    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        _ensure_role(project, ["editor"])
        try:
            await ShadowPreviewService().discard(
                session,
                project_id=project.internal_id,
                branch_ref=branch_ref,
                user_id=context.principal.user_id,
                draft_id=draft_id,
            )
            await session.commit()
        except ValueError as error:
            await session.rollback()
            raise _tool_error(error) from error
        return {"message": "shadow_draft_discarded", "draft_id": draft_id}


async def regenerate_shadow_draft(
    context: MCPPrincipalContext,
    project_ref: str,
    draft_id: str,
    user_feedback: str | None = None,
    branch_ref: str | None = None,
) -> dict:
    require_scope(context, "generation:invoke")
    from backend.api.modules.preview_convergence.public import ShadowPreviewService

    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        _ensure_role(project, ["editor"])
        try:
            async with llm_context_scope(
                context, session, project_id=project.internal_id
            ) as llm_ctx:
                result = await ShadowPreviewService().regenerate(
                    session,
                    project_id=project.internal_id,
                    branch_ref=branch_ref,
                    user_id=context.principal.user_id,
                    draft_id=draft_id,
                    feedback=user_feedback,
                    connection_id=_connection_id(context),
                    llm_context=llm_ctx,
                )
        except ValueError as error:
            await session.rollback()
            raise _tool_error(error) from error
        return {"result": _dump(result), "project_ref": project.public_id}


async def generate_perception_draft(
    context: MCPPrincipalContext,
    kind: str,
    project_ref: str,
    branch_ref: str | None = None,
    perception_job_id: int | None = None,
    draft_id: str | None = None,
    user_feedback: str | None = None,
) -> dict:
    require_scope(context, "generation:invoke")
    if kind not in {"actor", "feature", "scenario", "flow", "acceptance_criteria"}:
        raise MCPToolError("unsupported_perception_kind", 400, kind)
    if draft_id is None and perception_job_id is None:
        raise MCPToolError(
            "perception_job_id_required",
            422,
            "perception_job_id is required when creating a perception draft",
        )
    from backend.api.modules.diagnosis_quality.public import PerceptionSlotFillingService

    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        _ensure_role(project, ["editor"])
        branch = await _branch_access(
            session,
            project.internal_id,
            branch_ref,
            context.principal.user_id,
            require_write=True,
        )
        service = PerceptionSlotFillingService()
        try:
            async with llm_context_scope(
                context, session, project_id=project.internal_id
            ):
                if draft_id is not None:
                    record = await _record_draft(session, draft_id)
                    if record.project_id != project.internal_id:
                        raise MCPToolError("draft_not_found", 404, "Draft not found")
                    result = await service.regenerate_draft(
                        draft_id=draft_id,
                        owner_user_id=record.owner_user_id,
                        session=session,
                        user_feedback=user_feedback,
                        branch_name=branch.branch.name,
                        head_commit_id=branch.branch.head_commit_id,
                        workspace_id=branch.workspace.id,
                    )
                else:
                    method = getattr(service, f"create_{kind}_draft")
                    result = await method(
                        project_id=project.internal_id,
                        owner_user_id=context.principal.user_id,
                        perception_job_id=perception_job_id,
                        session=session,
                        branch_name=branch.branch.name,
                        head_commit_id=branch.branch.head_commit_id,
                        workspace_id=branch.workspace.id,
                    )
            await session.commit()
        except ValueError as error:
            await session.rollback()
            raise _tool_error(error) from error
        return {
            "result": _dump(result),
            "project_ref": project.public_id,
            "branch_ref": branch.branch.public_id,
        }


async def confirm_perception_draft(
    context: MCPPrincipalContext,
    project_ref: str,
    draft_id: str,
    branch_ref: str | None = None,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "requirements:write")
    from backend.api.modules.diagnosis_quality.public import PerceptionSlotFillingService

    async def mutate(session, operation, project):
        branch, _workspace, _permissions = await session.run_sync(
            lambda db: version_control.resolve_branch_context(
                db, project.internal_id, branch_ref, context.principal.user_id
            )
        )
        record = await _record_draft(session, draft_id)
        if record.project_id != project.internal_id:
            raise MCPToolError("draft_not_found", 404, "Draft not found")
        result = await PerceptionSlotFillingService().confirm_draft(
            draft_id=draft_id,
            owner_user_id=record.owner_user_id,
            session=session,
            branch_name=branch.name,
            head_commit_id=branch.head_commit_id,
            workspace_id=operation.target_workspace_id,
        )
        return _dump(result)

    result = await _action(
        context,
        action="perception.slot_filling.confirm",
        project_ref=project_ref,
        branch_ref=branch_ref,
        payload={},
        resources={"draft_id": draft_id},
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result)


async def discard_perception_draft(
    context: MCPPrincipalContext,
    project_ref: str,
    draft_id: str,
) -> dict:
    require_scope(context, "requirements:write")
    from backend.api.modules.diagnosis_quality.public import PerceptionSlotFillingService

    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        _ensure_role(project, ["editor"])
        record = await _record_draft(session, draft_id)
        if record.project_id != project.internal_id:
            raise MCPToolError("draft_not_found", 404, "Draft not found")
        try:
            result = await PerceptionSlotFillingService().discard_draft(
                draft_id=draft_id,
                owner_user_id=record.owner_user_id,
                session=session,
            )
            await session.commit()
        except ValueError as error:
            await session.rollback()
            raise _tool_error(error) from error
        return {"result": _dump(result), "project_ref": project.public_id}


async def ai_explain(
    context: MCPPrincipalContext,
    question: str,
    project_ref: str | None = None,
    branch_ref: str | None = None,
    scope: dict | None = None,
    requirements: str | None = None,
) -> dict:
    require_scope(context, "generation:invoke")
    from backend.api.modules.ai_interaction.public import AIExplainService

    async with AsyncSessionLocal() as session:
        service = AIExplainService()
        project = None
        try:
            if project_ref is None:
                text = (requirements or "").strip()
                if not text:
                    raise MCPToolError(
                        "empty_requirements", 400, "requirements is required without a project"
                    )
                async with llm_context_scope(context, session, project_id=None):
                    result = await service.explain_inline(
                        requirements=text, question=question
                    )
                return {"result": _dump(result)}
            project = await _project(session, context, project_ref)
            if scope is None:
                raise MCPToolError("scope_required", 400, "scope is required for a project")
            async with llm_context_scope(
                context, session, project_id=project.internal_id
            ):
                result = await service.explain(
                    project_id=project.internal_id,
                    scope=scope,
                    question=question,
                    db_session=session,
                    branch_name=branch_ref,
                )
        except ValueError as error:
            raise _tool_error(error) from error
        return {
            "result": _dump(result),
            "project_ref": project.public_id if project_ref else None,
        }


async def create_ai_session(
    context: MCPPrincipalContext,
    project_ref: str,
    target_type: str,
    anchor: dict | None = None,
    branch_ref: str | None = None,
) -> dict:
    require_scope(context, "generation:invoke")
    from backend.api.modules.ai_interaction.public import AIAddSessionService

    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        _ensure_role(project, ["editor"])
        try:
            result = await AIAddSessionService().create_session(
                project_id=project.public_id,
                target_type=target_type,
                anchor=anchor or {},
                session=session,
                owner_user_id=context.principal.user_id,
                branch_name=branch_ref,
            )
            await session.commit()
        except ValueError as error:
            await session.rollback()
            raise _tool_error(error) from error
        return {"result": _dump(result), "project_ref": project.public_id}


async def send_ai_message(
    context: MCPPrincipalContext,
    project_ref: str,
    session_id: int,
    content: str,
    branch_ref: str | None = None,
) -> dict:
    require_scope(context, "generation:invoke")
    from backend.api.modules.ai_interaction.public import AIAddSessionService

    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        _ensure_role(project, ["editor"])
        service = AIAddSessionService()
        try:
            info = await service.get_session(session_id=session_id, session=session)
            if info.get("project_id") != project.public_id:
                raise MCPToolError("session_not_found", 404, "AI session was not found")
            async with llm_context_scope(
                context, session, project_id=project.internal_id
            ):
                result = await service.append_user_message(
                    session_id=session_id,
                    content=content,
                    db_session=session,
                    branch_name=branch_ref,
                )
            await session.commit()
        except ValueError as error:
            await session.rollback()
            raise _tool_error(error) from error
        return {"result": _dump(result), "project_ref": project.public_id}


async def generate_ai_draft(
    context: MCPPrincipalContext,
    project_ref: str,
    session_id: int,
    branch_ref: str | None = None,
) -> dict:
    require_scope(context, "generation:invoke")
    from backend.api.modules.ai_interaction.public import AIAddSessionService

    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        _ensure_role(project, ["editor"])
        service = AIAddSessionService()
        try:
            info = await service.get_session(session_id=session_id, session=session)
            if info.get("project_id") != project.public_id:
                raise MCPToolError("session_not_found", 404, "AI session was not found")
            async with llm_context_scope(
                context, session, project_id=project.internal_id
            ):
                result = await service.generate_draft(
                    session_id=session_id,
                    owner_user_id=context.principal.user_id,
                    db_session=session,
                    branch_name=branch_ref,
                )
            await session.commit()
        except ValueError as error:
            await session.rollback()
            raise _tool_error(error) from error
        return {"result": _dump(result), "project_ref": project.public_id}


async def confirm_ai_object_draft(
    context: MCPPrincipalContext,
    project_ref: str,
    draft_id: str,
    branch_ref: str | None = None,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "requirements:write")
    from backend.api.modules.ai_interaction.public import AIAddSessionService

    async def mutate(session, operation, project):
        record = await _record_draft(session, draft_id)
        if record.project_id != project.internal_id:
            raise MCPToolError("draft_not_found", 404, "Draft not found")
        result = await AIAddSessionService().confirm_draft(
            draft_id=draft_id,
            db_session=session,
            owner_user_id=record.owner_user_id,
            workspace_id=operation.target_workspace_id,
        )
        return _dump(result)

    result = await _action(
        context,
        action="requirement.ai_add.confirm",
        project_ref=project_ref,
        branch_ref=branch_ref,
        payload={},
        resources={"draft_id": draft_id},
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result)


async def discard_ai_object_draft(
    context: MCPPrincipalContext,
    project_ref: str,
    draft_id: str,
) -> dict:
    require_scope(context, "requirements:write")
    from backend.api.modules.ai_interaction.public import AIAddSessionService

    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        _ensure_role(project, ["editor"])
        record = await _record_draft(session, draft_id)
        if record.project_id != project.internal_id:
            raise MCPToolError("draft_not_found", 404, "Draft not found")
        try:
            result = await AIAddSessionService().discard_draft(
                draft_id=draft_id,
                db_session=session,
                owner_user_id=record.owner_user_id,
            )
            await session.commit()
        except ValueError as error:
            await session.rollback()
            raise _tool_error(error) from error
        return {"result": _dump(result), "project_ref": project.public_id}


async def _head_public_id(
    session, project_id: int, branch_ref: str, user_id: int
) -> str:
    public_id = await version_control.resolve_branch_head_public_id(
        session,
        project_id=project_id,
        branch_ref=branch_ref,
        user_id=user_id,
        required=True,
    )
    if public_id is None:
        raise MCPToolError("branch_head_missing", 409, "branch_head_missing")
    return public_id


def _rewrite_issue_resolution(
    result: dict, project_public_id: str, project_internal_id: int
) -> dict:
    if "project_id" in result:
        result["project_id"] = project_public_id
    action = result.get("action")
    if isinstance(action, dict):
        if isinstance(action.get("route"), str):
            action["route"] = action["route"].replace(
                f"/projects/{project_internal_id}",
                f"/projects/{project_public_id}",
            )
        payload = action.get("payload")
        if isinstance(payload, dict):
            if payload.get("project_id") == project_internal_id:
                payload["project_id"] = project_public_id
            draft = payload.get("draft")
            if (
                isinstance(draft, dict)
                and draft.get("project_id") == project_internal_id
            ):
                draft["project_id"] = project_public_id
    draft = result.get("draft")
    if isinstance(draft, dict) and draft.get("project_id") == project_internal_id:
        draft["project_id"] = project_public_id
    return result


async def resolve_issue(
    context: MCPPrincipalContext,
    project_ref: str,
    issue_code: str,
    branch_ref: str | None = None,
    stage: str | None = None,
    target: dict | None = None,
    metadata: dict | None = None,
    issue_id: str | None = None,
) -> dict:
    require_scope(context, "diagnostics:write")
    from backend.api.modules.diagnosis_quality.public import IssueRepairService

    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        branch = await _branch_access(
            session,
            project.internal_id,
            branch_ref,
            context.principal.user_id,
            require_write=True,
        )
        metadata_payload = dict(metadata or {})
        if issue_id:
            metadata_payload["issue_id"] = issue_id
        try:
            async with llm_context_scope(
                context, session, project_id=project.internal_id
            ):
                result = await IssueRepairService().resolve(
                    project_id=project.internal_id,
                    issue_code=issue_code,
                    stage=stage,
                    target=target,
                    metadata=metadata_payload,
                    session=session,
                    workspace_id=branch.workspace.id,
                    branch_name=branch.branch.name,
                    head_commit_id=await _head_public_id(
                        session,
                        project.internal_id,
                        branch.branch.public_id,
                        context.principal.user_id,
                    ),
                )
            await session.commit()
        except ValueError as error:
            await session.rollback()
            raise _tool_error(error) from error
        result = _rewrite_issue_resolution(
            dict(result), project.public_id, project.internal_id
        )
        return {
            "result": result,
            "project_ref": project.public_id,
            "branch_ref": branch.branch.public_id,
        }


async def confirm_issue_repair_draft(
    context: MCPPrincipalContext,
    project_ref: str,
    draft_id: str,
    branch_ref: str | None = None,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "diagnostics:write")
    from backend.api.modules.diagnosis_quality.public import IssueRepairDraftService

    async def mutate(session, operation, project):
        branch, _workspace, _permissions = await session.run_sync(
            lambda db: version_control.resolve_branch_context(
                db, project.internal_id, branch_ref, context.principal.user_id
            )
        )
        try:
            result = await IssueRepairDraftService().confirm_draft(
                project_id=project.internal_id,
                draft_id=draft_id,
                session=session,
                workspace_id=operation.target_workspace_id,
                branch_name=branch.name,
                head_commit_id=await _head_public_id(
                    session,
                    project.internal_id,
                    branch.public_id,
                    context.principal.user_id,
                ),
            )
        except ValueError as error:
            raise _tool_error(error) from error
        return _dump(result)

    result = await _action(
        context,
        action="requirement.issue_repair.confirm",
        project_ref=project_ref,
        branch_ref=branch_ref,
        payload={},
        resources={"draft_id": draft_id},
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result)


async def discard_issue_repair_draft(
    context: MCPPrincipalContext,
    project_ref: str,
    draft_id: str,
    branch_ref: str | None = None,
) -> dict:
    require_scope(context, "diagnostics:write")
    from backend.api.modules.diagnosis_quality.public import IssueRepairDraftService

    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        await _branch_access(
            session,
            project.internal_id,
            branch_ref,
            context.principal.user_id,
            require_write=True,
        )
        try:
            result = await IssueRepairDraftService().discard_draft(
                project_id=project.internal_id,
                draft_id=draft_id,
                session=session,
            )
            await session.commit()
        except ValueError as error:
            await session.rollback()
            raise _tool_error(error) from error
        return {"result": _dump(result), "project_ref": project.public_id}


async def regenerate_issue_repair_draft(
    context: MCPPrincipalContext,
    project_ref: str,
    draft_id: str,
    branch_ref: str | None = None,
) -> dict:
    require_scope(context, "generation:invoke")
    from backend.api.modules.diagnosis_quality.public import IssueRepairDraftService

    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        branch = await _branch_access(
            session,
            project.internal_id,
            branch_ref,
            context.principal.user_id,
            require_write=True,
        )
        try:
            async with llm_context_scope(
                context, session, project_id=project.internal_id
            ):
                result = await IssueRepairDraftService().regenerate_draft(
                    project_id=project.internal_id,
                    draft_id=draft_id,
                    session=session,
                    workspace_id=branch.workspace.id,
                    branch_name=branch.branch.name,
                    head_commit_id=await _head_public_id(
                        session,
                        project.internal_id,
                        branch.branch.public_id,
                        context.principal.user_id,
                    ),
                )
            await session.commit()
        except ValueError as error:
            await session.rollback()
            raise _tool_error(error) from error
        return {
            "result": _dump(result),
            "project_ref": project.public_id,
            "branch_ref": branch.branch.public_id,
        }


async def rediagnose_next_suggestion(
    context: MCPPrincipalContext,
    project_ref: str,
    stage: str,
    branch_ref: str | None = None,
) -> dict:
    require_scope(context, "generation:invoke")
    from backend.api.modules.diagnosis_quality.public import (
        rediagnose_next_suggestion_command,
    )
    from backend.core.actor_context import ActorContext
    from backend.mcp.runtime import MCPBackgroundTaskScheduler

    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        scheduler = MCPBackgroundTaskScheduler()
        try:
            async with llm_context_scope(
                context, session, project_id=project.internal_id
            ):
                result = await rediagnose_next_suggestion_command(
                    session=session,
                    project_public_id=project.public_id,
                    branch_ref=branch_ref,
                    stage=stage,
                    user_id=context.principal.user_id,
                    background_tasks=scheduler,
                    delegated_connection_id=_connection_id(context),
                    delegation=context.principal.delegation,
                    actor=ActorContext.user(context.principal.user_id),
                )
            await session.commit()
            scheduler.start()
        except ValueError as error:
            await session.rollback()
            raise _tool_error(error) from error
        return {
            "result": _dump(result),
            "project_ref": project.public_id,
            "branch_ref": branch_ref,
        }


async def generate_prototype_preview(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str | None = None,
    force_regenerate: bool = True,
) -> dict:
    require_scope(context, "generation:invoke")
    from backend.api.modules.preview_convergence.public import PrototypeGenerationService

    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        _ensure_role(project, ["editor"])
        branch = await _branch_access(
            session,
            project.internal_id,
            branch_ref,
            context.principal.user_id,
            require_write=False,
        )
        try:
            async with llm_context_scope(
                context, session, project_id=project.internal_id
            ) as llm_ctx:
                result = await PrototypeGenerationService().start_generation(
                    project_id=project.internal_id,
                    force_regenerate=force_regenerate,
                    branch_ref=branch.branch.public_id,
                    requested_by_user_id=context.principal.user_id,
                    requested_by_connection_id=_connection_id(context),
                    llm_context=llm_ctx,
                )
        except ValueError as error:
            await session.rollback()
            raise _tool_error(error) from error
        return {
            "result": _dump(result),
            "project_ref": project.public_id,
            "branch_ref": branch.branch.public_id,
        }


async def export_spl_semantic(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str | None = None,
) -> dict:
    require_scope(context, "exports:read", "generation:invoke")
    if os.getenv("SPL_SEMANTIC_EXPORT_ENABLED", "true").lower() == "false":
        raise MCPToolError(
            "spl_export_semantic_disabled", 400, "spl_export_semantic_disabled"
        )
    from backend.api.modules.project_lifecycle.public import ProjectService

    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        branch = await _branch_access(
            session,
            project.internal_id,
            branch_ref,
            context.principal.user_id,
        )
        try:
            async with llm_context_scope(
                context, session, project_id=project.internal_id
            ) as llm_ctx:
                content = await ProjectService().export_project_spl_semantic(
                    project_id=project.internal_id,
                    session=session,
                    llm_ctx=llm_ctx,
                    branch_ref=branch.branch.name,
                    user_id=context.principal.user_id,
                )
        except ValueError as error:
            raise _tool_error(error) from error
        return {
            "format": "spl_semantic",
            "content": content,
            "media_type": "text/plain",
            "project_ref": project.public_id,
            "branch_ref": branch.branch.public_id,
        }


async def generate_project_creation_draft(
    context: MCPPrincipalContext,
    user_requirements: str,
    draft_id: str | None = None,
    user_feedback: str | None = None,
    project_name: str | None = None,
    project_description: str | None = None,
    knowledge_workspace_id: str | None = None,
) -> dict:
    require_scope(context, "generation:invoke", "project.create")
    from backend.api.modules.project_lifecycle.public import ProjectCreationService

    async with AsyncSessionLocal() as session:
        try:
            if draft_id is not None:
                service = ProjectCreationService()
                access = await service.resolve_draft_access_for_user(
                    draft_id,
                    user_id=context.principal.user_id,
                    session=session,
                    delegation=context.principal.delegation,
                )
                async with llm_context_scope(
                    context, session, project_id=access.project_id
                ):
                    result = await service.regenerate_draft_for_user(
                        draft_id,
                        user_id=context.principal.user_id,
                        user_feedback=user_feedback,
                        session=session,
                        delegation=context.principal.delegation,
                    )
            else:
                async with llm_context_scope(context, session, project_id=None):
                    result = await ProjectCreationService().create_draft(
                        user_requirements=user_requirements,
                        owner_user_id=context.principal.user_id,
                        session=session,
                        project_name=project_name,
                        project_description=project_description,
                        knowledge_workspace_id=knowledge_workspace_id,
                    )
            await session.commit()
        except ValueError as error:
            await session.rollback()
            raise _tool_error(error) from error
        return {"result": _dump(result)}


async def generate_project_creation_choice(
    context: MCPPrincipalContext,
    user_requirements: str,
    candidate_count: int | None = None,
    user_feedback: str | None = None,
    knowledge_workspace_id: str | None = None,
) -> dict:
    require_scope(context, "generation:invoke", "project.create")
    from backend.api.modules.project_lifecycle.public import (
        ProjectCreationChoiceGroupService,
    )

    async with AsyncSessionLocal() as session:
        try:
            async with llm_context_scope(context, session, project_id=None):
                result = await ProjectCreationChoiceGroupService().create_choice_group(
                    user_requirements=user_requirements,
                    owner_user_id=context.principal.user_id,
                    candidate_count=candidate_count,
                    user_feedback=user_feedback,
                    session=session,
                    knowledge_workspace_id=knowledge_workspace_id,
                )
            await session.commit()
        except ValueError as error:
            await session.rollback()
            raise _tool_error(error) from error
        return {"result": _dump(result)}


async def interview_project_chat(
    context: MCPPrincipalContext,
    messages: list[dict] | None = None,
) -> dict:
    require_scope(context, "generation:invoke", "project.create")
    from backend.api.modules.project_lifecycle.public import ProjectInterviewService

    async with AsyncSessionLocal() as session:
        try:
            async with llm_context_scope(context, session, project_id=None):
                result = await ProjectInterviewService().chat(messages or [])
        except ValueError as error:
            raise _tool_error(error) from error
        return {"result": _dump(result)}


async def complete_project_interview(
    context: MCPPrincipalContext,
    name: str,
    user_requirements: str,
    description: str = "",
) -> dict:
    require_scope(context, "generation:invoke", "project.create")
    from backend.api.modules.project_lifecycle.public import ProjectCreationService

    async with AsyncSessionLocal() as session:
        try:
            async with llm_context_scope(context, session, project_id=None):
                draft = await ProjectCreationService().create_draft(
                    user_requirements=user_requirements,
                    owner_user_id=context.principal.user_id,
                    session=session,
                    project_name=name,
                    project_description=description,
                )
            await session.commit()
        except ValueError as error:
            await session.rollback()
            raise _tool_error(error) from error
        return {
            "result": {
                "draft_id": draft.get("draft_id", ""),
                "project_preview": draft.get("project_preview", {}),
                "actors": draft.get("actors", []),
                "features": draft.get("features", []),
                "message": "draft_created",
            }
        }


async def refine_requirements_text(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str | None = None,
    user_feedback: str | None = None,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "generation:invoke")
    from backend.api.modules.project_lifecycle.public import ProjectRequirementsService
    from backend.core.actor_context import ActorContext

    async def mutate(session, operation, project):
        try:
            async with llm_context_scope(
                context, session, project_id=project.internal_id
            ):
                response = await ProjectRequirementsService().refine_user_requirements(
                    project_id=project.internal_id,
                    user_feedback=user_feedback,
                    actor=ActorContext.ai(user_id=context.principal.user_id),
                    session=session,
                    workspace_id=operation.target_workspace_id,
                )
        except ValueError as error:
            raise _tool_error(error) from error
        return _dump(response)

    result = await _action(
        context,
        action="requirement.document.update",
        project_ref=project_ref,
        branch_ref=branch_ref,
        payload={"user_feedback": user_feedback},
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result)


async def refine_flow(
    context: MCPPrincipalContext,
    project_ref: str,
    target_kind: str,
    target_ref: str,
    branch_ref: str | None = None,
    focus_text: str | None = None,
    candidate_count: int = 3,
    source_finding_id: str | int | None = None,
) -> dict:
    require_scope(context, "generation:invoke")
    if target_kind not in {"flow", "flow_step"}:
        raise MCPToolError("unsupported_refinement_target", 400, target_kind)
    from backend.api.modules.decision_workflow.public import GenerationChoiceService

    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        branch = await _branch_access(
            session,
            project.internal_id,
            branch_ref,
            context.principal.user_id,
            require_write=True,
        )
        detail = await _workspace_detail(
            session, project, branch, context.principal.user_id
        )
        if target_kind == "flow":
            target = _find_by_logical(detail.flows, target_ref, "flow")
            target_id = target.flow_id if target else None
        else:
            target_id = None
            for flow in detail.flows:
                step = _find_by_logical(flow.flow_steps, target_ref, "flow_step")
                if step is not None:
                    target_id = step.step_id
                    break
        if target_id is None:
            raise MCPToolError("target_not_found", 404, "Refinement target was not found")
        try:
            async with llm_context_scope(
                context, session, project_id=project.internal_id
            ):
                result = await GenerationChoiceService().create_choice_group(
                    project_id=project.internal_id,
                    generation_type="flow_refinement",
                    candidate_count=candidate_count,
                    session=session,
                    target={
                        "target_kind": target_kind,
                        "target_id": target_id,
                        "source_finding_id": source_finding_id,
                    },
                    user_feedback=focus_text,
                    workspace_id=branch.workspace.id,
                )
            await session.commit()
        except ValueError as error:
            await session.rollback()
            raise _tool_error(error) from error
        return {
            "result": _dump(result),
            "project_ref": project.public_id,
            "branch_ref": branch.branch.public_id,
        }


async def generate_requirement_draft(
    context: MCPPrincipalContext,
    kind: str,
    project_ref: str | None = None,
    branch_ref: str | None = None,
    mode: str = "create",
    draft_id: str | None = None,
    user_requirements: str | None = None,
    user_feedback: str | None = None,
    feature_ref: str | None = None,
    actor_ref: str | None = None,
    scenario_ref: str | None = None,
    scenario_refs: list[str] | None = None,
) -> dict:
    require_scope(context, "generation:invoke")
    if kind not in {
        "actor",
        "feature",
        "flow",
        "scenario",
        "acceptance_criteria",
        "scope",
    }:
        raise MCPToolError("unsupported_generation_kind", 400, kind)
    if mode not in {"create", "regenerate"}:
        raise MCPToolError("unsupported_generation_mode", 400, mode)
    from backend.api.modules.requirements_core.public import (
        AcceptanceCriteriaGenerationService,
        ActorGenerationService,
        FeatureGenerationService,
        FlowGenerationService,
        ScenarioGenerationService,
        ScopeGenerationService,
        authorize_scope_draft_create,
        create_scope_draft,
        regenerate_scope_draft,
    )

    service_classes = {
        "actor": ActorGenerationService,
        "feature": FeatureGenerationService,
        "flow": FlowGenerationService,
        "scenario": ScenarioGenerationService,
        "acceptance_criteria": AcceptanceCriteriaGenerationService,
        "scope": ScopeGenerationService,
    }
    service = service_classes[kind]()

    async def _commit_stage():
        await session.commit()

    async with AsyncSessionLocal() as session:
        project = None
        branch = None
        if project_ref is not None:
            project = await _project(session, context, project_ref)
        try:
            if kind == "scope":
                # Scope single-draft generation/re-generation shares the same
                # application commands, current-principal authorization,
                # publish recheck and workspace metadata activity as HTTP.
                try:
                    if mode == "regenerate":
                        if project is None or draft_id is None:
                            raise MCPToolError(
                                "draft_id_required",
                                422,
                                "project_ref and draft_id are required",
                            )
                        async with llm_context_scope(
                            context, session, project_id=project.internal_id
                        ):
                            result = await regenerate_scope_draft(
                                session,
                                actor_user_id=context.principal.user_id,
                                draft_id=draft_id,
                                user_feedback=user_feedback,
                                commit_stage=_commit_stage,
                                branch_ref=branch_ref,
                                project_internal_id=project.internal_id,
                                delegation=context.principal.delegation,
                                access_token=context.access_token.token,
                            )
                        await session.commit()
                        return {"result": _dump(result), "replayed": False}
                    if project is None:
                        raise MCPToolError(
                            "project_ref_required",
                            422,
                            "project_ref is required for this kind",
                        )
                    scope_access = await authorize_scope_draft_create(
                        session,
                        actor_user_id=context.principal.user_id,
                        project_ref=project.public_id,
                        branch_ref=branch_ref,
                        delegation=context.principal.delegation,
                    )
                    async with llm_context_scope(
                        context, session, project_id=scope_access.project.id
                    ):
                        result = await create_scope_draft(
                            session,
                            access=scope_access,
                            commit_stage=_commit_stage,
                            access_token=context.access_token.token,
                        )
                    await session.commit()
                    return {
                        "result": _dump(result),
                        "project_ref": scope_access.project.public_id,
                        "branch_ref": scope_access.branch.public_id,
                        "kind": kind,
                        "mode": mode,
                    }
                except ApplicationError:
                    await session.rollback()
                    raise
                except MCPToolError:
                    await session.rollback()
                    raise
                except ValueError as error:
                    await session.rollback()
                    raise _tool_error(error) from error
                except Exception as error:
                    await session.rollback()
                    raise _tool_error(error) from error
            if mode == "regenerate":
                if project is None or draft_id is None:
                    raise MCPToolError(
                        "draft_id_required", 422, "project_ref and draft_id are required"
                    )
                _ensure_role(project, ["editor"])
                record = await _record_draft(session, draft_id)
                if record.project_id != project.internal_id:
                    raise MCPToolError("draft_not_found", 404, "Draft not found")
                expected_type = "acceptance_criteria" if kind == "acceptance_criteria" else kind
                if record.draft_type != expected_type:
                    raise MCPToolError(
                        "draft_type_mismatch", 400, "Draft type does not match kind"
                    )
                async with llm_context_scope(
                    context, session, project_id=project.internal_id
                ):
                    if kind == "scope":
                        result = await service.regenerate_draft(
                            draft_id=draft_id,
                            owner_user_id=record.owner_user_id,
                            user_feedback=user_feedback,
                            session=session,
                            commit_stage=_commit_stage,
                        )
                    else:
                        result = await service.regenerate_draft(
                            draft_id=draft_id,
                            owner_user_id=record.owner_user_id,
                            user_feedback=user_feedback,
                            session=session,
                        )
                await session.commit()
                return {"result": _dump(result), "replayed": False}

            if kind == "actor" and project_ref is None:
                text = (user_requirements or "").strip()
                if not text:
                    raise MCPToolError(
                        "empty_requirements", 400, "user_requirements is required"
                    )
                async with llm_context_scope(context, session, project_id=None):
                    result = await ActorGenerationService().generate_inline(
                        user_requirements=text, user_feedback=user_feedback
                    )
                return {"result": _dump(result), "replayed": False}

            if project is None:
                raise MCPToolError(
                    "project_ref_required", 422, "project_ref is required for this kind"
                )
            branch = await _branch_access(
                session,
                project.internal_id,
                branch_ref,
                context.principal.user_id,
                require_write=True,
            )
            detail = None
            async with llm_context_scope(
                context, session, project_id=project.internal_id
            ):
                if kind == "actor":
                    result = await service.create_draft(
                        project_id=project.internal_id,
                        owner_user_id=context.principal.user_id,
                        session=session,
                        branch_name=branch.branch.name,
                        head_commit_id=branch.branch.head_commit_id,
                        workspace_id=branch.workspace.id,
                    )
                elif kind in {"feature", "flow"}:
                    result = await service.create_draft(
                        project_id=project.internal_id,
                        owner_user_id=context.principal.user_id,
                        session=session,
                        branch_name=branch.branch.name,
                        head_commit_id=branch.branch.head_commit_id,
                        workspace_id=branch.workspace.id,
                    )
                elif kind == "scenario":
                    if feature_ref is None:
                        result = await service.create_full_draft(
                            project_id=project.internal_id,
                            owner_user_id=context.principal.user_id,
                            session=session,
                            branch_name=branch.branch.name,
                            head_commit_id=branch.branch.head_commit_id,
                            workspace_id=branch.workspace.id,
                        )
                    else:
                        detail = await _workspace_detail(
                            session, project, branch, context.principal.user_id
                        )
                        feature = _find_by_logical(
                            detail.features, feature_ref, "feature"
                        )
                        if feature is None:
                            raise MCPToolError(
                                "feature_not_found", 404, "Feature ref was not found"
                            )
                        if actor_ref is not None:
                            actor = _find_by_logical(
                                detail.actors, actor_ref, "actor"
                            )
                            if actor is None:
                                raise MCPToolError(
                                    "actor_not_found", 404, "Actor ref was not found"
                                )
                            result = await service.create_pair_draft(
                                project_id=project.internal_id,
                                feature_id=feature.feature_id,
                                actor_id=actor.actor_id,
                                owner_user_id=context.principal.user_id,
                                session=session,
                                branch_name=branch.branch.name,
                                head_commit_id=branch.branch.head_commit_id,
                                workspace_id=branch.workspace.id,
                            )
                        else:
                            result = await service.create_single_draft(
                                project_id=project.internal_id,
                                feature_id=feature.feature_id,
                                owner_user_id=context.principal.user_id,
                                session=session,
                                branch_name=branch.branch.name,
                                head_commit_id=branch.branch.head_commit_id,
                                workspace_id=branch.workspace.id,
                            )
                elif kind == "acceptance_criteria":
                    if scenario_ref is not None or scenario_refs is not None:
                        detail = await _workspace_detail(
                            session, project, branch, context.principal.user_id
                        )
                        scenarios = [
                            scenario
                            for feature in detail.features
                            for scenario in feature.scenarios
                        ]
                        if scenario_ref is not None:
                            target_scenario = _find_by_logical(
                                scenarios, scenario_ref, "scenario"
                            )
                            if target_scenario is None:
                                raise MCPToolError(
                                    "scenario_not_found",
                                    404,
                                    "Scenario ref was not found",
                                )
                            result = await service.create_single_draft(
                                project_id=project.internal_id,
                                scenario_id=target_scenario.scenario_id,
                                owner_user_id=context.principal.user_id,
                                session=session,
                                workspace_id=branch.workspace.id,
                            )
                        else:
                            scenario_ids = []
                            for ref in scenario_refs or []:
                                scenario = _find_by_logical(
                                    scenarios, ref, "scenario"
                                )
                                if scenario is None:
                                    raise MCPToolError(
                                        "scenario_not_found",
                                        404,
                                        "Scenario ref was not found",
                                    )
                                scenario_ids.append(scenario.scenario_id)
                            result = await service.create_batch_draft(
                                project_id=project.internal_id,
                                scenario_ids=scenario_ids,
                                owner_user_id=context.principal.user_id,
                                session=session,
                                workspace_id=branch.workspace.id,
                            )
                    else:
                        result = await service.create_full_draft(
                            project_id=project.internal_id,
                            owner_user_id=context.principal.user_id,
                            session=session,
                            workspace_id=branch.workspace.id,
                        )
                else:
                    result = await service.create_draft(
                        project_id=project.internal_id,
                        owner_user_id=context.principal.user_id,
                        session=session,
                        branch_name=branch.branch.name,
                        head_commit_id=branch.branch.head_commit_id,
                        workspace_id=branch.workspace.id,
                        commit_stage=_commit_stage,
                    )
            await session.commit()
        except ValueError as error:
            await session.rollback()
            raise _tool_error(error) from error
        return {
            "result": _dump(result),
            "project_ref": project.public_id if project else None,
            "branch_ref": branch.branch.public_id if branch else None,
            "kind": kind,
            "mode": mode,
        }


async def generate_candidate_group(
    context: MCPPrincipalContext,
    project_ref: str,
    generation_type: str,
    branch_ref: str | None = None,
    target: dict | None = None,
    candidate_count: int | None = None,
    user_feedback: str | None = None,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "generation:invoke")
    from backend.api.modules.decision_workflow.public import GenerationChoiceService

    payload = {"generation_type": generation_type}
    if target is not None:
        payload["target"] = target
    if candidate_count is not None:
        payload["candidate_count"] = candidate_count
    if user_feedback is not None:
        payload["user_feedback"] = user_feedback

    async def mutate(session, operation, project):
        try:
            async with llm_context_scope(
                context, session, project_id=project.internal_id
            ):
                result = await GenerationChoiceService().create_choice_group(
                    project_id=project.internal_id,
                    generation_type=generation_type,
                    target=target,
                    candidate_count=candidate_count,
                    user_feedback=user_feedback,
                    session=session,
                    workspace_id=operation.target_workspace_id,
                )
        except ValueError as error:
            raise _tool_error(error) from error
        return _dump(result)

    result = await _action(
        context,
        action="choice_group.generate",
        project_ref=project_ref,
        branch_ref=branch_ref,
        payload=payload,
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result)


async def regenerate_candidate_group(
    context: MCPPrincipalContext,
    project_ref: str,
    group_id: int,
    branch_ref: str | None = None,
    user_feedback: str | None = None,
) -> dict:
    require_scope(context, "generation:invoke")
    from backend.api.modules.decision_workflow.public import (
        ChoiceService,
        GenerationChoiceService,
    )

    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        _ensure_role(project, ["editor"])
        branch = await _branch_access(
            session,
            project.internal_id,
            branch_ref,
            context.principal.user_id,
            require_write=True,
        )
        try:
            await ChoiceService().get_choice_group(
                project.internal_id, group_id, session, branch.workspace.id
            )
            async with llm_context_scope(
                context, session, project_id=project.internal_id
            ):
                result = await GenerationChoiceService().regenerate_choice_group(
                    project_id=project.internal_id,
                    group_id=group_id,
                    user_feedback=user_feedback,
                    session=session,
                )
            await session.commit()
        except ValueError as error:
            await session.rollback()
            raise _tool_error(error) from error
        return {
            "result": _dump(result),
            "project_ref": project.public_id,
            "branch_ref": branch.branch.public_id,
        }


async def regenerate_candidate_choice(
    context: MCPPrincipalContext,
    project_ref: str,
    choice_id: int,
    branch_ref: str | None = None,
    user_feedback: str | None = None,
) -> dict:
    require_scope(context, "generation:invoke")
    from backend.api.modules.decision_workflow.public import (
        ChoiceService,
        GenerationChoiceService,
    )

    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        _ensure_role(project, ["editor"])
        branch = await _branch_access(
            session,
            project.internal_id,
            branch_ref,
            context.principal.user_id,
            require_write=True,
        )
        try:
            await ChoiceService().resolve_choice_target(
                project.internal_id, choice_id, session, branch.workspace.id
            )
            async with llm_context_scope(
                context, session, project_id=project.internal_id
            ):
                result = await GenerationChoiceService().regenerate_choice(
                    project_id=project.internal_id,
                    choice_id=choice_id,
                    user_feedback=user_feedback,
                    session=session,
                )
            await session.commit()
        except ValueError as error:
            await session.rollback()
            raise _tool_error(error) from error
        return {
            "result": _dump(result),
            "project_ref": project.public_id,
            "branch_ref": branch.branch.public_id,
        }


async def submit_candidate_operations(
    context: MCPPrincipalContext,
    project_ref: str,
    title: str,
    operations: list[dict],
    branch_ref: str | None = None,
    rationale: str = "",
    base_revision: int | None = None,
    source: dict | None = None,
    assertions: list[dict] | None = None,
    generation_type: str | None = None,
    source_type: str | None = None,
    source_id: str | None = None,
    origin_endpoint: str | None = None,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "requirements:write")
    from backend.api.modules.decision_workflow.public import ChoiceService
    from backend.application.requirement_candidates import (
        OperationsCandidateRequest,
        submit_operations_candidate,
    )

    payload = {
        "title": title,
        "rationale": rationale,
        "operations": operations,
        "base_revision": base_revision,
        "source": source,
        "assertions": assertions or [],
        "generation_type": generation_type,
        "source_type": source_type,
        "source_id": source_id,
        "origin_endpoint": origin_endpoint,
    }

    async def mutate(session, operation, project):
        group = await submit_operations_candidate(
            session,
            project_id=project.internal_id,
            workspace_id=operation.target_workspace_id,
            request=OperationsCandidateRequest(
                title=title,
                rationale=rationale,
                operations=operations,
                base_revision=base_revision,
                source=source,
                assertions=assertions or [],
                generation_type=generation_type,
                source_type=source_type,
                source_id=source_id,
                origin_endpoint=origin_endpoint,
            ),
        )
        result = await ChoiceService().get_choice_group(
            project.internal_id, group.id, session, operation.target_workspace_id
        )
        return _dump(result)

    result = await _action(
        context,
        action="choice.operations.submit",
        project_ref=project_ref,
        branch_ref=branch_ref,
        payload=payload,
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result)


async def add_merge_request_comment(
    context: MCPPrincipalContext,
    project_ref: str,
    mr_ref: str,
    comment: str,
    entity_uuid: str | None = None,
    field_path: str | None = None,
    relation_key: str | None = None,
    required: bool = False,
) -> dict:
    require_scope(context, "versions:write")
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        try:
            result = await session.run_sync(
                lambda db: version_control.add_mr_comment(
                    db=db,
                    project_id=project.internal_id,
                    mr_ref=mr_ref,
                    req=version_control.MergeCommentCreateRequest(
                        entity_uuid=entity_uuid,
                        field_path=field_path,
                        relation_key=relation_key,
                        comment=comment,
                        required=required,
                    ),
                    user_id=context.principal.user_id,
                )
            )
            await session.commit()
        except ValueError as error:
            await session.rollback()
            raise _tool_error(error) from error
        return {
            "result": _dump(result),
            "mr_ref": mr_ref,
            "project_ref": project.public_id,
        }


async def resolve_merge_request_comment(
    context: MCPPrincipalContext,
    project_ref: str,
    mr_ref: str,
    comment_id: int,
) -> dict:
    require_scope(context, "versions:write")
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        try:
            result = await session.run_sync(
                lambda db: version_control.resolve_mr_comment(
                    db=db,
                    project_id=project.internal_id,
                    mr_ref=mr_ref,
                    comment_id=comment_id,
                    user_id=context.principal.user_id,
                )
            )
            await session.commit()
        except ValueError as error:
            await session.rollback()
            raise _tool_error(error) from error
        return {
            "result": _dump(result),
            "mr_ref": mr_ref,
            "project_ref": project.public_id,
        }


async def reopen_merge_request_comment(
    context: MCPPrincipalContext,
    project_ref: str,
    mr_ref: str,
    comment_id: int,
) -> dict:
    require_scope(context, "versions:write")
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        try:
            result = await session.run_sync(
                lambda db: version_control.reopen_mr_comment(
                    db=db,
                    project_id=project.internal_id,
                    mr_ref=mr_ref,
                    comment_id=comment_id,
                    user_id=context.principal.user_id,
                )
            )
            await session.commit()
        except ValueError as error:
            await session.rollback()
            raise _tool_error(error) from error
        return {
            "result": _dump(result),
            "mr_ref": mr_ref,
            "project_ref": project.public_id,
        }


async def set_active_branch(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_name: str,
) -> dict:
    require_scope(context, "versions:write")
    from backend.database.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        active_branch = (
            await version_control.set_active_branch_preference_for_member(
                session,
                project_public_id=project_ref,
                user_id=context.principal.user_id,
                branch_name=branch_name,
                delegation=context.principal.delegation,
            )
        )
        await session.commit()
        return {
            "project_ref": project_ref,
            "result": {
                "project_ref": project_ref,
                "active_branch": active_branch,
            },
        }


async def delete_generation_strategies(
    context: MCPPrincipalContext,
    project_ref: str,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "projects:manage")
    from backend.api.modules.project_configuration.public import (
        delete_generation_strategies_command,
    )

    async def mutate(session, operation, project):
        result = await delete_generation_strategies_command(
            session=session,
            project_public_id=project_ref,
            user_id=context.principal.user_id,
            delegation=context.principal.delegation,
        )
        return result

    result = await _action(
        context,
        action="project.generation_strategy.delete",
        project_ref=project_ref,
        branch_ref=None,
        payload={},
        resources=None,
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(
        result,
        lambda payload: {"project_ref": project_ref, "result": payload},
    )


async def update_project_knowledge_config(
    context: MCPPrincipalContext,
    project_ref: str,
    enabled: bool,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "projects:manage")
    from backend.api.modules.project_configuration.public import (
        update_project_knowledge_config_command,
    )

    async def mutate(session, operation, project):
        result = await update_project_knowledge_config_command(
            session=session,
            project_public_id=project_ref,
            user_id=context.principal.user_id,
            enabled=enabled,
            delegation=context.principal.delegation,
        )
        return _dump(result)

    result = await _action(
        context,
        action="project.knowledge_config.update",
        project_ref=project_ref,
        branch_ref=None,
        payload={"enabled": enabled},
        resources=None,
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(
        result,
        lambda payload: {"result": payload, "project_ref": project_ref},
    )


async def batch_update_node_status(
    context: MCPPrincipalContext,
    project_ref: str,
    nodes: list[dict],
    confirmation_status: str,
    branch_ref: str | None = None,
    expected_model_revision: int | None = None,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "requirements:write")
    from backend.api.modules.requirements_core.public import (
        BatchUpdateNodeStatusCommand,
        NodeStatusCommands,
        UpdateNodeStatusCommand,
    )
    from backend.application.context import Principal

    normalized_nodes = []
    for node in nodes:
        node_kind = node.get("node_kind") or node.get("nodeKind")
        node_id = node.get("node_id") if node.get("node_id") is not None else node.get("nodeId")
        if not node_kind or node_id is None:
            raise MCPToolError(
                "invalid_node_status_input",
                422,
                "Each node requires node_kind and node_id",
            )
        normalized_nodes.append(
            {
                "node_kind": str(node_kind),
                "node_id": int(node_id),
                "confirmation_status": confirmation_status,
            }
        )
    payload = {
        "nodes": normalized_nodes,
        "confirmation_status": confirmation_status,
    }

    async def mutate(session, operation, project):
        command = BatchUpdateNodeStatusCommand(
            nodes=[
                UpdateNodeStatusCommand(
                    node_kind=node["node_kind"],
                    node_id=node["node_id"],
                    confirmation_status=confirmation_status,
                )
                for node in normalized_nodes
            ],
            confirmation_status=confirmation_status,
        )
        result = await NodeStatusCommands().batch_update_status(
            session,
            Principal(user_id=context.principal.user_id),
            project.public_id,
            branch_ref,
            command,
        )
        return _dump(result)

    result = await _action(
        context,
        action="node_status.batch_update",
        project_ref=project_ref,
        branch_ref=branch_ref,
        payload=payload,
        expected_model_revision=expected_model_revision,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result)


async def create_confirmation_tasks_batch(
    context: MCPPrincipalContext,
    project_ref: str,
    targets: list[dict],
    assigned_to_user_id: int,
    branch_ref: str | None = None,
    title: str | None = None,
    description: str | None = None,
    priority: str = "normal",
    expected_model_revision: int | None = None,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "collaboration:write")
    from backend.api.modules.collaboration.public import (
        create_confirmation_tasks_batch_command,
    )

    normalized_targets = []
    for target in targets:
        node_kind = target.get("node_kind") or target.get("nodeKind")
        node_id = target.get("node_id") if target.get("node_id") is not None else target.get("nodeId")
        if not node_kind or node_id is None:
            raise MCPToolError(
                "invalid_task_target",
                422,
                "Each target requires node_kind and node_id",
            )
        normalized_targets.append(
            {"node_kind": str(node_kind), "node_id": int(node_id)}
        )
    payload = {
        "targets": normalized_targets,
        "assigned_to_user_id": assigned_to_user_id,
        "title": title,
        "description": description,
        "priority": priority,
    }

    async def mutate(session, operation, project):
        response = await create_confirmation_tasks_batch_command(
            session=session,
            project_id=project.internal_id,
            creator_id=context.principal.user_id,
            targets=normalized_targets,
            assigned_to_user_id=assigned_to_user_id,
            title=title,
            description=description,
            priority=priority,
        )
        return response.model_dump(mode="json", by_alias=True)

    result = await _action(
        context,
        action="collaboration.task.confirm_nodes",
        project_ref=project_ref,
        branch_ref=branch_ref,
        payload=payload,
        expected_model_revision=expected_model_revision,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    if isinstance(result, _Replay):
        return _task_creation_summary(result.payload(), batch=True, replayed=True)
    return _task_creation_summary(result, batch=True)


def _normalize_requirement_fields(kind: str, fields: dict | None) -> dict:
    data = dict(fields or {})
    single_kinds = {
        "feature": "feature",
        "actor": "actor",
        "scenario": "scenario",
        "parent": "feature",
        "business_object": "business_object",
        "flow": "flow",
        "parent_rule": "domain_rule",
    }
    for key, ref_kind in single_kinds.items():
        if key in data and isinstance(data[key], str):
            data[key] = _stable_ref_dict(data[key], ref_kind)
    list_kinds = {
        "actors": "actor",
        "features": "feature",
        "inputs": "business_object",
        "outputs": "business_object",
        "rule_ids": "domain_rule",
    }
    for key, ref_kind in list_kinds.items():
        if key in data and isinstance(data[key], list):
            data[key] = [
                _stable_ref_dict(item, ref_kind) if isinstance(item, str) else item
                for item in data[key]
            ]
    if kind == "flow_transition":
        for key in ("source", "target"):
            if key in data and isinstance(data[key], str):
                data[key] = _stable_ref_dict(data[key], "flow_step")
    if kind == "rule_link" and "rule" in data and isinstance(data["rule"], str):
        data["rule"] = _stable_ref_dict(data["rule"], "domain_rule")
    return data


async def manage_flow_steps(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str,
    flow_ref: str,
    operation: str,
    fields: dict | None = None,
    step_ref: str | None = None,
    ordered_step_refs: list[str] | None = None,
    expected_model_revision: int | None = None,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "requirements:write")
    flow_definition = _stable_ref_dict(flow_ref, "flow")
    if operation == "reorder":
        operations = [
            {
                "op": "reorder",
                "kind": "flow",
                "ref": flow_definition,
                "order": [
                    _stable_ref_dict(ref, "flow_step")
                    for ref in (ordered_step_refs or [])
                ],
            }
        ]
    elif operation == "create":
        create_fields = _normalize_requirement_fields("flow_step", fields)
        create_fields["flow"] = flow_definition
        operations = [
            {
                "op": "create",
                "kind": "flow_step",
                "fields": create_fields,
            }
        ]
    elif operation == "update":
        if not step_ref:
            raise MCPToolError("step_ref_required", 422, "step_ref is required")
        update_fields = _normalize_requirement_fields("flow_step", fields)
        update_fields["flow"] = flow_definition
        operations = [
            {
                "op": "update",
                "kind": "flow_step",
                "ref": _stable_ref_dict(step_ref, "flow_step"),
                "fields": update_fields,
            }
        ]
    elif operation == "delete":
        if not step_ref:
            raise MCPToolError("step_ref_required", 422, "step_ref is required")
        operations = [
            {
                "op": "delete",
                "kind": "flow_step",
                "ref": _stable_ref_dict(step_ref, "flow_step"),
                "fields": {"flow": flow_definition},
            }
        ]
    else:
        raise MCPToolError("unsupported_operation", 400, operation)
    return await apply_changes(
        context,
        project_ref,
        branch_ref,
        operations,
        expected_model_revision=expected_model_revision,
        idempotency_key=idempotency_key,
    )


async def manage_flow_transitions(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str,
    flow_ref: str,
    operation: str,
    fields: dict | None = None,
    transition_ref: str | None = None,
    expected_model_revision: int | None = None,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "requirements:write")
    flow_definition = _stable_ref_dict(flow_ref, "flow")
    if operation == "create":
        create_fields = _normalize_requirement_fields("flow_transition", fields)
        create_fields["flow"] = flow_definition
        operations = [
            {
                "op": "create",
                "kind": "flow_transition",
                "fields": create_fields,
            }
        ]
    elif operation in {"update", "delete"}:
        if not transition_ref:
            raise MCPToolError(
                "transition_ref_required", 422, "transition_ref is required"
            )
        update_fields = _normalize_requirement_fields("flow_transition", fields)
        update_fields["flow"] = flow_definition
        operations = [
            {
                "op": operation,
                "kind": "flow_transition",
                "ref": _stable_ref_dict(transition_ref, "flow_transition"),
                "fields": update_fields,
            }
        ]
    else:
        raise MCPToolError("unsupported_operation", 400, operation)
    return await apply_changes(
        context,
        project_ref,
        branch_ref,
        operations,
        expected_model_revision=expected_model_revision,
        idempotency_key=idempotency_key,
    )


async def manage_business_object_attributes(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str,
    business_object_ref: str,
    operation: str,
    fields: dict | None = None,
    attribute_ref: str | None = None,
    expected_model_revision: int | None = None,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "requirements:write")
    parent = _stable_ref_dict(business_object_ref, "business_object")
    if operation == "create":
        create_fields = _normalize_requirement_fields("business_object_attribute", fields)
        create_fields["business_object"] = parent
        operations = [
            {
                "op": "create",
                "kind": "business_object_attribute",
                "fields": create_fields,
            }
        ]
    elif operation in {"update", "delete"}:
        if not attribute_ref:
            raise MCPToolError(
                "attribute_ref_required", 422, "attribute_ref is required"
            )
        update_fields = _normalize_requirement_fields(
            "business_object_attribute", fields
        )
        update_fields["business_object"] = parent
        operations = [
            {
                "op": operation,
                "kind": "business_object_attribute",
                "ref": _stable_ref_dict(
                    attribute_ref, "business_object_attribute"
                ),
                "fields": update_fields,
            }
        ]
    else:
        raise MCPToolError("unsupported_operation", 400, operation)
    return await apply_changes(
        context,
        project_ref,
        branch_ref,
        operations,
        expected_model_revision=expected_model_revision,
        idempotency_key=idempotency_key,
    )


async def manage_rule_links(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str,
    operation: str,
    rule_ref: str | None = None,
    fields: dict | None = None,
    link_ref: str | None = None,
    target_ref: str | None = None,
    target_rule_refs: list[str] | None = None,
    expected_model_revision: int | None = None,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "requirements:write")
    if operation == "replace_target":
        if not target_ref or target_rule_refs is None:
            raise MCPToolError(
                "target_required",
                422,
                "target_ref and target_rule_refs are required",
            )
        operations = [
            {
                "op": "replace",
                "kind": "rule_associations",
                "ref": _stable_ref_dict(target_ref),
                "targets": [
                    _stable_ref_dict(ref, "domain_rule")
                    for ref in target_rule_refs
                ],
            }
        ]
    else:
        if not rule_ref:
            raise MCPToolError("rule_ref_required", 422, "rule_ref is required")
        rule_definition = _stable_ref_dict(rule_ref, "domain_rule")
        link_fields = _normalize_requirement_fields("rule_link", fields)
        link_fields["rule"] = rule_definition
        if operation == "create":
            operations = [
                {
                    "op": "create",
                    "kind": "rule_link",
                    "fields": link_fields,
                }
            ]
        elif operation in {"update", "delete"}:
            if not link_ref:
                raise MCPToolError("link_ref_required", 422, "link_ref is required")
            operations = [
                {
                    "op": operation,
                    "kind": "rule_link",
                    "ref": _stable_ref_dict(link_ref, "rule_link"),
                    "fields": link_fields,
                }
            ]
        else:
            raise MCPToolError("unsupported_operation", 400, operation)
    return await apply_changes(
        context,
        project_ref,
        branch_ref,
        operations,
        expected_model_revision=expected_model_revision,
        idempotency_key=idempotency_key,
    )


async def update_feature_scope(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str,
    feature_ref: str,
    fields: dict,
    expected_model_revision: int | None = None,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "requirements:write")
    scope_fields = _normalize_requirement_fields("scope", fields)
    scope_fields["feature"] = _stable_ref_dict(feature_ref, "feature")
    return await apply_changes(
        context,
        project_ref,
        branch_ref,
        [
            {
                "op": "create",
                "kind": "scope",
                "fields": scope_fields,
            }
        ],
        expected_model_revision=expected_model_revision,
        idempotency_key=idempotency_key,
    )
