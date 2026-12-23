"""B00 read-only MCP tool registration."""

from __future__ import annotations

import json
from typing import Annotated, Any

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver import Context
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

from backend.application.errors import ApplicationError
from backend.mcp.auth import (
    MCPPrincipalContext,
    MCPToolError,
    principal_from_access_token,
)
from backend.mcp.read_adapter import (
    get_active_branch,
    get_activity,
    get_ai_session,
    get_branch,
    get_candidate_group,
    get_changes,
    get_connection_context,
    get_confirmation_basis,
    get_confirmation_summary,
    get_diff,
    get_entity_diff,
    get_flow,
    get_knowledge_config,
    get_merge_policy,
    get_merge_request,
    get_next_suggestion,
    get_object_context,
    get_project,
    get_project_configuration,
    get_project_stage,
    get_projection,
    get_prototype_preview,
    get_quality_metrics,
    get_task,
    get_view_link,
    get_workspace_context,
    list_account_knowledge_documents,
    list_actors,
    list_branches,
    list_candidates,
    list_features,
    list_findings,
    list_jobs,
    list_merge_requests,
    list_my_tasks,
    list_notifications,
    list_project_audit_logs,
    list_project_creation_choices,
    list_project_knowledge_documents,
    list_project_members,
    list_projects,
    list_rules,
    list_tasks,
    preview_candidate,
    preview_merge_request,
    preview_scope_impact,
    query_objects,
)
from backend.mcp.capability_adapter import (
    add_merge_request_comment,
    ai_explain,
    batch_update_node_status,
    commit_shadow_draft,
    complete_project_interview,
    confirm_ai_object_draft,
    confirm_issue_repair_draft,
    confirm_perception_draft,
    create_ai_session,
    create_confirmation_tasks_batch,
    delete_generation_strategies,
    discard_ai_object_draft,
    discard_issue_repair_draft,
    discard_perception_draft,
    discard_shadow_draft,
    export_spl_semantic,
    generate_ai_draft,
    generate_candidate_group,
    generate_perception_draft,
    generate_project_creation_choice,
    generate_project_creation_draft,
    generate_prototype_preview,
    generate_requirement_draft,
    generate_shadow_draft,
    get_shadow_draft,
    interview_project_chat,
    manage_business_object_attributes,
    manage_flow_steps,
    manage_flow_transitions,
    manage_rule_links,
    rediagnose_next_suggestion,
    refine_flow,
    refine_requirements_text,
    regenerate_candidate_choice,
    regenerate_candidate_group,
    regenerate_issue_repair_draft,
    regenerate_shadow_draft,
    reopen_merge_request_comment,
    resolve_issue,
    resolve_merge_request_comment,
    send_ai_message,
    set_active_branch,
    submit_candidate_operations,
    update_feature_scope,
    update_project_knowledge_config,
)
from backend.mcp.write_adapter import (
    accept_choice,
    accept_project_creation_choice,
    add_project_member,
    apply_and_commit,
    apply_changes,
    cancel_task,
    close_merge_request,
    confirm_generation_draft,
    confirm_project_creation_draft,
    create_branch,
    create_candidate_group,
    create_commit,
    create_confirmation_task,
    create_knowledge_workspace,
    create_merge_request,
    create_project,
    decide_task,
    defer_project_creation_choice,
    delete_branch,
    delete_knowledge_document,
    delete_perception_slot,
    delete_project,
    delete_project_knowledge_document,
    discard_choice_group,
    discard_generation_draft,
    discard_project_creation_choice,
    discard_project_creation_draft,
    export_project,
    generate_acceptance_criteria_inline,
    get_job,
    inline_export_json,
    inline_semantic_compare,
    mark_notifications_read,
    merge_merge_request,
    reject_choice,
    remove_project_member,
    rename_branch,
    retry_knowledge_document,
    retry_project_knowledge_document,
    revert_commit,
    review_merge_request,
    set_project_knowledge_ai_enabled,
    set_scope_kano,
    transfer_branch_responsibility,
    transition_project_stage,
    update_account_preferences,
    update_finding_status,
    update_generation_strategies,
    update_merge_policy,
    update_node_status,
    update_project,
    update_project_configuration,
    update_project_member,
    update_requirements_text,
    upload_knowledge_document,
    upload_project_knowledge_document,
    write_requirement_kind,
)


class PaginationResult(BaseModel):
    limit: int
    next_cursor: str | None = None
    has_more: bool


class ToolResult(BaseModel):
    """Stable protocol envelope shared by the B00 read tools.

    Optional fields are present in the tool output schema so discovery exposes
    the ReadRef, pagination, source and object contract instead of only ok/tool.
    """

    model_config = ConfigDict(extra="allow")

    ok: bool
    tool: str
    error: dict[str, Any] | None = None
    items: list[dict[str, Any]] | None = None
    pagination: PaginationResult | None = None
    read_ref: dict[str, Any] | None = None
    project_ref: str | None = None
    branch_ref: str | None = None
    project: dict[str, Any] | None = None
    counts: dict[str, int] | None = None
    objects: list[dict[str, Any]] | None = None
    object: dict[str, Any] | None = None
    related: list[dict[str, Any]] | None = None
    object_ref: str | None = None
    view: str | None = None
    source: dict[str, Any] | None = None
    links: dict[str, str] | None = None
    account_ref: str | None = None
    email: str | None = None
    connection_ref: str | None = None
    client_id: str | None = None
    resource: str | None = None
    scopes: list[str] | None = None
    project_access_mode: str | None = None
    project_refs: list[str] | None = None
    result: dict[str, Any] | None = None
    commit: dict[str, Any] | None = None
    merge_request: dict[str, Any] | None = None
    job: dict[str, Any] | None = None
    content: str | None = None
    media_type: str | None = None
    replayed: bool | None = None
    mr_ref: str | None = None
    capability_id: str | None = None
    schema_version: str | None = None
    input_hash: str | None = None


def _context() -> MCPPrincipalContext:
    token = get_access_token()
    if token is None:
        raise MCPToolError("authentication_required", 401, "Bearer token required")
    return principal_from_access_token(token)


def _raw_arguments(ctx: Context) -> dict[str, Any] | None:
    """Return the protocol arguments when the SDK request carries them."""
    params = getattr(ctx, "_input_params", None)
    if params is None:
        return None
    arguments = getattr(params, "arguments", None)
    return dict(arguments) if isinstance(arguments, dict) else {}


def _business_error(tool: str, code: str, status: int, message: str):
    result = ToolResult(
        ok=False,
        tool=tool,
        error={"code": code, "status": status, "message": message},
    )
    payload = result.model_dump(mode="json", by_alias=True)
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))],
        structured_content=payload,
        is_error=True,
    )


async def _invoke(tool: str, call):
    try:
        context = _context()
        data = await call(context)
        return ToolResult(ok=True, tool=tool, **data)
    except MCPToolError as error:
        return _business_error(tool, error.code, error.status, error.message)
    except ApplicationError as error:
        return _business_error(tool, error.code, error.status_code, str(error.detail))
    except ValueError as error:
        return _business_error(tool, "invalid_request", 400, str(error))


def register_tools(server) -> None:
    @server.tool(
        structured_output=True,
        name="get_connection_context",
        description="Return the authenticated account, connection, audience and scopes for this MCP session."
    )
    async def get_connection_context_tool() -> ToolResult:
        return await _invoke(
            "get_connection_context", lambda context: get_connection_context(context)
        )

    @server.tool(
        structured_output=True,
        name="list_projects",
        description="List projects visible to the current delegated account."
    )
    async def list_projects_tool(
        limit: int = 20, cursor: str | None = None
    ) -> ToolResult:
        return await _invoke(
            "list_projects",
            lambda context: list_projects(context, limit=limit, cursor=cursor),
        )

    @server.tool(
        structured_output=True,
        name="list_branches",
        description="List branches in a project with stable branch refs."
    )
    async def list_branches_tool(
        project_ref: str, limit: int = 20, cursor: str | None = None
    ) -> ToolResult:
        return await _invoke(
            "list_branches",
            lambda context: list_branches(
                context, project_ref, limit=limit, cursor=cursor
            ),
        )

    @server.tool(
        structured_output=True,
        name="get_workspace_context",
        description="Read a workspace ReadRef and compact project context; set include_objects to include object summaries."
    )
    async def get_workspace_context_tool(
        project_ref: str,
        branch_ref: str | None = None,
        include_objects: bool = False,
        read_ref: dict[str, Any] | str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "get_workspace_context",
            lambda context: get_workspace_context(
                context,
                project_ref,
                branch_ref=branch_ref,
                include_objects=include_objects,
                read_ref=read_ref,
            ),
        )

    @server.tool(
        structured_output=True,
        name="query_objects",
        description="Query stable objects in a workspace, optionally filtered by kind or text."
    )
    async def query_objects_tool(
        project_ref: str,
        branch_ref: str | None = None,
        kind: str | None = None,
        query: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
        read_ref: dict[str, Any] | str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "query_objects",
            lambda context: query_objects(
                context,
                project_ref,
                branch_ref=branch_ref,
                kind=kind,
                query=query,
                limit=limit,
                cursor=cursor,
                read_ref=read_ref,
            ),
        )

    @server.tool(
        structured_output=True,
        name="get_object_context",
        description="Read a stable object ref and its directly related object refs."
    )
    async def get_object_context_tool(
        project_ref: str,
        object_ref: str,
        branch_ref: str | None = None,
        read_ref: dict[str, Any] | str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "get_object_context",
            lambda context: get_object_context(
                context,
                project_ref,
                object_ref,
                branch_ref=branch_ref,
                read_ref=read_ref,
            ),
        )

    @server.tool(
        structured_output=True,
        name="list_findings",
        description="List findings for a workspace without mutating finding status."
    )
    async def list_findings_tool(
        project_ref: str,
        branch_ref: str | None = None,
        stage: str | None = None,
        view: str = "all",
        limit: int = 20,
        cursor: str | None = None,
        read_ref: dict[str, Any] | str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "list_findings",
            lambda context: list_findings(
                context,
                project_ref,
                branch_ref=branch_ref,
                stage=stage,
                view=view,
                limit=limit,
                cursor=cursor,
                read_ref=read_ref,
            ),
        )

    @server.tool(
        structured_output=True,
        name="list_candidates",
        description="List open choice groups and their stable candidate refs."
    )
    async def list_candidates_tool(
        project_ref: str,
        branch_ref: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "list_candidates",
            lambda context: list_candidates(
                context, project_ref, branch_ref=branch_ref, limit=limit, cursor=cursor
            ),
        )

    @server.tool(
        structured_output=True,
        name="list_my_tasks",
        description="List tasks assigned to or created by the current account; project ref is optional."
    )
    async def list_my_tasks_tool(
        project_ref: str | None = None,
        status: str | None = None,
        role: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "list_my_tasks",
            lambda context: list_my_tasks(
                context,
                project_ref=project_ref,
                status=status,
                role=role,
                limit=limit,
                cursor=cursor,
            ),
        )

    @server.tool(
        structured_output=True,
        name="get_changes",
        description="Read recent commits/changes on a project branch with ReadRefs and pagination."
    )
    async def get_changes_tool(
        project_ref: str,
        branch_ref: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
        read_ref: dict[str, Any] | str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "get_changes",
            lambda context: get_changes(
                context,
                project_ref,
                branch_ref=branch_ref,
                limit=limit,
                cursor=cursor,
                read_ref=read_ref,
            ),
        )

    @server.tool(
        structured_output=True,
        name="get_view_link",
        description="Build the canonical Web link for a project/branch view or stable object ref."
    )
    async def get_view_link_tool(
        project_ref: str,
        branch_ref: str | None = None,
        view: str = "overview",
        object_ref: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "get_view_link",
            lambda context: get_view_link(
                context,
                project_ref,
                branch_ref=branch_ref,
                view=view,
                object_ref=object_ref,
            ),
        )

    # Stable aliases for callers that use the B00 read vocabulary.
    @server.tool(
        structured_output=True,
        name="list_history",
        description="Alias for get_changes; reads commit history."
    )
    async def list_history_tool(
        project_ref: str,
        branch_ref: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
        read_ref: dict[str, Any] | str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "list_history",
            lambda context: get_changes(
                context,
                project_ref,
                branch_ref=branch_ref,
                limit=limit,
                cursor=cursor,
                read_ref=read_ref,
            ),
        )

    @server.tool(
        structured_output=True,
        name="list_tasks",
        description="List tasks for one project, optionally at a branch workspace."
    )
    async def list_tasks_tool(
        project_ref: str,
        branch_ref: str | None = None,
        status: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "list_tasks",
            lambda context: list_tasks(
                context,
                project_ref,
                branch_ref=branch_ref,
                status=status,
                limit=limit,
                cursor=cursor,
            ),
        )

    @server.tool(
        structured_output=True,
        name="get_task",
        description="Read one collaboration task by its stable task ref within a project.",
    )
    async def get_task_tool(project_ref: str, task_ref: str) -> ToolResult:
        return await _invoke(
            "get_task",
            lambda context: get_task(context, project_ref, task_ref),
        )

    @server.tool(
        structured_output=True,
        name="get_project",
        description="Read project detail and workspace context through the shared project service.",
    )
    async def get_project_tool(
        project_ref: str, branch_ref: str | None = None
    ) -> ToolResult:
        return await _invoke(
            "get_project",
            lambda context: get_project(
                context, project_ref, branch_ref=branch_ref
            ),
        )

    @server.tool(
        structured_output=True,
        name="list_project_members",
        description="List project members with their roles and status.",
    )
    async def list_project_members_tool(
        project_ref: str, limit: int = 100, cursor: str | None = None
    ) -> ToolResult:
        return await _invoke(
            "list_project_members",
            lambda context: list_project_members(
                context, project_ref, limit=limit, cursor=cursor
            ),
        )

    @server.tool(
        structured_output=True,
        name="get_project_configuration",
        description="Read project configuration and generation strategy settings.",
    )
    async def get_project_configuration_tool(project_ref: str) -> ToolResult:
        return await _invoke(
            "get_project_configuration",
            lambda context: get_project_configuration(context, project_ref),
        )

    @server.tool(
        structured_output=True,
        name="get_project_stage",
        description="Read What/How/Scope stage progress for a branch workspace.",
    )
    async def get_project_stage_tool(
        project_ref: str, branch_ref: str | None = None
    ) -> ToolResult:
        return await _invoke(
            "get_project_stage",
            lambda context: get_project_stage(
                context, project_ref, branch_ref=branch_ref
            ),
        )

    @server.tool(
        structured_output=True,
        name="list_project_audit_logs",
        description="Read project audit logs with optional filters.",
    )
    async def list_project_audit_logs_tool(
        project_ref: str,
        actor_user_id: int | None = None,
        actor_type: str | None = None,
        action_type: str | None = None,
        target_type: str | None = None,
        task_id: int | None = None,
        limit: int = 100,
        cursor: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "list_project_audit_logs",
            lambda context: list_project_audit_logs(
                context,
                project_ref,
                actor_user_id=actor_user_id,
                actor_type=actor_type,
                action_type=action_type,
                target_type=target_type,
                task_id=task_id,
                limit=limit,
                cursor=cursor,
            ),
        )

    @server.tool(
        structured_output=True,
        name="list_actors",
        description="List actors in a branch workspace with stable logical refs.",
    )
    async def list_actors_tool(
        project_ref: str,
        branch_ref: str | None = None,
        limit: int = 100,
        cursor: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "list_actors",
            lambda context: list_actors(
                context,
                project_ref,
                branch_ref=branch_ref,
                limit=limit,
                cursor=cursor,
            ),
        )

    @server.tool(
        structured_output=True,
        name="list_features",
        description="List features with scenarios and scope in a branch workspace.",
    )
    async def list_features_tool(
        project_ref: str,
        branch_ref: str | None = None,
        limit: int = 100,
        cursor: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "list_features",
            lambda context: list_features(
                context,
                project_ref,
                branch_ref=branch_ref,
                limit=limit,
                cursor=cursor,
            ),
        )

    @server.tool(
        structured_output=True,
        name="list_rules",
        description="List domain rules and links, or read one rule by stable rule ref.",
    )
    async def list_rules_tool(
        project_ref: str,
        branch_ref: str | None = None,
        rule_ref: str | None = None,
        confirmation_status: str | None = None,
        origin: str | None = None,
        limit: int = 100,
        cursor: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "list_rules",
            lambda context: list_rules(
                context,
                project_ref,
                branch_ref=branch_ref,
                rule_ref=rule_ref,
                confirmation_status=confirmation_status,
                origin=origin,
                limit=limit,
                cursor=cursor,
            ),
        )

    @server.tool(
        structured_output=True,
        name="get_flow",
        description="Read flow paths, object usage, transitions, or one flow transition.",
    )
    async def get_flow_tool(
        project_ref: str,
        flow_ref: str,
        branch_ref: str | None = None,
        view: str = "paths",
        transition_ref: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "get_flow",
            lambda context: get_flow(
                context,
                project_ref,
                flow_ref,
                branch_ref=branch_ref,
                view=view,
                transition_ref=transition_ref,
            ),
        )

    @server.tool(
        structured_output=True,
        name="list_notifications",
        description="List notifications for the current account.",
    )
    async def list_notifications_tool(
        limit: int = 50, cursor: str | None = None
    ) -> ToolResult:
        return await _invoke(
            "list_notifications",
            lambda context: list_notifications(context, limit=limit, cursor=cursor),
        )

    @server.tool(
        structured_output=True,
        name="get_merge_policy",
        description="Read the project merge policy and its revision.",
    )
    async def get_merge_policy_tool(project_ref: str) -> ToolResult:
        return await _invoke(
            "get_merge_policy",
            lambda context: get_merge_policy(context, project_ref),
        )

    @server.tool(
        structured_output=True,
        name="get_candidate_group",
        description="Read one candidate group with its choices in a branch workspace.",
    )
    async def get_candidate_group_tool(
        project_ref: str,
        group_ref: str,
        branch_ref: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "get_candidate_group",
            lambda context: get_candidate_group(
                context, project_ref, group_ref, branch_ref=branch_ref
            ),
        )

    @server.tool(
        structured_output=True,
        name="preview_candidate",
        description="Dry-run a typed-operations candidate without changing the model.",
    )
    async def preview_candidate_tool(
        project_ref: str,
        choice_ref: str,
        branch_ref: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "preview_candidate",
            lambda context: preview_candidate(
                context, project_ref, choice_ref, branch_ref=branch_ref
            ),
        )

    @server.tool(
        structured_output=True,
        name="get_merge_request",
        description="Read merge request detail or its three-way merge preview.",
    )
    async def get_merge_request_tool(
        project_ref: str, mr_ref: str, view: str = "detail"
    ) -> ToolResult:
        return await _invoke(
            "get_merge_request",
            lambda context: get_merge_request(context, project_ref, mr_ref, view=view),
        )

    @server.tool(
        structured_output=True,
        name="preview_merge_request",
        description="Precompute an MR change summary between two branch heads without creating an MR.",
    )
    async def preview_merge_request_tool(
        project_ref: str,
        source_branch_ref: str,
        target_branch_ref: str,
    ) -> ToolResult:
        return await _invoke(
            "preview_merge_request",
            lambda context: preview_merge_request(
                context, project_ref, source_branch_ref, target_branch_ref
            ),
        )

    @server.tool(
        structured_output=True,
        name="get_diff",
        description="Compute semantic differences between refs for a project.",
    )
    async def get_diff_tool(
        project_ref: str,
        branch_ref: str | None = None,
        base_ref: str | None = None,
        target_ref: str | None = None,
        entity_type: str | None = None,
        change_type: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> ToolResult:
        return await _invoke(
            "get_diff",
            lambda context: get_diff(
                context,
                project_ref,
                branch_ref=branch_ref,
                base_ref=base_ref,
                target_ref=target_ref,
                entity_type=entity_type,
                change_type=change_type,
                limit=limit,
                offset=offset,
            ),
        )

    @server.tool(
        structured_output=True,
        name="get_entity_diff",
        description="Read one entity's semantic diff between refs.",
    )
    async def get_entity_diff_tool(
        project_ref: str,
        entity_uuid: str,
        branch_ref: str | None = None,
        base_ref: str | None = None,
        target_ref: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "get_entity_diff",
            lambda context: get_entity_diff(
                context,
                project_ref,
                entity_uuid,
                branch_ref=branch_ref,
                base_ref=base_ref,
                target_ref=target_ref,
            ),
        )

    @server.tool(
        structured_output=True,
        name="preview_scope_impact",
        description="Preview the impact of changing a feature scope status.",
    )
    async def preview_scope_impact_tool(
        project_ref: str,
        feature_ref: str,
        next_status: str,
        branch_ref: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "preview_scope_impact",
            lambda context: preview_scope_impact(
                context,
                project_ref,
                feature_ref,
                next_status,
                branch_ref=branch_ref,
            ),
        )

    @server.tool(
        structured_output=True,
        name="get_branch",
        description="Read one branch's detail with its permissions and head commit.",
    )
    async def get_branch_tool(project_ref: str, branch_ref: str) -> ToolResult:
        return await _invoke(
            "get_branch",
            lambda context: get_branch(context, project_ref, branch_ref),
        )

    @server.tool(
        structured_output=True,
        name="get_active_branch",
        description="Read the current account's active branch preference for a project.",
    )
    async def get_active_branch_tool(project_ref: str) -> ToolResult:
        return await _invoke(
            "get_active_branch",
            lambda context: get_active_branch(context, project_ref),
        )

    @server.tool(
        structured_output=True,
        name="get_quality_metrics",
        description="Read aggregated issue-repair and choice quality metrics for a project.",
    )
    async def get_quality_metrics_tool(project_ref: str) -> ToolResult:
        return await _invoke(
            "get_quality_metrics",
            lambda context: get_quality_metrics(context, project_ref),
        )

    @server.tool(
        structured_output=True,
        name="get_next_suggestion",
        description="Read the next suggestion or the rediagnose status for a branch stage.",
    )
    async def get_next_suggestion_tool(
        project_ref: str,
        branch_ref: str | None = None,
        stage: str = "what",
        view: str = "suggestion",
        execution_ref: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "get_next_suggestion",
            lambda context: get_next_suggestion(
                context,
                project_ref,
                branch_ref=branch_ref,
                stage=stage,
                view=view,
                execution_ref=execution_ref,
            ),
        )

    @server.tool(
        structured_output=True,
        name="get_prototype_preview",
        description="Read the latest prototype preview for a branch workspace.",
    )
    async def get_prototype_preview_tool(
        project_ref: str, branch_ref: str | None = None
    ) -> ToolResult:
        return await _invoke(
            "get_prototype_preview",
            lambda context: get_prototype_preview(
                context, project_ref, branch_ref=branch_ref
            ),
        )

    @server.tool(
        structured_output=True,
        name="get_ai_session",
        description="Read an AI add session and optionally its messages within a project.",
    )
    async def get_ai_session_tool(
        project_ref: str,
        session_id: int,
        include_messages: bool = True,
    ) -> ToolResult:
        return await _invoke(
            "get_ai_session",
            lambda context: get_ai_session(
                context,
                project_ref,
                session_id,
                include_messages=include_messages,
            ),
        )

    @server.tool(
        structured_output=True,
        name="get_knowledge_config",
        description="Read whether the knowledge base is enabled.",
    )
    async def get_knowledge_config_tool() -> ToolResult:
        return await _invoke(
            "get_knowledge_config",
            lambda context: get_knowledge_config(context),
        )

    @server.tool(
        structured_output=True,
        name="list_account_knowledge_documents",
        description="List documents in one account knowledge workspace.",
    )
    async def list_account_knowledge_documents_tool(
        workspace_id: str,
        limit: int = 100,
        cursor: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "list_account_knowledge_documents",
            lambda context: list_account_knowledge_documents(
                context, workspace_id, limit=limit, cursor=cursor
            ),
        )

    @server.tool(
        structured_output=True,
        name="list_project_knowledge_documents",
        description="List project knowledge documents.",
    )
    async def list_project_knowledge_documents_tool(
        project_ref: str,
        limit: int = 100,
        cursor: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "list_project_knowledge_documents",
            lambda context: list_project_knowledge_documents(
                context, project_ref, limit=limit, cursor=cursor
            ),
        )

    @server.tool(
        structured_output=True,
        name="list_project_creation_choices",
        description="List open project creation choice groups, or read one by group id.",
    )
    async def list_project_creation_choices_tool(
        group_id: str | None = None,
        status: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "list_project_creation_choices",
            lambda context: list_project_creation_choices(
                context, group_id=group_id, status=status
            ),
        )

    @server.tool(
        structured_output=True,
        name="get_activity",
        description="Read workspace activity events after a cursor.",
    )
    async def get_activity_tool(
        project_ref: str,
        branch_ref: str | None = None,
        after: str | None = None,
        limit: int = 100,
    ) -> ToolResult:
        return await _invoke(
            "get_activity",
            lambda context: get_activity(
                context,
                project_ref,
                branch_ref=branch_ref,
                after=after,
                limit=limit,
            ),
        )

    @server.tool(
        structured_output=True,
        name="get_projection",
        description="Read the shared workspace projection in the requested scope with ReadRef and cursor.",
    )
    async def get_projection_tool(
        project_ref: str,
        branch_ref: str | None = None,
        read_ref: dict[str, Any] | str | None = None,
        scope: str = "full",
        limit: int | None = None,
        cursor: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "get_projection",
            lambda context: get_projection(
                context,
                project_ref,
                branch_ref=branch_ref,
                read_ref=read_ref,
                scope=scope,
                limit=limit,
                cursor=cursor,
            ),
        )

    @server.tool(
        structured_output=True,
        name="list_jobs",
        description="List job projections for a project with stable job refs.",
    )
    async def list_jobs_tool(project_ref: str) -> ToolResult:
        return await _invoke(
            "list_jobs", lambda context: list_jobs(context, project_ref)
        )

    @server.tool(
        structured_output=True,
        name="get_confirmation_basis",
        description="Read confirmation bindings for a branch workspace.",
    )
    async def get_confirmation_basis_tool(
        project_ref: str, branch_ref: str | None = None
    ) -> ToolResult:
        return await _invoke(
            "get_confirmation_basis",
            lambda context: get_confirmation_basis(
                context, project_ref, branch_ref=branch_ref
            ),
        )

    @server.tool(
        structured_output=True,
        name="get_confirmation_summary",
        description="Read confirmation task and AI-assumption summary for a branch workspace.",
    )
    async def get_confirmation_summary_tool(
        project_ref: str, branch_ref: str | None = None
    ) -> ToolResult:
        return await _invoke(
            "get_confirmation_summary",
            lambda context: get_confirmation_summary(
                context, project_ref, branch_ref=branch_ref
            ),
        )


    @server.tool(
        structured_output=True,
        name="create_project",
        description="Create a blank project from explicit name and initial intent without any model call.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def create_project_tool(
        name: str,
        initial_intent: str,
        description: str = "",
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "create_project",
            lambda context: create_project(
                context,
                name,
                initial_intent,
                description=description,
                idempotency_key=idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="create_branch",
        description="Create a task branch from an explicit source branch or commit.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def create_branch_tool(
        project_ref: str,
        name: str,
        source_branch_public_id: str | None = None,
        source_commit_public_id: str | None = None,
        description: str | None = None,
        source_mode: str | None = None,
        source_workspace_revision: int | None = None,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "create_branch",
            lambda context: create_branch(
                context,
                project_ref,
                name,
                source_branch_public_id=source_branch_public_id,
                source_commit_public_id=source_commit_public_id,
                description=description,
                source_mode=source_mode,
                source_workspace_revision=source_workspace_revision,
                idempotency_key=idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="apply_changes",
        description=(
            "Apply typed requirement operations through the shared apply engine. "
            "Each operations item is {\"op\":\"create|update|delete\",\"kind\":"
            "\"actor|feature|scenario|acceptance_criterion|business_object|flow|domain_rule\","
            "\"client_ref\":\"<your temporary key>\",\"fields\":{...}} for create, or "
            "{\"op\":\"update|delete\",\"kind\":\"...\",\"ref\":{\"kind\":\"...\",\"logical_uuid\":"
            "\"<stable uuid>\"},\"fields\":{...}} for update/delete. Parent, feature, actor and "
            "scenario links are stable refs: {\"kind\":\"feature|actor|scenario\","
            "\"logical_uuid\":\"<uuid>\"}; do not use numeric ids or invented field names. "
            "A new feature may omit parent (top-level business feature) or use "
            "fields.parent={\"kind\":\"feature\",\"logical_uuid\":\"<uuid>\"}. A scenario create "
            "needs fields.name, fields.content, fields.feature=<feature ref>, fields.actor=<actor ref>. "
            "An acceptance_criterion create needs fields.content and fields.scenario=<scenario ref>. "
            "Use read tools first to obtain the stable logical_uuid; expected_model_revision must be "
            "the current model revision from the read. Example: [{\"op\":\"create\",\"kind\":\"feature\","
            "\"client_ref\":\"checkout\",\"fields\":{\"name\":\"Checkout\",\"description\":\"...\"}}]."
        ),
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True),
    )
    async def apply_changes_tool(
        project_ref: Annotated[str, Field(description="Project public id / project_ref.")],
        branch_ref: Annotated[str, Field(description="Editable branch public id / branch_ref.")],
        operations: Annotated[
            list[dict[str, Any]],
            Field(description="Typed operations. Create uses op/kind/client_ref/fields; update/delete uses op/kind/ref/fields. Stable object refs use kind + logical_uuid."),
        ],
        expected_model_revision: Annotated[
            int | None,
            Field(description="Current workspace model revision obtained from the preceding read; do not guess or reuse a stale revision."),
        ] = None,
        idempotency_key: Annotated[
            str | None,
            Field(description="Stable retry key for this logical write. Reuse the same key only to replay the same request."),
        ] = None,
        confirmation_status: Annotated[
            str | None,
            Field(description="Optional confirmation status for created/updated nodes, e.g. ai_assumption, needs_confirmation, confirmed."),
        ] = None,
    ) -> ToolResult:
        return await _invoke(
            "apply_changes",
            lambda context: apply_changes(
                context,
                project_ref,
                branch_ref,
                operations,
                expected_model_revision=expected_model_revision,
                idempotency_key=idempotency_key,
                confirmation_status=confirmation_status,
            ),
        )

    @server.tool(
        structured_output=True,
        name="apply_and_commit",
        description="Apply typed operations, including deletes, and create the branch commit in one shared transaction.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True),
    )
    async def apply_and_commit_tool(
        project_ref: str,
        branch_ref: str,
        operations: list[dict[str, Any]],
        message: str,
        expected_model_revision: int | None = None,
        expected_head_commit_public_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "apply_and_commit",
            lambda context: apply_and_commit(
                context,
                project_ref,
                branch_ref,
                operations,
                message,
                expected_model_revision=expected_model_revision,
                expected_head_commit_public_id=expected_head_commit_public_id,
                idempotency_key=idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="create_commit",
        description="Create a commit for the current branch workspace using shared version-control rules.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def create_commit_tool(
        project_ref: str,
        branch_ref: str,
        message: str,
        expected_model_revision: int | None = None,
        expected_head_commit_public_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "create_commit",
            lambda context: create_commit(
                context,
                project_ref,
                branch_ref,
                message,
                expected_model_revision=expected_model_revision,
                expected_head_commit_public_id=expected_head_commit_public_id,
                idempotency_key=idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="create_merge_request",
        description="Create a real merge request between a source and target branch.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def create_merge_request_tool(
        project_ref: str,
        title: str,
        source_branch_public_id: str,
        target_branch_public_id: str,
        description: str | None = None,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "create_merge_request",
            lambda context: create_merge_request(
                context,
                project_ref,
                title,
                source_branch_public_id,
                target_branch_public_id,
                description=description,
                idempotency_key=idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="review_merge_request",
        description="Record the authenticated reviewer decision on a merge request; reviewer rights never become edit rights.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False),
    )
    async def review_merge_request_tool(
        project_ref: str,
        mr_ref: str,
        decision: str = "approved",
        comment: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "review_merge_request",
            lambda context: review_merge_request(
                context, project_ref, mr_ref, decision=decision, comment=comment
            ),
        )

    @server.tool(
        structured_output=True,
        name="close_merge_request",
        description="Close an open merge request as the authenticated project member.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False),
    )
    async def close_merge_request_tool(project_ref: str, mr_ref: str) -> ToolResult:
        return await _invoke(
            "close_merge_request",
            lambda context: close_merge_request(context, project_ref, mr_ref),
        )

    @server.tool(
        structured_output=True,
        name="merge_merge_request",
        description="Merge a reviewed merge request using explicit base/source/target heads and resolutions.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True),
    )
    async def merge_merge_request_tool(
        project_ref: str,
        mr_ref: str,
        payload: dict[str, Any],
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "merge_merge_request",
            lambda context: merge_merge_request(
                context, project_ref, mr_ref, payload, idempotency_key=idempotency_key
            ),
        )

    @server.tool(
        structured_output=True,
        name="accept_candidate",
        description="Accept a choice candidate through the same candidate decision service used by Web.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def accept_candidate_tool(
        project_ref: str,
        branch_ref: str,
        choice_id: int,
        expected_model_revision: int | None = None,
        force: bool = False,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "accept_candidate",
            lambda context: accept_choice(
                context,
                project_ref,
                branch_ref,
                choice_id,
                expected_model_revision=expected_model_revision,
                force=force,
                idempotency_key=idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="decide_task",
        description="Decide a confirmation task using the shared task service and real project role.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def decide_task_tool(
        project_ref: str,
        task_ref: str,
        decision: str,
        note: str | None = None,
        expected_model_revision: int | None = None,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "decide_task",
            lambda context: decide_task(
                context,
                project_ref,
                task_ref,
                decision,
                note=note,
                expected_model_revision=expected_model_revision,
                idempotency_key=idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="export_project",
        description="Export the project from its real branch state; returns content and stable refs, not a duplicate frontend database.",
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True),
    )
    async def export_project_tool(
        project_ref: str,
        branch_ref: str | None = None,
        format: str = "markdown",
        read_ref: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "export_project",
            lambda context: export_project(
                context,
                project_ref,
                branch_ref=branch_ref,
                format=format,
                read_ref=read_ref,
            ),
        )

    @server.tool(
        structured_output=True,
        name="get_job",
        description="Read the same A07 job projection returned to Web by stable job ref.",
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True),
    )
    async def get_job_tool(project_ref: str, job_ref: str) -> ToolResult:
        return await _invoke(
            "get_job",
            lambda context: get_job(context, project_ref, job_ref),
        )


    @server.tool(
        structured_output=True,
        name="update_requirements_text",
        description="Update the explicit project requirements document with an expected workspace revision.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def update_requirements_text_tool(
        project_ref: str,
        branch_ref: str,
        user_requirements: str,
        expected_model_revision: int,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "update_requirements_text",
            lambda context: update_requirements_text(
                context,
                project_ref,
                branch_ref,
                user_requirements,
                expected_model_revision,
                idempotency_key=idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="reject_candidate",
        description="Reject one choice candidate through the shared decision service.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def reject_candidate_tool(
        project_ref: str,
        branch_ref: str,
        choice_id: int,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "reject_candidate",
            lambda context: reject_choice(
                context, project_ref, branch_ref, choice_id, idempotency_key=idempotency_key
            ),
        )

    @server.tool(
        structured_output=True,
        name="discard_candidate_group",
        description="Discard a whole choice group through the shared decision service.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True),
    )
    async def discard_candidate_group_tool(
        project_ref: str,
        branch_ref: str,
        group_id: int,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "discard_candidate_group",
            lambda context: discard_choice_group(
                context, project_ref, branch_ref, group_id, idempotency_key=idempotency_key
            ),
        )

    @server.tool(
        structured_output=True,
        name="create_confirmation_task",
        description="Create a real confirmation task for one node and assigned project member.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def create_confirmation_task_tool(
        project_ref: str,
        branch_ref: str,
        node_kind: str,
        node_id: int,
        assigned_to_user_id: int,
        title: str | None = None,
        description: str | None = None,
        expected_model_revision: int | None = None,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "create_confirmation_task",
            lambda context: create_confirmation_task(
                context,
                project_ref,
                branch_ref,
                node_kind,
                node_id,
                assigned_to_user_id,
                title=title,
                description=description,
                expected_model_revision=expected_model_revision,
                idempotency_key=idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="cancel_task",
        description="Cancel a confirmation task through the shared task service.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True),
    )
    async def cancel_task_tool(
        project_ref: str, task_ref: str, idempotency_key: str | None = None
    ) -> ToolResult:
        return await _invoke(
            "cancel_task",
            lambda context: cancel_task(
                context, project_ref, task_ref, idempotency_key=idempotency_key
            ),
        )


    @server.tool(
        structured_output=True,
        name="create_candidate_group",
        description="Create a real choice group from explicit candidate proposals; no model call is required.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def create_candidate_group_tool(
        project_ref: str,
        branch_ref: str,
        candidates: list[dict[str, Any]],
        source_type: str | None = None,
        source_id: str | None = None,
        issue_code: str | None = None,
        issue_id: str | None = None,
        stage: str | None = None,
        target: dict[str, Any] | None = None,
        context_hash: str | None = None,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "create_candidate_group",
            lambda context: create_candidate_group(
                context,
                project_ref,
                branch_ref,
                candidates,
                source_type=source_type,
                source_id=source_id,
                issue_code=issue_code,
                issue_id=issue_id,
                stage=stage,
                target=target,
                context_hash=context_hash,
                idempotency_key=idempotency_key,
            ),
        )


    @server.tool(
        structured_output=True,
        name="update_project",
        description="Update explicit project name and description through the shared project service.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def update_project_tool(
        project_ref: str,
        name: str,
        description: str,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "update_project",
            lambda context: update_project(
                context, project_ref, name, description, idempotency_key=idempotency_key
            ),
        )

    @server.tool(
        structured_output=True,
        name="delete_project",
        description="Delete a project as its authorized owner; this is destructive.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False),
    )
    async def delete_project_tool(
        project_ref: str, idempotency_key: str | None = None
    ) -> ToolResult:
        return await _invoke(
            "delete_project",
            lambda context: delete_project(
                context, project_ref, idempotency_key=idempotency_key
            ),
        )

    @server.tool(
        structured_output=True,
        name="add_project_member",
        description="Add an existing account to a project with an explicit role.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def add_project_member_tool(
        project_ref: str,
        email: str,
        role: str,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "add_project_member",
            lambda context: add_project_member(
                context, project_ref, email, role, idempotency_key=idempotency_key
            ),
        )

    @server.tool(
        structured_output=True,
        name="update_project_member",
        description="Change a project member role or status.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def update_project_member_tool(
        project_ref: str,
        member_id: int,
        role: str,
        status: str,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "update_project_member",
            lambda context: update_project_member(
                context,
                project_ref,
                member_id,
                role,
                status,
                idempotency_key=idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="remove_project_member",
        description="Remove a project member as an authorized owner.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True),
    )
    async def remove_project_member_tool(
        project_ref: str,
        member_id: int,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "remove_project_member",
            lambda context: remove_project_member(
                context, project_ref, member_id, idempotency_key=idempotency_key
            ),
        )


    @server.tool(
        structured_output=True,
        name="rename_branch",
        description="Rename a branch or update its description through the shared version service.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def rename_branch_tool(
        project_ref: str,
        branch_ref: str,
        name: str,
        description: str | None = None,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "rename_branch",
            lambda context: rename_branch(
                context, project_ref, branch_ref, name, description, idempotency_key
            ),
        )

    @server.tool(
        structured_output=True,
        name="delete_branch",
        description="Delete a branch as an authorized project member.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False),
    )
    async def delete_branch_tool(
        project_ref: str, branch_ref: str, idempotency_key: str | None = None
    ) -> ToolResult:
        return await _invoke(
            "delete_branch",
            lambda context: delete_branch(
                context, project_ref, branch_ref, idempotency_key=idempotency_key
            ),
        )

    @server.tool(
        structured_output=True,
        name="transfer_branch_responsibility",
        description="Transfer branch responsibility to an explicit user.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def transfer_branch_responsibility_tool(
        project_ref: str,
        branch_ref: str,
        responsible_user_id: int,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "transfer_branch_responsibility",
            lambda context: transfer_branch_responsibility(
                context,
                project_ref,
                branch_ref,
                responsible_user_id,
                idempotency_key=idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="revert_commit",
        description="Revert a commit onto the current branch as a new commit.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def revert_commit_tool(
        project_ref: str,
        branch_ref: str,
        commit_ref: str,
        message: str | None = None,
        expected_model_revision: int | None = None,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "revert_commit",
            lambda context: revert_commit(
                context,
                project_ref,
                branch_ref,
                commit_ref,
                message,
                expected_model_revision=expected_model_revision,
                idempotency_key=idempotency_key,
            ),
        )


    @server.tool(
        structured_output=True,
        name="confirm_generation_draft",
        description="Confirm an explicit actor/feature/flow/scenario/acceptance-criteria/scope generation draft through its shared service.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def confirm_generation_draft_tool(
        kind: str,
        project_ref: str,
        branch_ref: str,
        draft_id: str,
        expected_model_revision: int,
        generate_acceptance_criteria: bool = False,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "confirm_generation_draft",
            lambda context: confirm_generation_draft(
                context,
                kind,
                project_ref,
                branch_ref,
                draft_id,
                expected_model_revision,
                generate_acceptance_criteria=generate_acceptance_criteria,
                idempotency_key=idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="discard_generation_draft",
        description="Discard an explicit generation draft owned by the current account.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False),
    )
    async def discard_generation_draft_tool(kind: str, draft_id: str) -> ToolResult:
        return await _invoke(
            "discard_generation_draft",
            lambda context: discard_generation_draft(context, kind, draft_id),
        )

    @server.tool(
        structured_output=True,
        name="confirm_project_creation_draft",
        description="Confirm an existing project creation draft through the shared creation service.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def confirm_project_creation_draft_tool(
        draft_id: str, idempotency_key: str | None = None
    ) -> ToolResult:
        return await _invoke(
            "confirm_project_creation_draft",
            lambda context: confirm_project_creation_draft(
                context, draft_id, idempotency_key=idempotency_key
            ),
        )

    @server.tool(
        structured_output=True,
        name="discard_project_creation_draft",
        description="Discard an existing project creation draft owned by the current account.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False),
    )
    async def discard_project_creation_draft_tool(draft_id: str) -> ToolResult:
        return await _invoke(
            "discard_project_creation_draft",
            lambda context: discard_project_creation_draft(context, draft_id),
        )


    @server.tool(
        structured_output=True,
        name="accept_project_creation_choice",
        description="Accept one explicit project-creation choice and provision its project.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def accept_project_creation_choice_tool(
        group_id: str, choice_id: str, idempotency_key: str | None = None
    ) -> ToolResult:
        return await _invoke(
            "accept_project_creation_choice",
            lambda context: accept_project_creation_choice(
                context, group_id, choice_id, idempotency_key=idempotency_key
            ),
        )

    @server.tool(
        structured_output=True,
        name="defer_project_creation_choice",
        description="Defer an explicit project-creation choice group.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def defer_project_creation_choice_tool(
        group_id: str, idempotency_key: str | None = None
    ) -> ToolResult:
        return await _invoke(
            "defer_project_creation_choice",
            lambda context: defer_project_creation_choice(
                context, group_id, idempotency_key=idempotency_key
            ),
        )

    @server.tool(
        structured_output=True,
        name="discard_project_creation_choice",
        description="Discard an explicit project-creation choice group.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False),
    )
    async def discard_project_creation_choice_tool(group_id: str) -> ToolResult:
        return await _invoke(
            "discard_project_creation_choice",
            lambda context: discard_project_creation_choice(context, group_id),
        )


    @server.tool(
        structured_output=True,
        name="inline_export_json",
        description="Export caller-provided structured JSON without a project, commit or candidate.",
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True),
    )
    async def inline_export_json_tool(payload: dict[str, Any]) -> ToolResult:
        return await _invoke(
            "inline_export_json",
            lambda context: inline_export_json(context, payload),
        )

    @server.tool(
        structured_output=True,
        name="inline_semantic_compare",
        description="Compare two caller-provided requirement states without creating a project.",
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True),
    )
    async def inline_semantic_compare_tool(
        left: dict[str, Any], right: dict[str, Any]
    ) -> ToolResult:
        return await _invoke(
            "inline_semantic_compare",
            lambda context: inline_semantic_compare(context, left, right),
        )


    @server.tool(
        structured_output=True,
        name="generate_acceptance_criteria_inline",
        description=(
            "Generate acceptance-criteria suggestions directly from a structured scenario "
            "without creating or touching any project. Requires the account or server model configuration."
        ),
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True),
    )
    async def generate_acceptance_criteria_inline_tool(
        scenario_name: str,
        scenario_content: str,
        actor_name: str = "",
        actor_description: str = "",
        feature_name: str = "",
        feature_description: str = "",
        user_requirements: str = "",
        user_feedback: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "generate_acceptance_criteria_inline",
            lambda context: generate_acceptance_criteria_inline(
                context,
                scenario_name=scenario_name,
                scenario_content=scenario_content,
                actor_name=actor_name,
                actor_description=actor_description,
                feature_name=feature_name,
                feature_description=feature_description,
                user_requirements=user_requirements,
                user_feedback=user_feedback,
            ),
        )


    @server.tool(
        structured_output=True,
        name="update_project_configuration",
        description="Update project content-locale configuration through the shared configuration service.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def update_project_configuration_tool(
        ctx: Context,
        project_ref: str,
        content_locale: str | None = None,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        raw = _raw_arguments(ctx)
        content_locale_provided = (
            "content_locale" in raw if raw is not None else content_locale is not None
        )
        return await _invoke(
            "update_project_configuration",
            lambda context: update_project_configuration(
                context,
                project_ref,
                content_locale,
                content_locale_provided=content_locale_provided,
                idempotency_key=idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="update_generation_strategies",
        description="Update project generation strategy configuration.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def update_generation_strategies_tool(
        project_ref: str,
        payload: dict[str, Any],
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "update_generation_strategies",
            lambda context: update_generation_strategies(
                context,
                project_ref,
                payload,
                idempotency_key=idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="transition_project_stage",
        description="Advance the project stage through the shared stage transition service.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def transition_project_stage_tool(
        project_ref: str,
        action: str,
        force: bool = False,
        branch_ref: str | None = None,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "transition_project_stage",
            lambda context: transition_project_stage(
                context,
                project_ref,
                action,
                force,
                branch_ref,
                idempotency_key=idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="delete_perception_slot",
        description="Delete the current perception slot from a branch workspace.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False),
    )
    async def delete_perception_slot_tool(
        project_ref: str,
        branch_ref: str,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "delete_perception_slot",
            lambda context: delete_perception_slot(
                context,
                project_ref,
                branch_ref,
                idempotency_key=idempotency_key,
            ),
        )


    @server.tool(
        structured_output=True,
        name="update_finding_status",
        description="Update a finding override status through the shared diagnostics service.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def update_finding_status_tool(
        project_ref: str,
        branch_ref: str,
        finding_id: str,
        status: str,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "update_finding_status",
            lambda context: update_finding_status(
                context,
                project_ref,
                branch_ref,
                finding_id,
                status,
                idempotency_key=idempotency_key,
            ),
        )


    @server.tool(
        structured_output=True,
        name="create_knowledge_workspace",
        description="Create the account knowledge workspace through the shared knowledge service.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def create_knowledge_workspace_tool() -> ToolResult:
        return await _invoke("create_knowledge_workspace", lambda context: create_knowledge_workspace(context))

    @server.tool(
        structured_output=True,
        name="upload_knowledge_document",
        description="Upload a base64-encoded account knowledge document.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def upload_knowledge_document_tool(
        workspace_id: str,
        filename: str,
        content_type: str,
        content_base64: str,
    ) -> ToolResult:
        return await _invoke(
            "upload_knowledge_document",
            lambda context: upload_knowledge_document(
                context, workspace_id, filename, content_type, content_base64
            ),
        )

    @server.tool(
        structured_output=True,
        name="delete_knowledge_document",
        description="Delete one account knowledge document.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False),
    )
    async def delete_knowledge_document_tool(workspace_id: str, document_id: str) -> ToolResult:
        return await _invoke(
            "delete_knowledge_document",
            lambda context: delete_knowledge_document(context, workspace_id, document_id),
        )

    @server.tool(
        structured_output=True,
        name="retry_knowledge_document",
        description="Retry ingestion of one account knowledge document.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def retry_knowledge_document_tool(workspace_id: str, document_id: str) -> ToolResult:
        return await _invoke(
            "retry_knowledge_document",
            lambda context: retry_knowledge_document(context, workspace_id, document_id),
        )

    @server.tool(
        structured_output=True,
        name="upload_project_knowledge_document",
        description="Upload a base64-encoded project knowledge document.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def upload_project_knowledge_document_tool(
        project_ref: str,
        filename: str,
        content_type: str,
        content_base64: str,
    ) -> ToolResult:
        return await _invoke(
            "upload_project_knowledge_document",
            lambda context: upload_project_knowledge_document(
                context, project_ref, filename, content_type, content_base64
            ),
        )

    @server.tool(
        structured_output=True,
        name="set_project_knowledge_ai_enabled",
        description="Enable or disable AI use of one project knowledge document.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def set_project_knowledge_ai_enabled_tool(
        project_ref: str, document_id: str, ai_enabled: bool
    ) -> ToolResult:
        return await _invoke(
            "set_project_knowledge_ai_enabled",
            lambda context: set_project_knowledge_ai_enabled(
                context, project_ref, document_id, ai_enabled
            ),
        )

    @server.tool(
        structured_output=True,
        name="delete_project_knowledge_document",
        description="Delete one project knowledge document.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False),
    )
    async def delete_project_knowledge_document_tool(
        project_ref: str, document_id: str
    ) -> ToolResult:
        return await _invoke(
            "delete_project_knowledge_document",
            lambda context: delete_project_knowledge_document(
                context, project_ref, document_id
            ),
        )

    @server.tool(
        structured_output=True,
        name="retry_project_knowledge_document",
        description="Retry ingestion of one project knowledge document.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def retry_project_knowledge_document_tool(
        project_ref: str, document_id: str
    ) -> ToolResult:
        return await _invoke(
            "retry_project_knowledge_document",
            lambda context: retry_project_knowledge_document(
                context, project_ref, document_id
            ),
        )


    def _register_requirement_writer(tool_name: str, kind: str):
        async def _tool(
            operation: Annotated[str, Field(description="create, update, or delete.")],
            project_ref: Annotated[str, Field(description="Project public id / project_ref.")],
            branch_ref: Annotated[str, Field(description="Editable branch public id / branch_ref.")],
            fields: Annotated[
                dict[str, Any] | None,
                Field(description="Kind-specific fields for create/update; see this tool's description for exact field names and stable refs."),
            ] = None,
            object_ref: Annotated[
                str | None,
                Field(description="Stable object reference required for update/delete: '<kind>:<stable logical_uuid>', e.g. 'scenario:<uuid>' or 'acceptance_criterion:<uuid>'."),
            ] = None,
            expected_model_revision: Annotated[
                int,
                Field(description="Current branch workspace model revision from the preceding read; do not guess."),
            ] = 1,
            idempotency_key: Annotated[
                str | None,
                Field(description="Stable retry key for this logical write; reuse only for the same request."),
            ] = None,
        ) -> ToolResult:
            return await _invoke(
                tool_name,
                lambda context: write_requirement_kind(
                    context,
                    kind,
                    operation,
                    project_ref,
                    branch_ref,
                    fields,
                    object_ref,
                    expected_model_revision,
                    idempotency_key,
                ),
            )

        _tool.__name__ = f"{tool_name}_tool"
        descriptions = {
            "write_actor": (
                "Create/update/delete an actor. Create/update fields: name, description. "
                "Update/delete require object_ref 'actor:<logical_uuid>'. "
                "Example create: {operation:'create', fields:{name:'Student', description:'...'}}."
            ),
            "write_feature": (
                "Create/update/delete a feature. Create fields: name, description, optional "
                "actors=[{'kind':'actor','logical_uuid':'<uuid>'}], and optional "
                "parent={'kind':'feature','logical_uuid':'<uuid>'}; omit parent for a top-level "
                "business feature. Update/delete require object_ref 'feature:<logical_uuid>'. "
                "Example create: {operation:'create', fields:{name:'Checkout', description:'...'}}."
            ),
            "write_scenario": (
                "Create/update/delete a scenario. Create fields: name, content, feature="
                "{'kind':'feature','logical_uuid':'<uuid>'}, actor={'kind':'actor','logical_uuid':'<uuid>'}. "
                "Update fields: name and/or content; delete needs no fields. Update/delete require "
                "object_ref 'scenario:<logical_uuid>'. Example create: {operation:'create', "
                "fields:{name:'Pickup', content:'...', feature:{kind:'feature', logical_uuid:'<uuid>'}, "
                "actor:{kind:'actor', logical_uuid:'<uuid>'}}}."
            ),
            "write_acceptance_criterion": (
                "Create/update/delete an acceptance criterion. Create fields: content (full "
                "Given/When/Then text), optional position, scenario={kind:'scenario', logical_uuid:'<uuid>'}. "
                "Update fields: content; delete needs no fields. Update/delete require object_ref "
                "'acceptance_criterion:<logical_uuid>'. Example create: {operation:'create', "
                "fields:{content:'Given a reservation, When 24 hours elapse, Then it is released', "
                "scenario:{kind:'scenario', logical_uuid:'<uuid>'}}}."
            ),
        }
        description = descriptions.get(
            tool_name,
            f"Typed {kind} create/update/delete through the shared requirement apply engine. "
            "Create uses fields; update/delete require object_ref '<kind>:<logical_uuid>'."
        )
        server.tool(
            structured_output=True,
            name=tool_name,
            description=description,
            annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=operation_for_kind(kind), idempotentHint=True),
        )(_tool)

    def operation_for_kind(kind: str) -> bool:
        return True

    for _name, _kind in (
        ("write_actor", "actor"),
        ("write_feature", "feature"),
        ("write_scenario", "scenario"),
        ("write_business_object", "business_object"),
        ("write_flow", "flow"),
        ("write_domain_rule", "domain_rule"),
        ("write_acceptance_criterion", "acceptance_criterion"),
    ):
        _register_requirement_writer(_name, _kind)


    @server.tool(
        structured_output=True,
        name="update_merge_policy",
        description="Update the project merge policy with an explicit policy revision precondition.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def update_merge_policy_tool(
        project_ref: str,
        policy: str,
        expected_policy_revision: int,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "update_merge_policy",
            lambda context: update_merge_policy(
                context,
                project_ref,
                policy,
                expected_policy_revision,
                idempotency_key=idempotency_key,
            ),
        )


    @server.tool(
        structured_output=True,
        name="list_merge_requests",
        description="List merge requests for one project with stable MR refs and status.",
    )
    async def list_merge_requests_tool(
        project_ref: str,
        status: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "list_merge_requests",
            lambda context: list_merge_requests(
                context, project_ref, status=status, limit=limit, cursor=cursor
            ),
        )


    @server.tool(
        structured_output=True,
        name="update_account_preferences",
        description="Update the authenticated account preferred locale.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def update_account_preferences_tool(preferred_locale: str) -> ToolResult:
        return await _invoke(
            "update_account_preferences",
            lambda context: update_account_preferences(context, preferred_locale),
        )


    @server.tool(
        structured_output=True,
        name="set_scope_kano",
        description="Skip or reset scope Kano analysis for the explicit branch workspace.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def set_scope_kano_tool(
        project_ref: str,
        branch_ref: str,
        status: str,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "set_scope_kano",
            lambda context: set_scope_kano(
                context, project_ref, branch_ref, status, idempotency_key
            ),
        )


    @server.tool(
        structured_output=True,
        name="update_node_status",
        description="Update a node confirmation status through the shared node-status command.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def update_node_status_tool(
        project_ref: str,
        branch_ref: str,
        node_kind: str,
        node_id: int,
        confirmation_status: str,
        expected_model_revision: int,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "update_node_status",
            lambda context: update_node_status(
                context,
                project_ref,
                branch_ref,
                node_kind,
                node_id,
                confirmation_status,
                expected_model_revision,
                idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="mark_notifications_read",
        description="Mark explicit account notifications as read.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def mark_notifications_read_tool(notification_ids: list[int]) -> ToolResult:
        return await _invoke(
            "mark_notifications_read",
            lambda context: mark_notifications_read(context, notification_ids),
        )

    @server.tool(
        structured_output=True,
        name="get_shadow_draft",
        description="Read the active shadow preview draft or one draft by draft id.",
    )
    async def get_shadow_draft_tool(
        project_ref: str,
        branch_ref: str | None = None,
        draft_id: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "get_shadow_draft",
            lambda context: get_shadow_draft(
                context, project_ref, branch_ref=branch_ref, draft_id=draft_id
            ),
        )

    @server.tool(
        structured_output=True,
        name="ai_explain",
        description="Explain requirements or a workspace scope with the configured model.",
    )
    async def ai_explain_tool(
        question: str,
        project_ref: str | None = None,
        branch_ref: str | None = None,
        scope: dict[str, Any] | None = None,
        requirements: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "ai_explain",
            lambda context: ai_explain(
                context,
                question,
                project_ref=project_ref,
                branch_ref=branch_ref,
                scope=scope,
                requirements=requirements,
            ),
        )

    @server.tool(
        structured_output=True,
        name="interview_project_chat",
        description="Send the interview conversation history to the project interview model.",
    )
    async def interview_project_chat_tool(
        messages: list[dict[str, Any]] | None = None,
    ) -> ToolResult:
        return await _invoke(
            "interview_project_chat",
            lambda context: interview_project_chat(context, messages=messages),
        )

    @server.tool(
        structured_output=True,
        name="export_spl_semantic",
        description="Export a project branch as semantic SPL using the configured model.",
    )
    async def export_spl_semantic_tool(
        project_ref: str,
        branch_ref: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "export_spl_semantic",
            lambda context: export_spl_semantic(
                context, project_ref, branch_ref=branch_ref
            ),
        )

    @server.tool(
        structured_output=True,
        name="generate_shadow_draft",
        description="Prepare or generate a shadow preview draft for a branch workspace.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False),
    )
    async def generate_shadow_draft_tool(
        project_ref: str,
        branch_ref: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "generate_shadow_draft",
            lambda context: generate_shadow_draft(
                context, project_ref, branch_ref=branch_ref
            ),
        )

    @server.tool(
        structured_output=True,
        name="regenerate_shadow_draft",
        description="Regenerate an existing shadow preview draft with optional feedback.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False),
    )
    async def regenerate_shadow_draft_tool(
        project_ref: str,
        draft_id: str,
        user_feedback: str | None = None,
        branch_ref: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "regenerate_shadow_draft",
            lambda context: regenerate_shadow_draft(
                context,
                project_ref,
                draft_id,
                user_feedback=user_feedback,
                branch_ref=branch_ref,
            ),
        )

    @server.tool(
        structured_output=True,
        name="commit_shadow_draft",
        description="Commit a ready shadow draft into its workspace through the shared atomic write path.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def commit_shadow_draft_tool(
        project_ref: str,
        draft_id: str,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "commit_shadow_draft",
            lambda context: commit_shadow_draft(
                context, project_ref, draft_id, idempotency_key=idempotency_key
            ),
        )

    @server.tool(
        structured_output=True,
        name="discard_shadow_draft",
        description="Discard a shadow preview draft without writing it to the workspace.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False),
    )
    async def discard_shadow_draft_tool(
        project_ref: str,
        draft_id: str,
        branch_ref: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "discard_shadow_draft",
            lambda context: discard_shadow_draft(
                context, project_ref, draft_id, branch_ref=branch_ref
            ),
        )

    @server.tool(
        structured_output=True,
        name="generate_perception_draft",
        description="Create or regenerate a perception slot-filling draft for a branch workspace.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False),
    )
    async def generate_perception_draft_tool(
        kind: str,
        project_ref: str,
        branch_ref: str | None = None,
        perception_job_id: int | None = None,
        draft_id: str | None = None,
        user_feedback: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "generate_perception_draft",
            lambda context: generate_perception_draft(
                context,
                kind,
                project_ref,
                branch_ref=branch_ref,
                perception_job_id=perception_job_id,
                draft_id=draft_id,
                user_feedback=user_feedback,
            ),
        )

    @server.tool(
        structured_output=True,
        name="confirm_perception_draft",
        description="Confirm a perception slot-filling draft into requirement entities.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def confirm_perception_draft_tool(
        project_ref: str,
        draft_id: str,
        branch_ref: str | None = None,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "confirm_perception_draft",
            lambda context: confirm_perception_draft(
                context,
                project_ref,
                draft_id,
                branch_ref=branch_ref,
                idempotency_key=idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="discard_perception_draft",
        description="Discard a perception slot-filling draft.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False),
    )
    async def discard_perception_draft_tool(
        project_ref: str, draft_id: str
    ) -> ToolResult:
        return await _invoke(
            "discard_perception_draft",
            lambda context: discard_perception_draft(context, project_ref, draft_id),
        )

    @server.tool(
        structured_output=True,
        name="create_ai_session",
        description="Create an AI add/edit session for a project target.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False),
    )
    async def create_ai_session_tool(
        project_ref: str,
        target_type: str,
        anchor: dict[str, Any] | None = None,
        branch_ref: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "create_ai_session",
            lambda context: create_ai_session(
                context,
                project_ref,
                target_type,
                anchor=anchor,
                branch_ref=branch_ref,
            ),
        )

    @server.tool(
        structured_output=True,
        name="send_ai_message",
        description="Send a message in an AI add/edit session and return the assistant reply.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False),
    )
    async def send_ai_message_tool(
        project_ref: str,
        session_id: int,
        content: str,
        branch_ref: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "send_ai_message",
            lambda context: send_ai_message(
                context,
                project_ref,
                session_id,
                content,
                branch_ref=branch_ref,
            ),
        )

    @server.tool(
        structured_output=True,
        name="generate_ai_draft",
        description="Generate an AI object draft from a ready AI add/edit session.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False),
    )
    async def generate_ai_draft_tool(
        project_ref: str,
        session_id: int,
        branch_ref: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "generate_ai_draft",
            lambda context: generate_ai_draft(
                context, project_ref, session_id, branch_ref=branch_ref
            ),
        )

    @server.tool(
        structured_output=True,
        name="confirm_ai_object_draft",
        description="Confirm an AI object generation draft into the requirement model.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def confirm_ai_object_draft_tool(
        project_ref: str,
        draft_id: str,
        branch_ref: str | None = None,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "confirm_ai_object_draft",
            lambda context: confirm_ai_object_draft(
                context,
                project_ref,
                draft_id,
                branch_ref=branch_ref,
                idempotency_key=idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="discard_ai_object_draft",
        description="Discard an AI object generation draft.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False),
    )
    async def discard_ai_object_draft_tool(
        project_ref: str, draft_id: str
    ) -> ToolResult:
        return await _invoke(
            "discard_ai_object_draft",
            lambda context: discard_ai_object_draft(context, project_ref, draft_id),
        )

    @server.tool(
        structured_output=True,
        name="resolve_issue",
        description="Resolve a project issue through the shared issue-repair service.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False),
    )
    async def resolve_issue_tool(
        project_ref: str,
        issue_code: str,
        branch_ref: str | None = None,
        stage: str | None = None,
        target: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        issue_id: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "resolve_issue",
            lambda context: resolve_issue(
                context,
                project_ref,
                issue_code,
                branch_ref=branch_ref,
                stage=stage,
                target=target,
                metadata=metadata,
                issue_id=issue_id,
            ),
        )

    @server.tool(
        structured_output=True,
        name="confirm_issue_repair_draft",
        description="Confirm an issue-repair draft into the requirement model.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def confirm_issue_repair_draft_tool(
        project_ref: str,
        draft_id: str,
        branch_ref: str | None = None,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "confirm_issue_repair_draft",
            lambda context: confirm_issue_repair_draft(
                context,
                project_ref,
                draft_id,
                branch_ref=branch_ref,
                idempotency_key=idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="discard_issue_repair_draft",
        description="Discard an issue-repair draft.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False),
    )
    async def discard_issue_repair_draft_tool(
        project_ref: str,
        draft_id: str,
        branch_ref: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "discard_issue_repair_draft",
            lambda context: discard_issue_repair_draft(
                context, project_ref, draft_id, branch_ref=branch_ref
            ),
        )

    @server.tool(
        structured_output=True,
        name="regenerate_issue_repair_draft",
        description="Regenerate an issue-repair draft with the configured model.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False),
    )
    async def regenerate_issue_repair_draft_tool(
        project_ref: str,
        draft_id: str,
        branch_ref: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "regenerate_issue_repair_draft",
            lambda context: regenerate_issue_repair_draft(
                context, project_ref, draft_id, branch_ref=branch_ref
            ),
        )

    @server.tool(
        structured_output=True,
        name="rediagnose_next_suggestion",
        description="Trigger next-suggestion rediagnosis for a branch stage.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False),
    )
    async def rediagnose_next_suggestion_tool(
        project_ref: str,
        stage: str,
        branch_ref: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "rediagnose_next_suggestion",
            lambda context: rediagnose_next_suggestion(
                context, project_ref, stage, branch_ref=branch_ref
            ),
        )

    @server.tool(
        structured_output=True,
        name="generate_prototype_preview",
        description="Start prototype preview generation for a branch workspace.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False),
    )
    async def generate_prototype_preview_tool(
        project_ref: str,
        branch_ref: str | None = None,
        force_regenerate: bool = True,
    ) -> ToolResult:
        return await _invoke(
            "generate_prototype_preview",
            lambda context: generate_prototype_preview(
                context,
                project_ref,
                branch_ref=branch_ref,
                force_regenerate=force_regenerate,
            ),
        )

    @server.tool(
        structured_output=True,
        name="generate_project_creation_draft",
        description="Generate a project creation draft from requirements without creating a project.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False),
    )
    async def generate_project_creation_draft_tool(
        user_requirements: str,
        draft_id: str | None = None,
        user_feedback: str | None = None,
        project_name: str | None = None,
        project_description: str | None = None,
        knowledge_workspace_id: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "generate_project_creation_draft",
            lambda context: generate_project_creation_draft(
                context,
                user_requirements,
                draft_id=draft_id,
                user_feedback=user_feedback,
                project_name=project_name,
                project_description=project_description,
                knowledge_workspace_id=knowledge_workspace_id,
            ),
        )

    @server.tool(
        structured_output=True,
        name="generate_project_creation_choice",
        description="Generate project creation candidates without creating a project.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False),
    )
    async def generate_project_creation_choice_tool(
        user_requirements: str,
        candidate_count: int | None = None,
        user_feedback: str | None = None,
        knowledge_workspace_id: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "generate_project_creation_choice",
            lambda context: generate_project_creation_choice(
                context,
                user_requirements,
                candidate_count=candidate_count,
                user_feedback=user_feedback,
                knowledge_workspace_id=knowledge_workspace_id,
            ),
        )

    @server.tool(
        structured_output=True,
        name="complete_project_interview",
        description="Finish the project interview and create a project creation draft.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False),
    )
    async def complete_project_interview_tool(
        name: str,
        user_requirements: str,
        description: str = "",
    ) -> ToolResult:
        return await _invoke(
            "complete_project_interview",
            lambda context: complete_project_interview(
                context, name, user_requirements, description=description
            ),
        )

    @server.tool(
        structured_output=True,
        name="refine_requirements_text",
        description="Refine the project requirements document with the configured model.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def refine_requirements_text_tool(
        project_ref: str,
        branch_ref: str | None = None,
        user_feedback: str | None = None,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "refine_requirements_text",
            lambda context: refine_requirements_text(
                context,
                project_ref,
                branch_ref=branch_ref,
                user_feedback=user_feedback,
                idempotency_key=idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="refine_flow",
        description="Run bounded flow refinement and create a candidate choice group.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False),
    )
    async def refine_flow_tool(
        project_ref: str,
        target_kind: str,
        target_ref: str,
        branch_ref: str | None = None,
        focus_text: str | None = None,
        candidate_count: int = 3,
        source_finding_id: str | int | None = None,
    ) -> ToolResult:
        return await _invoke(
            "refine_flow",
            lambda context: refine_flow(
                context,
                project_ref,
                target_kind,
                target_ref,
                branch_ref=branch_ref,
                focus_text=focus_text,
                candidate_count=candidate_count,
                source_finding_id=source_finding_id,
            ),
        )

    @server.tool(
        structured_output=True,
        name="generate_requirement_draft",
        description="Generate or regenerate typed requirement drafts for actor/feature/flow/scenario/acceptance-criteria/scope.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False),
    )
    async def generate_requirement_draft_tool(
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
    ) -> ToolResult:
        return await _invoke(
            "generate_requirement_draft",
            lambda context: generate_requirement_draft(
                context,
                kind,
                project_ref=project_ref,
                branch_ref=branch_ref,
                mode=mode,
                draft_id=draft_id,
                user_requirements=user_requirements,
                user_feedback=user_feedback,
                feature_ref=feature_ref,
                actor_ref=actor_ref,
                scenario_ref=scenario_ref,
                scenario_refs=scenario_refs,
            ),
        )

    @server.tool(
        structured_output=True,
        name="generate_candidate_group",
        description="Generate a candidate choice group with the configured model.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def generate_candidate_group_tool(
        project_ref: str,
        generation_type: str,
        branch_ref: str | None = None,
        target: dict[str, Any] | None = None,
        candidate_count: int | None = None,
        user_feedback: str | None = None,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "generate_candidate_group",
            lambda context: generate_candidate_group(
                context,
                project_ref,
                generation_type,
                branch_ref=branch_ref,
                target=target,
                candidate_count=candidate_count,
                user_feedback=user_feedback,
                idempotency_key=idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="regenerate_candidate_group",
        description="Regenerate a candidate choice group with the configured model.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False),
    )
    async def regenerate_candidate_group_tool(
        project_ref: str,
        group_id: int,
        branch_ref: str | None = None,
        user_feedback: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "regenerate_candidate_group",
            lambda context: regenerate_candidate_group(
                context,
                project_ref,
                group_id,
                branch_ref=branch_ref,
                user_feedback=user_feedback,
            ),
        )

    @server.tool(
        structured_output=True,
        name="regenerate_candidate_choice",
        description="Regenerate one candidate choice with the configured model.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False),
    )
    async def regenerate_candidate_choice_tool(
        project_ref: str,
        choice_id: int,
        branch_ref: str | None = None,
        user_feedback: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "regenerate_candidate_choice",
            lambda context: regenerate_candidate_choice(
                context,
                project_ref,
                choice_id,
                branch_ref=branch_ref,
                user_feedback=user_feedback,
            ),
        )

    @server.tool(
        structured_output=True,
        name="submit_candidate_operations",
        description="Submit a typed-operations candidate group without changing the model.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def submit_candidate_operations_tool(
        project_ref: str,
        title: str,
        operations: list[dict[str, Any]],
        branch_ref: str | None = None,
        rationale: str = "",
        base_revision: int | None = None,
        source: dict[str, Any] | None = None,
        assertions: list[dict[str, Any]] | None = None,
        generation_type: str | None = None,
        source_type: str | None = None,
        source_id: str | None = None,
        origin_endpoint: str | None = None,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "submit_candidate_operations",
            lambda context: submit_candidate_operations(
                context,
                project_ref,
                title,
                operations,
                branch_ref=branch_ref,
                rationale=rationale,
                base_revision=base_revision,
                source=source,
                assertions=assertions,
                generation_type=generation_type,
                source_type=source_type,
                source_id=source_id,
                origin_endpoint=origin_endpoint,
                idempotency_key=idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="add_merge_request_comment",
        description="Add a comment to a merge request.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False),
    )
    async def add_merge_request_comment_tool(
        project_ref: str,
        mr_ref: str,
        comment: str,
        entity_uuid: str | None = None,
        field_path: str | None = None,
        relation_key: str | None = None,
        required: bool = False,
    ) -> ToolResult:
        return await _invoke(
            "add_merge_request_comment",
            lambda context: add_merge_request_comment(
                context,
                project_ref,
                mr_ref,
                comment,
                entity_uuid=entity_uuid,
                field_path=field_path,
                relation_key=relation_key,
                required=required,
            ),
        )

    @server.tool(
        structured_output=True,
        name="resolve_merge_request_comment",
        description="Resolve an active merge request comment.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False),
    )
    async def resolve_merge_request_comment_tool(
        project_ref: str, mr_ref: str, comment_id: int
    ) -> ToolResult:
        return await _invoke(
            "resolve_merge_request_comment",
            lambda context: resolve_merge_request_comment(
                context, project_ref, mr_ref, comment_id
            ),
        )

    @server.tool(
        structured_output=True,
        name="reopen_merge_request_comment",
        description="Reopen a resolved merge request comment.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False),
    )
    async def reopen_merge_request_comment_tool(
        project_ref: str, mr_ref: str, comment_id: int
    ) -> ToolResult:
        return await _invoke(
            "reopen_merge_request_comment",
            lambda context: reopen_merge_request_comment(
                context, project_ref, mr_ref, comment_id
            ),
        )

    @server.tool(
        structured_output=True,
        name="set_active_branch",
        description="Set the current account's active branch preference for a project.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def set_active_branch_tool(
        project_ref: str, branch_name: str
    ) -> ToolResult:
        return await _invoke(
            "set_active_branch",
            lambda context: set_active_branch(context, project_ref, branch_name),
        )

    @server.tool(
        structured_output=True,
        name="delete_generation_strategies",
        description="Reset project generation strategies to defaults (owner/admin only).",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True),
    )
    async def delete_generation_strategies_tool(
        project_ref: str, idempotency_key: str | None = None
    ) -> ToolResult:
        return await _invoke(
            "delete_generation_strategies",
            lambda context: delete_generation_strategies(
                context, project_ref, idempotency_key=idempotency_key
            ),
        )

    @server.tool(
        structured_output=True,
        name="update_project_knowledge_config",
        description="Enable or disable project knowledge base use (owner/admin only).",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def update_project_knowledge_config_tool(
        project_ref: str,
        enabled: bool,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "update_project_knowledge_config",
            lambda context: update_project_knowledge_config(
                context,
                project_ref,
                enabled,
                idempotency_key=idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="batch_update_node_status",
        description="Batch update confirmation status for multiple nodes with the same status.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def batch_update_node_status_tool(
        project_ref: str,
        nodes: list[dict[str, Any]],
        confirmation_status: str,
        branch_ref: str | None = None,
        expected_model_revision: int | None = None,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "batch_update_node_status",
            lambda context: batch_update_node_status(
                context,
                project_ref,
                nodes,
                confirmation_status,
                branch_ref=branch_ref,
                expected_model_revision=expected_model_revision,
                idempotency_key=idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="create_confirmation_tasks_batch",
        description="Create one confirmation task covering multiple target nodes.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def create_confirmation_tasks_batch_tool(
        project_ref: str,
        targets: list[dict[str, Any]],
        assigned_to_user_id: int,
        branch_ref: str | None = None,
        title: str | None = None,
        description: str | None = None,
        priority: str = "normal",
        expected_model_revision: int | None = None,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "create_confirmation_tasks_batch",
            lambda context: create_confirmation_tasks_batch(
                context,
                project_ref,
                targets,
                assigned_to_user_id,
                branch_ref=branch_ref,
                title=title,
                description=description,
                priority=priority,
                expected_model_revision=expected_model_revision,
                idempotency_key=idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="manage_flow_steps",
        description="Create, update, delete or reorder flow steps through the shared apply engine.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True),
    )
    async def manage_flow_steps_tool(
        project_ref: str,
        branch_ref: str,
        flow_ref: str,
        operation: str,
        fields: dict[str, Any] | None = None,
        step_ref: str | None = None,
        ordered_step_refs: list[str] | None = None,
        expected_model_revision: int | None = None,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "manage_flow_steps",
            lambda context: manage_flow_steps(
                context,
                project_ref,
                branch_ref,
                flow_ref,
                operation,
                fields=fields,
                step_ref=step_ref,
                ordered_step_refs=ordered_step_refs,
                expected_model_revision=expected_model_revision,
                idempotency_key=idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="manage_flow_transitions",
        description="Create, update or delete flow transitions through the shared apply engine.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True),
    )
    async def manage_flow_transitions_tool(
        project_ref: str,
        branch_ref: str,
        flow_ref: str,
        operation: str,
        fields: dict[str, Any] | None = None,
        transition_ref: str | None = None,
        expected_model_revision: int | None = None,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "manage_flow_transitions",
            lambda context: manage_flow_transitions(
                context,
                project_ref,
                branch_ref,
                flow_ref,
                operation,
                fields=fields,
                transition_ref=transition_ref,
                expected_model_revision=expected_model_revision,
                idempotency_key=idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="manage_business_object_attributes",
        description="Create, update or delete business-object attributes through the shared apply engine.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True),
    )
    async def manage_business_object_attributes_tool(
        project_ref: str,
        branch_ref: str,
        business_object_ref: str,
        operation: str,
        fields: dict[str, Any] | None = None,
        attribute_ref: str | None = None,
        expected_model_revision: int | None = None,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "manage_business_object_attributes",
            lambda context: manage_business_object_attributes(
                context,
                project_ref,
                branch_ref,
                business_object_ref,
                operation,
                fields=fields,
                attribute_ref=attribute_ref,
                expected_model_revision=expected_model_revision,
                idempotency_key=idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="manage_rule_links",
        description="Create, update, delete or replace rule links through the shared apply engine.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True),
    )
    async def manage_rule_links_tool(
        project_ref: str,
        branch_ref: str,
        operation: str,
        rule_ref: str | None = None,
        fields: dict[str, Any] | None = None,
        link_ref: str | None = None,
        target_ref: str | None = None,
        target_rule_refs: list[str] | None = None,
        expected_model_revision: int | None = None,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "manage_rule_links",
            lambda context: manage_rule_links(
                context,
                project_ref,
                branch_ref,
                operation,
                rule_ref=rule_ref,
                fields=fields,
                link_ref=link_ref,
                target_ref=target_ref,
                target_rule_refs=target_rule_refs,
                expected_model_revision=expected_model_revision,
                idempotency_key=idempotency_key,
            ),
        )

    @server.tool(
        structured_output=True,
        name="update_feature_scope",
        description="Create or update a feature scope record through the shared apply engine.",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def update_feature_scope_tool(
        project_ref: str,
        branch_ref: str,
        feature_ref: str,
        fields: dict[str, Any],
        expected_model_revision: int | None = None,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        return await _invoke(
            "update_feature_scope",
            lambda context: update_feature_scope(
                context,
                project_ref,
                branch_ref,
                feature_ref,
                fields,
                expected_model_revision=expected_model_revision,
                idempotency_key=idempotency_key,
            ),
        )

    from backend.mcp.manifest import READ_TOOLS

    for name in READ_TOOLS:
        tool = server._tool_manager._tools.get(name)
        if tool is not None:
            tool.annotations = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True)
