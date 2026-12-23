"""B01 write commands over shared A08 application operations.

Every command below registers an A08 application operation before touching
business state.  Revision claims, scope/authorization, idempotency receipts,
activity events and commit boundaries are therefore the same as the Web entry.
"""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import asdict, dataclass
from typing import Any

from backend.api.modules.auth_account.public import UserPreferencesService
from backend.api.modules.collaboration.public import (
    NotificationService,
    TaskService,
    build_task_response,
    create_confirmation_task_command,
)
from backend.api.modules.decision_workflow.public import (
    AcceptChoiceCommand,
    ChoiceService,
    DiscardChoiceGroupCommand,
    RejectChoiceCommand,
)
from backend.api.modules.project_knowledge.public import KnowledgeApplicationService
from backend.api.modules.project_lifecycle.public import (
    AddProjectMemberCommand,
    ProjectCreationChoiceGroupService,
    ProjectCreationService,
    ProjectMemberCommands,
    ProjectProvisionService,
    ProjectProvisionResponse,
    ProjectRequirementsService,
    ProjectService,
    ProvisionProjectCommand,
    RemoveProjectMemberCommand,
    UpdateProjectMemberCommand,
    build_project_member_response,
    provision_result_payload,
)
from backend.api.modules.requirements_core.public import (
    AcceptanceCriteriaGenerationService,
    action_for_single_operation,
    ActorGenerationService,
    execute_typed_single_operation,
    FeatureGenerationService,
    FlowGenerationService,
    NodeStatusCommands,
    ScenarioGenerationService,
    ScopeGenerationService,
    ScopeService,
    UpdateNodeStatusCommand,
    confirm_scope_draft,
    discard_scope_draft,
)
from backend.api.modules.version_control import public as version_control
from backend.api.modules.version_control.public import (
    ApplyAndCommitRequest,
    BranchCreateRequest,
    BranchUpdateRequest,
    CommitCreateRequest,
    MergeRequestCreateRequest,
    MergeRequestPayload,
    MergeReviewRequest,
    revert_commit as version_revert_commit,
)
from backend.application.access import require_project_member
from backend.application.operations import (
    OperationReplay,
    OperationState,
    prepare_application_operation,
)
from backend.core.actor_context import ActorContext
from backend.database.database import AsyncSessionLocal
from backend.mcp.auth import MCPPrincipalContext, MCPToolError, require_scope


@dataclass(frozen=True)
class _ProjectRef:
    public_id: str
    internal_id: int
    member_role: str | None


class _Replay:
    def __init__(self, body: str, status: int, model_revision: int | None):
        self.body = body
        self.status = status
        self.model_revision = model_revision

    def payload(self) -> dict:
        try:
            value = json.loads(self.body)
        except (TypeError, ValueError):
            return {}
        return value if isinstance(value, dict) else {"result": value}


def _require_stable_task_ref(task_ref: str) -> str:
    value = str(task_ref).strip()
    if value.isdigit():
        raise MCPToolError(
            "invalid_task_reference",
            400,
            "task_ref must be a stable task reference",
        )
    return value


def _task_payload_from_http(payload: dict) -> dict:
    return {
        "task": {
            "id": payload.get("id"),
            "status": payload.get("status"),
            "task_type": payload.get("taskType") or payload.get("task_type"),
            "target_type": payload.get("targetType") or payload.get("target_type"),
            "target_id": payload.get("targetId") or payload.get("target_id"),
        },
        "task_ref": payload.get("publicRef") or payload.get("public_ref"),
    }


def _task_creation_summary(
    payload: dict, *, batch: bool = False, replayed: bool = False
) -> dict:
    result = {
        "task_ref": payload.get("publicRef") or payload.get("public_ref"),
        "task_id": payload.get("id"),
        "status": payload.get("status"),
    }
    if batch:
        result["target_count"] = len(payload.get("targets") or [])
    else:
        result["node_kind"] = payload.get("targetType") or payload.get("target_type")
    if replayed:
        result["replayed"] = True
    return result


def _branch_create_summary(payload: dict, *, replayed: bool = False) -> dict:
    branch_ref = payload.get("public_id") or payload.get("publicId")
    head_public_id = payload.get("head_commit_public_id") or payload.get(
        "headCommitPublicId"
    )
    result = {
        "branch_ref": branch_ref,
        "name": payload.get("name"),
        "read_ref": {
            "kind": "branch",
            "read_kind": "branch_head",
            "branch_ref": branch_ref,
            "branch_head_public_id": head_public_id,
        },
    }
    if replayed:
        result["replayed"] = True
    return result


def _merge_request_create_summary(
    payload: dict, *, replayed: bool = False
) -> dict:
    result = {
        "merge_request": payload,
        "mr_ref": payload.get("public_id") or payload.get("publicId"),
    }
    if replayed:
        result["replayed"] = True
    return result


def _merge_request_merge_summary(
    payload: dict, mr_ref: str, *, replayed: bool = False
) -> dict:
    result = {"merge": payload, "mr_ref": mr_ref}
    if replayed:
        result["replayed"] = True
    return result


def _apply_and_commit_summary(
    payload: dict, *, replayed: bool = False
) -> dict:
    commit = payload.get("commit") or {}
    result = {
        "commit": commit,
        "refs": payload.get("refs", {}),
        "affected": payload.get("affected", []),
        "link_effects": payload.get("links", []),
        "model_revision": payload.get("model_revision"),
        "read_ref": {
            "kind": "commit",
            "read_kind": "commit",
            "public_id": commit.get("public_id"),
        },
    }
    if replayed:
        result["replayed"] = True
    return result


def _stable(result, summary=None):
    """Adapt first and replay canonical payloads through the same tool summary."""
    def convert(value):
        if hasattr(value, "model_dump"):
            value = value.model_dump(mode="json", by_alias=True)
        return summary(value) if summary is not None else value

    if isinstance(result, _Replay):
        return {**convert(result.payload()), "replayed": True}
    return convert(result)


def _member_summary(payload: dict) -> dict:
    return {"member": payload}


def _commit_summary(payload: dict) -> dict:
    return {
        "commit": payload,
        "read_ref": {
            "kind": "commit",
            "read_kind": "commit",
            "public_id": payload.get("public_id"),
        },
    }


def _branch_detail_summary(payload: dict) -> dict:
    return {"branch": payload, "branch_ref": payload.get("public_id")}


async def _project(session, context: MCPPrincipalContext, project_ref: str):
    access = await require_project_member(
        session,
        project_ref,
        context.principal.user_id,
        delegation=context.principal.delegation,
    )
    return _ProjectRef(
        public_id=access.project.public_id,
        internal_id=access.project.id,
        member_role=access.member_role,
    )


async def _action(
    context: MCPPrincipalContext,
    *,
    action: str,
    project_ref: str | None,
    branch_ref: str | None,
    payload: dict[str, Any],
    resources: dict[str, Any] | None = None,
    expected_model_revision: int | None,
    idempotency_key: str | None,
    callback,
):
    async with AsyncSessionLocal() as session:
        project = None
        if project_ref is not None:
            project = await _project(session, context, project_ref)
        try:
            operation: OperationState = await prepare_application_operation(
                session,
                action=action,
                actor_user_id=context.principal.user_id,
                project_public_id=project.public_id if project else None,
                branch_ref=branch_ref,
                payload=payload,
                resources=resources,
                expected_model_revision=expected_model_revision,
                idempotency_key=idempotency_key,
                delegation=context.principal.delegation,
            )
        except OperationReplay as replay:
            return _Replay(replay.body, replay.status_code, replay.model_revision)
        try:
            # A few existing domain commands retain an internal commit. Defer
            # keyed receipts so the shared commit boundary still records the
            # final result and activity in one transaction.
            operation.defer_commit = idempotency_key is not None
            result = await callback(session, operation, project)
            operation.defer_commit = False
            from backend.application.actions import ACTIONS

            spec = ACTIONS.get(action)
            operation.record_result(
                result,
                status_code=spec.success_status if spec is not None else 200,
            )
            await session.commit()
            return result
        except Exception:
            await session.rollback()
            raise


async def apply_changes(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str,
    operations: list[dict[str, Any]],
    expected_model_revision: int | None = None,
    idempotency_key: str | None = None,
    confirmation_status: str | None = None,
) -> dict:
    require_scope(context, "requirements:write")
    if isinstance(operations, list) and len(operations) == 1 and confirmation_status is None:
        single = operations[0]
        action = action_for_single_operation(single)
        if action is not None:
            return await _apply_typed_single(
                context,
                action=action,
                project_ref=project_ref,
                branch_ref=branch_ref,
                operation=single,
                expected_model_revision=expected_model_revision,
                idempotency_key=idempotency_key,
                result_client_ref=single.get("client_ref") or "input",
            )
    from backend.api.modules.requirements_core.public import (
        apply_requirement_operations,
    )

    async def mutate(session, operation, project):
        outcome = await apply_requirement_operations(
            session,
            project_id=project.internal_id,
            workspace_id=operation.target_workspace_id,
            operations=operations,
            confirmation_status=confirmation_status,
            actor=ActorContext(
                actor_type="user",
                user_id=context.principal.user_id,
                source="mcp",
            ),
        )
        payload = outcome.payload()
        payload.pop("links", None)
        _state, read_ref = await session.run_sync(
            lambda db: version_control.resolve_state(
                db, project.internal_id, f"workspace:{operation.branch_ref}"
            )
        )
        return {
            **payload,
            "read_ref": read_ref.model_dump(mode="json"),
            "refs": payload.get("refs", {}),
            "affected": payload.get("affected", []),
            "link_effects": payload.get("links", []),
        }

    result = await _action(
        context,
        action="requirement.operations.apply",
        project_ref=project_ref,
        branch_ref=branch_ref,
        payload={"operations": operations, "confirmation_status": confirmation_status},
        expected_model_revision=expected_model_revision,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result)


async def _apply_typed_single(
    context: MCPPrincipalContext,
    *,
    action: str,
    project_ref: str,
    branch_ref: str,
    operation: dict[str, Any],
    expected_model_revision: int | None,
    idempotency_key: str | None,
    result_client_ref: str | None = None,
) -> dict:
    async def mutate(session, operation_state, project):
        return await execute_typed_single_operation(
            session,
            action=action,
            project_id=project.internal_id,
            workspace_id=operation_state.target_workspace_id,
            body=operation,
            path={"project_id": project.public_id},
            actor_user_id=context.principal.user_id,
            project_public_id=project.public_id,
            branch_ref=operation_state.branch_ref,
            idempotency_key=operation_state.idempotency_key,
            result_client_ref=result_client_ref,
        )

    result = await _action(
        context,
        action=action,
        project_ref=project_ref,
        branch_ref=branch_ref,
        payload=operation,
        expected_model_revision=expected_model_revision,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    def summary(payload):
        data = dict(payload)
        if (
            action in {"requirement.rule.create", "requirement.rule.update"}
            and isinstance(data.get("links"), list)
        ):
            data["rule_links"] = data.pop("links")
        return data

    return _stable(result, summary=summary)


async def apply_and_commit(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str,
    operations: list[dict[str, Any]],
    message: str,
    expected_model_revision: int | None = None,
    expected_head_commit_public_id: str | None = None,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "requirements:write", "versions:write")
    from backend.api.modules.version_control.public import (
        apply_and_commit_command,
    )
    payload = {
        "operations": operations,
        "message": message,
        "expected_head_commit_public_id": expected_head_commit_public_id,
        "expected_model_revision": expected_model_revision,
    }

    async def mutate(session, operation, project):
        head_public_id = expected_head_commit_public_id
        if head_public_id is None:
            head_public_id = await version_control.resolve_branch_head_public_id(
                session,
                project_id=project.internal_id,
                branch_ref=operation.branch_ref,
                user_id=context.principal.user_id,
                required=False,
            )
        request = ApplyAndCommitRequest.model_validate(
            {
                **payload,
                "expected_head_commit_public_id": head_public_id,
            }
        )
        try:
            result = await apply_and_commit_command(
                session,
                project_id=project.internal_id,
                branch_ref=operation.branch_ref,
                request=request,
                user_id=context.principal.user_id,
            )
        except version_control.HeadChangedError as error:
            raise MCPToolError(
                "head_changed", 409, str(error) or "head_changed"
            ) from error
        except version_control.WorkspaceRevisionChangedError as error:
            raise MCPToolError(
                "workspace_revision_changed",
                409,
                str(error) or "workspace_revision_changed",
            ) from error
        except version_control.ProtectedBranchError as error:
            raise MCPToolError("branch_protected", 403, str(error)) from error
        except version_control.BranchNotFoundError as error:
            raise MCPToolError("branch_not_found", 404, str(error)) from error
        return result.model_dump(mode="json")

    result = await _action(
        context,
        action="version_control.apply_and_commit",
        project_ref=project_ref,
        branch_ref=branch_ref,
        payload=payload,
        expected_model_revision=expected_model_revision,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    if isinstance(result, _Replay):
        return _apply_and_commit_summary(result.payload(), replayed=True)
    return _apply_and_commit_summary(result)


async def create_project(
    context: MCPPrincipalContext,
    name: str,
    initial_intent: str,
    description: str = "",
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "project.create")

    async def mutate(session, operation, project):
        provisioned = await ProjectProvisionService().provision(
            ProvisionProjectCommand(
                name=name,
                initial_intent=initial_intent,
                description=description,
            ),
            session,
        )
        return provision_result_payload(provisioned, operation.activity_cursor)

    result = await _action(
        context,
        action="project.blank.create",
        project_ref=None,
        branch_ref=None,
        payload={
            "name": name,
            "initial_intent": initial_intent,
            "description": description,
        },
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    if isinstance(result, _Replay):
        return {**_project_payload(result.payload()), "replayed": True}
    return _project_payload(result)


def _project_payload(raw) -> dict:
    if hasattr(raw, "model_dump"):
        source = raw.model_dump(mode="json", by_alias=True)
    else:
        source = ProjectProvisionResponse.model_validate(raw).model_dump(
            mode="json", by_alias=True
        )
    project_id = source.get("projectId") or source.get("project_id")
    branch_id = source.get("editableBranchId") or source.get("editable_branch_id")
    revision = source.get("modelRevision") or source.get("model_revision")
    return {
        **source,
        "project_ref": project_id,
        "branch_ref": branch_id,
        "model_revision": revision,
        "read_ref": {
            "kind": "workspace",
            "read_kind": "workspace",
            "branch_ref": branch_id,
            "model_revision": revision,
        },
    }


async def create_branch(
    context: MCPPrincipalContext,
    project_ref: str,
    name: str,
    source_branch_public_id: str | None = None,
    source_commit_public_id: str | None = None,
    description: str | None = None,
    source_mode: str | None = None,
    source_workspace_revision: int | None = None,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "versions:write")
    from backend.api.modules.version_control.public import create_branch_command

    request = BranchCreateRequest(
        name=name,
        description=description,
        source_branch_public_id=source_branch_public_id,
        source_commit_public_id=source_commit_public_id,
        source_mode=source_mode,
        source_workspace_revision=source_workspace_revision,
    )

    async def mutate(session, operation, project):
        result = await create_branch_command(
            session=session,
            project_id=project.internal_id,
            req=request,
            user_id=context.principal.user_id,
        )
        return result.model_dump(mode="json")

    result = await _action(
        context,
        action="branch.create",
        project_ref=project_ref,
        branch_ref=None,
        payload=request.model_dump(mode="json"),
        resources={"branch_name": name},
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    if isinstance(result, _Replay):
        return _branch_create_summary(result.payload(), replayed=True)
    return _branch_create_summary(result)


async def create_commit(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str,
    message: str,
    expected_model_revision: int | None = None,
    expected_head_commit_public_id: str | None = None,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "versions:write")
    from backend.api.modules.version_control.public import create_commit_command

    async def mutate(session, operation, project):
        head_public_id = expected_head_commit_public_id
        if head_public_id is None:
            head_public_id = await version_control.resolve_branch_head_public_id(
                session,
                project_id=project.internal_id,
                branch_ref=branch_ref,
                user_id=context.principal.user_id,
                required=False,
            )
        request = CommitCreateRequest(
            message=message,
            expected_head_commit_public_id=head_public_id,
            expected_model_revision=expected_model_revision,
        )
        try:
            commit = await create_commit_command(
                session=session,
                project_id=project.internal_id,
                branch_ref=branch_ref,
                req=request,
                user_id=context.principal.user_id,
            )
        except version_control.HeadChangedError as error:
            raise MCPToolError(
                "head_changed", 409, str(error) or "head_changed"
            ) from error
        except version_control.WorkspaceRevisionChangedError as error:
            raise MCPToolError(
                "workspace_revision_changed",
                409,
                str(error) or "workspace_revision_changed",
            ) from error
        except version_control.ProtectedBranchError as error:
            raise MCPToolError("branch_protected", 403, str(error)) from error
        except (
            version_control.BranchNotFoundError,
            version_control.CommitNotFoundError,
        ) as error:
            raise MCPToolError("not_found", 404, str(error)) from error
        return commit.model_dump(mode="json")

    result = await _action(
        context,
        action="version.commit.create",
        project_ref=project_ref,
        branch_ref=branch_ref,
        payload={
            "message": message,
            "expected_head_commit_public_id": expected_head_commit_public_id,
        },
        expected_model_revision=expected_model_revision,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result, _commit_summary)


async def create_merge_request(
    context: MCPPrincipalContext,
    project_ref: str,
    title: str,
    source_branch_public_id: str,
    target_branch_public_id: str,
    description: str | None = None,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "versions:write")
    from backend.api.modules.version_control.public import (
        create_merge_request_command,
    )
    request = MergeRequestCreateRequest(
        title=title,
        description=description,
        source_branch_public_id=source_branch_public_id,
        target_branch_public_id=target_branch_public_id,
    )

    async def mutate(session, operation, project):
        result = await create_merge_request_command(
            session=session,
            project_id=project.internal_id,
            req=request,
            user_id=context.principal.user_id,
        )
        return result.model_dump(mode="json")

    result = await _action(
        context,
        action="version.merge_request.create",
        project_ref=project_ref,
        branch_ref=None,
        payload=request.model_dump(mode="json"),
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    if isinstance(result, _Replay):
        return _merge_request_create_summary(result.payload(), replayed=True)
    return _merge_request_create_summary(result)


async def review_merge_request(
    context: MCPPrincipalContext,
    project_ref: str,
    mr_ref: str,
    decision: str = "approved",
    comment: str | None = None,
) -> dict:
    require_scope(context, "versions:write")
    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        try:
            result = await session.run_sync(
                lambda db: version_control.review_mr(
                    db,
                    project.internal_id,
                    mr_ref,
                    MergeReviewRequest(decision=decision, comment=comment),
                    context.principal.user_id,
                )
            )
        except ValueError as error:
            code = str(error)
            status = {
                "merge_request_not_found": 404,
                "mr_not_found": 404,
                "only_admin_or_owner_can_review": 403,
                "author_cannot_review_own_mr": 403,
                "reviewer_must_be_independent": 403,
                "duplicate_review_not_allowed": 409,
                "invalid_review_decision": 400,
                "mr_already_closed": 400,
            }.get(code, 400)
            raise MCPToolError(code, status, code) from error
        await session.commit()
        return {"merge_request": result.model_dump(mode="json"), "mr_ref": mr_ref}


async def close_merge_request(
    context: MCPPrincipalContext,
    project_ref: str,
    mr_ref: str,
) -> dict:
    require_scope(context, "versions:write")
    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        result = await session.run_sync(
            lambda db: version_control.close_mr(
                db, project.internal_id, mr_ref, context.principal.user_id
            )
        )
        await session.commit()
        return {"result": result, "mr_ref": mr_ref}


async def merge_merge_request(
    context: MCPPrincipalContext,
    project_ref: str,
    mr_ref: str,
    payload: dict[str, Any],
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "versions:write")
    from backend.api.modules.version_control.public import (
        merge_merge_request_command,
    )
    request = MergeRequestPayload.model_validate(payload)

    async def mutate(session, operation, project):
        try:
            result = await merge_merge_request_command(
                session=session,
                project_id=project.internal_id,
                mr_ref=mr_ref,
                req=request,
                user_id=context.principal.user_id,
            )
        except version_control.MergeConflictError as error:
            raise MCPToolError("merge_conflict", 409, str(error) or "merge_conflict") from error
        except version_control.HeadChangedError as error:
            raise MCPToolError("head_changed", 409, str(error) or "head_changed") from error
        except version_control.MergeBlockedError as error:
            reasons = ", ".join(error.reasons or [])
            message = f"{error.code}: {reasons}" if reasons else (str(error) or "merge_blocked")
            raise MCPToolError("merge_blocked", 400, message) from error
        return result.model_dump(mode="json")

    result = await _action(
        context,
        action="version.merge_request.merge",
        project_ref=project_ref,
        branch_ref=None,
        payload=request.model_dump(mode="json"),
        resources={"mr_ref": mr_ref},
        expected_model_revision=request.target_model_revision,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    if isinstance(result, _Replay):
        return _merge_request_merge_summary(result.payload(), mr_ref, replayed=True)
    return _merge_request_merge_summary(result, mr_ref)


async def accept_choice(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str,
    choice_id: int,
    expected_model_revision: int | None = None,
    force: bool = False,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "requirements:write")

    async def mutate(session, operation, project):
        result = await ChoiceService().accept_choice(
            AcceptChoiceCommand(
                project_id=project.internal_id,
                choice_id=choice_id,
                workspace_id=operation.target_workspace_id,
                force=force,
                expected_workspace_version=expected_model_revision,
                accepted_by_user_id=context.principal.user_id,
            ),
            session,
        )
        return result.model_dump(mode="json")

    result = await _action(
        context,
        action="choice.accept",
        project_ref=project_ref,
        branch_ref=branch_ref,
        payload={"force": force},
        resources={"choice_id": str(choice_id)},
        expected_model_revision=expected_model_revision,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result)


async def decide_task(
    context: MCPPrincipalContext,
    project_ref: str,
    task_ref: str,
    decision: str,
    note: str | None = None,
    expected_model_revision: int | None = None,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "collaboration:write")
    task_ref_value = _require_stable_task_ref(task_ref)

    async def mutate(session, operation, project):
        task = await TaskService().resolve_task_reference(
            session,
            project.internal_id,
            task_ref_value,
        )
        result = await TaskService().decide_task(
            session=session,
            project_id=project.internal_id,
            task_id=task.id,
            user_id=context.principal.user_id,
            is_admin_or_owner=project.member_role in {"owner", "admin"},
            decision=decision,
            note=note,
            current_role=project.member_role,
        )
        await session.flush()
        response = await build_task_response(session, result)
        return response.model_dump(mode="json", by_alias=True)

    result = await _action(
        context,
        action="collaboration.task.decide",
        project_ref=project_ref,
        branch_ref=None,
        payload={"decision": decision, "decision_note": note},
        resources={"task_id": task_ref_value},
        expected_model_revision=expected_model_revision,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    if isinstance(result, _Replay):
        return {
            "replayed": True,
            **_task_payload_from_http(result.payload()),
        }
    return _task_payload_from_http(result)


async def export_project(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str | None = None,
    format: str = "markdown",
    read_ref: str | None = None,
) -> dict:
    require_scope(context, "exports:read")
    if read_ref is not None and format != "json":
        raise MCPToolError(
            "unsupported_read_ref",
            400,
            "read_ref is supported only for JSON export",
        )
    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        if format == "markdown":
            content = await ProjectService().export_project_markdown(
                project.internal_id,
                session,
                branch_ref=branch_ref,
                user_id=context.principal.user_id,
            )
            media_type = "text/markdown"
        elif format == "spl_syntax":
            branch, _workspace, _permissions = await session.run_sync(
                lambda db: version_control.resolve_branch_context(
                    db,
                    project.internal_id,
                    branch_ref,
                    context.principal.user_id,
                )
            )
            content = await ProjectService().export_project_spl_syntax_for_user(
                project_id=project.internal_id,
                session=session,
                user_id=context.principal.user_id,
                branch_ref=branch.name,
            )
            media_type = "text/plain"
        elif format == "json":
            from backend.api.modules.project_lifecycle.public import (
                build_project_json_export_for_member,
            )
            from backend.mcp.read_adapter import _normalize_read_ref

            parsed_ref = _normalize_read_ref(read_ref)
            payload, _filename = await build_project_json_export_for_member(
                session=session,
                project_public_id=project.public_id,
                parsed_ref=parsed_ref,
                branch_ref=branch_ref,
                user_id=context.principal.user_id,
                delegation=context.principal.delegation,
                project_service=ProjectService(),
            )
            await session.commit()
            return {
                "format": "json",
                "media_type": "application/json",
                "result": payload,
                "project_ref": project.public_id,
                "branch_ref": branch_ref,
            }
        else:
            raise MCPToolError("unsupported_export_format", 400, format)
        return {
            "format": format,
            "content": content,
            "media_type": media_type,
            "project_ref": project.public_id,
            "branch_ref": branch_ref,
        }


async def get_job(
    context: MCPPrincipalContext,
    project_ref: str,
    job_ref: str,
) -> dict:
    require_scope(context, "projects:read")
    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        job = await ProjectService().get_job_projection(
            project.internal_id,
            project.public_id,
            context.principal.user_id,
            job_ref,
            session,
        )
        return {
            "job": job.model_dump(mode="json") if hasattr(job, "model_dump") else job,
            "job_ref": job_ref,
            "project_ref": project.public_id,
        }

async def update_requirements_text(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str,
    user_requirements: str,
    expected_model_revision: int,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "requirements:write")

    async def mutate(session, operation, project):
        response = await ProjectRequirementsService().update_user_requirements(
            project.internal_id,
            user_requirements,
            ActorContext(
                actor_type="user",
                user_id=context.principal.user_id,
                source="mcp",
            ),
            session,
            operation.target_workspace_id,
        )
        return response.model_dump(mode="json")

    result = await _action(
        context,
        action="requirement.document.update",
        project_ref=project_ref,
        branch_ref=branch_ref,
        payload={"user_requirements": user_requirements},
        expected_model_revision=expected_model_revision,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result)


async def create_candidate_group(
    context: MCPPrincipalContext,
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
) -> dict:
    require_scope(context, "generation:invoke")
    from backend.core.issue_resolution.ai.base_ai_solver import RepairProposal

    async def mutate(session, operation, project):
        group = await ChoiceService().create_choice_group(
            project_id=project.internal_id,
            source_type=source_type,
            source_id=source_id,
            issue_code=issue_code,
            issue_id=issue_id,
            stage=stage,
            target=target,
            context_hash=context_hash,
            candidates=[
                RepairProposal(
                    repair_type=str(item["repair_type"]),
                    title=str(item["title"]),
                    rationale=str(item.get("rationale", "")),
                    confidence=float(item.get("confidence", 0.0)),
                    patch=item.get("patch"),
                    risks=list(item.get("risks") or []),
                    requires_user_decision=bool(
                        item.get("requires_user_decision", False)
                    ),
                )
                for item in candidates
            ],
            session=session,
            workspace_id=operation.target_workspace_id,
        )
        group_id = group.get("id") if isinstance(group, dict) else group.id
        result = await ChoiceService().get_choice_group(
            project.internal_id,
            int(group_id),
            session,
            operation.target_workspace_id,
        )
        return result.model_dump(mode="json", by_alias=True)

    result = await _action(
        context,
        action="choice_group.generate",
        project_ref=project_ref,
        branch_ref=branch_ref,
        payload={
            "source_type": source_type,
            "source_id": source_id,
            "issue_code": issue_code,
            "issue_id": issue_id,
            "stage": stage,
            "target": target,
            "context_hash": context_hash,
        },
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result)


async def reject_choice(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str,
    choice_id: int,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "requirements:write")

    async def mutate(session, operation, project):
        response = await ChoiceService().reject_choice(
            RejectChoiceCommand(
                project_id=project.internal_id,
                choice_id=choice_id,
                workspace_id=operation.target_workspace_id,
            ),
            session,
        )
        return response.model_dump(mode="json")

    result = await _action(
        context,
        action="choice.reject",
        project_ref=project_ref,
        branch_ref=branch_ref,
        payload={},
        resources={"choice_id": str(choice_id)},
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result)


async def discard_choice_group(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str,
    group_id: int,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "requirements:write")

    async def mutate(session, operation, project):
        response = await ChoiceService().discard_choice_group(
            DiscardChoiceGroupCommand(
                project_id=project.internal_id,
                group_id=group_id,
                workspace_id=operation.target_workspace_id,
            ),
            session,
        )
        return response.model_dump(mode="json")

    result = await _action(
        context,
        action="choice.discard",
        project_ref=project_ref,
        branch_ref=branch_ref,
        payload={},
        resources={"group_id": str(group_id)},
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result)


async def create_confirmation_task(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str,
    node_kind: str,
    node_id: int,
    assigned_to_user_id: int,
    title: str | None = None,
    description: str | None = None,
    expected_model_revision: int | None = None,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "collaboration:write")

    async def mutate(session, operation, project):
        response = await create_confirmation_task_command(
            session=session,
            project_id=project.internal_id,
            creator_id=context.principal.user_id,
            node_kind=node_kind,
            node_id=node_id,
            assigned_to_user_id=assigned_to_user_id,
            title=title,
            description=description,
        )
        return response.model_dump(mode="json", by_alias=True)

    result = await _action(
        context,
        action="collaboration.task.confirm_node",
        project_ref=project_ref,
        branch_ref=branch_ref,
        payload={
            "node_kind": node_kind,
            "node_id": node_id,
            "assigned_to_user_id": assigned_to_user_id,
            "title": title,
            "description": description,
        },
        expected_model_revision=expected_model_revision,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    if isinstance(result, _Replay):
        return _task_creation_summary(result.payload(), replayed=True)
    return _task_creation_summary(result)


async def cancel_task(
    context: MCPPrincipalContext,
    project_ref: str,
    task_ref: str,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "collaboration:write")
    task_ref_value = _require_stable_task_ref(task_ref)

    async def mutate(session, operation, project):
        task = await TaskService().resolve_task_reference(
            session,
            project.internal_id,
            task_ref_value,
        )
        result = await TaskService().cancel_task(
            session=session,
            project_id=project.internal_id,
            task_id=task.id,
            user_id=context.principal.user_id,
            is_admin_or_owner=project.member_role in {"owner", "admin"},
        )
        await session.flush()
        response = await build_task_response(session, result)
        return response.model_dump(mode="json", by_alias=True)

    result = await _action(
        context,
        action="collaboration.task.cancel",
        project_ref=project_ref,
        branch_ref=None,
        payload={},
        resources={"task_id": task_ref_value},
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    if isinstance(result, _Replay):
        return {
            "replayed": True,
            **_task_payload_from_http(result.payload()),
        }
    return _task_payload_from_http(result)

async def update_project(
    context: MCPPrincipalContext,
    project_ref: str,
    name: str,
    description: str,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "projects:manage")

    async def mutate(session, operation, project):
        result = await ProjectService().update_project(
            project.internal_id, name, description, session
        )
        return result

    result = await _action(
        context,
        action="project.update",
        project_ref=project_ref,
        branch_ref=None,
        payload={"name": name, "description": description},
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result)


async def delete_project(
    context: MCPPrincipalContext,
    project_ref: str,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "projects:manage")

    async def mutate(session, operation, project):
        return await ProjectService().delete_project(project.internal_id, session)

    result = await _action(
        context,
        action="project.delete",
        project_ref=project_ref,
        branch_ref=None,
        payload={},
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result)


def _member_payload(value) -> dict:
    data = asdict(value)
    for key in ("joined_at", "created_at", "updated_at"):
        if data.get(key) is not None:
            data[key] = data[key].isoformat()
    return data


async def add_project_member(
    context: MCPPrincipalContext,
    project_ref: str,
    email: str,
    role: str,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "projects:manage")

    async def mutate(session, operation, project):
        result = await ProjectMemberCommands().add_member(
            session,
            context.principal,
            AddProjectMemberCommand(
                project_public_id=project.public_id, email=email, role=role
            ),
        )
        return build_project_member_response(result).model_dump(
            mode="json", by_alias=True
        )

    result = await _action(
        context,
        action="member.add",
        project_ref=project_ref,
        branch_ref=None,
        payload={"email": email, "role": role},
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result, _member_summary)


async def update_project_member(
    context: MCPPrincipalContext,
    project_ref: str,
    member_id: int,
    role: str,
    status: str,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "projects:manage")

    async def mutate(session, operation, project):
        result = await ProjectMemberCommands().update_member(
            session,
            context.principal,
            UpdateProjectMemberCommand(
                project_public_id=project.public_id,
                member_id=member_id,
                role=role,
                status=status,
            ),
        )
        return build_project_member_response(result).model_dump(
            mode="json", by_alias=True
        )

    result = await _action(
        context,
        action="member.update",
        project_ref=project_ref,
        branch_ref=None,
        payload={"role": role, "status": status},
        resources={"member_id": str(member_id)},
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result, _member_summary)


async def remove_project_member(
    context: MCPPrincipalContext,
    project_ref: str,
    member_id: int,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "projects:manage")

    async def mutate(session, operation, project):
        result = await ProjectMemberCommands().remove_member(
            session,
            context.principal,
            RemoveProjectMemberCommand(
                project_public_id=project.public_id, member_id=member_id
            ),
        )
        return asdict(result)

    result = await _action(
        context,
        action="member.remove",
        project_ref=project_ref,
        branch_ref=None,
        payload={},
        resources={"member_id": str(member_id)},
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result)

async def rename_branch(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str,
    name: str,
    description: str | None = None,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "versions:write")
    from backend.api.modules.version_control.public import rename_branch_command

    async def mutate(session, operation, project):
        branch = await rename_branch_command(
            session=session,
            project_id=project.internal_id,
            branch_ref=branch_ref,
            req=BranchUpdateRequest(name=name, description=description),
            user_id=context.principal.user_id,
        )
        return branch.model_dump(mode="json")

    result = await _action(
        context,
        action="branch.rename",
        project_ref=project_ref,
        branch_ref=branch_ref,
        payload={"name": name, "description": description},
        resources={"branch_ref": branch_ref},
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result, _branch_detail_summary)


async def delete_branch(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "versions:write")
    from backend.api.modules.version_control.public import delete_branch_command

    async def mutate(session, operation, project):
        return await delete_branch_command(
            session=session,
            project_id=project.internal_id,
            branch_ref=branch_ref,
            user_id=context.principal.user_id,
        )

    result = await _action(
        context,
        action="branch.delete",
        project_ref=project_ref,
        branch_ref=branch_ref,
        payload={},
        resources={"branch_ref": branch_ref},
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result)


async def transfer_branch_responsibility(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str,
    responsible_user_id: int,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "versions:write")
    from backend.api.modules.version_control.public import (
        transfer_branch_responsibility_command,
    )

    async def mutate(session, operation, project):
        branch = await transfer_branch_responsibility_command(
            session=session,
            project_id=project.internal_id,
            branch_ref=branch_ref,
            responsible_user_id=responsible_user_id,
            user_id=context.principal.user_id,
        )
        return branch.model_dump(mode="json")

    result = await _action(
        context,
        action="branch.responsible.transfer",
        project_ref=project_ref,
        branch_ref=branch_ref,
        payload={"responsible_user_id": responsible_user_id},
        resources={"branch_ref": branch_ref},
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result, _branch_detail_summary)


async def revert_commit(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str,
    commit_ref: str,
    message: str | None = None,
    expected_model_revision: int | None = None,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "versions:write")
    from backend.api.modules.version_control.public import revert_commit_command

    async def mutate(session, operation, project):
        commit = await revert_commit_command(
            session=session,
            project_id=project.internal_id,
            branch_ref=branch_ref,
            commit_ref=commit_ref,
            message=message,
            user_id=context.principal.user_id,
        )
        return commit.model_dump(mode="json")

    result = await _action(
        context,
        action="version.commit.revert",
        project_ref=project_ref,
        branch_ref=branch_ref,
        payload={"branch_ref": branch_ref, "message": message},
        resources={"commit_ref": commit_ref},
        expected_model_revision=expected_model_revision,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result, _commit_summary)

_GENERATION_SERVICES = {
    "actor": ActorGenerationService,
    "feature": FeatureGenerationService,
    "flow": FlowGenerationService,
    "scenario": ScenarioGenerationService,
    "acceptance_criteria": AcceptanceCriteriaGenerationService,
    "scope": ScopeGenerationService,
}

_GENERATION_CONFIRM_ACTIONS = {
    "actor": "requirement.actor_generation.confirm",
    "feature": "requirement.feature_generation.confirm",
    "flow": "requirement.flow_generation.confirm",
    "scenario": "requirement.scenario_generation.confirm",
    "acceptance_criteria": "requirement.acceptance_criteria_generation.confirm",
    "scope": "requirement.scope_generation.confirm",
}


def _scope_confirm_result(result) -> dict:
    replayed = isinstance(result, _Replay)
    payload = result.payload() if replayed else result
    if hasattr(payload, "model_dump"):
        payload = payload.model_dump(mode="json")
    if not isinstance(payload, dict):
        payload = {}
    return {
        "project_id": payload.get("project_id", payload.get("projectId")),
        "scope_count": payload.get("scope_count", payload.get("scopeCount")),
        "message": payload.get("message", "scopes_created"),
        "replayed": replayed,
    }


async def confirm_generation_draft(
    context: MCPPrincipalContext,
    kind: str,
    project_ref: str,
    branch_ref: str,
    draft_id: str,
    expected_model_revision: int,
    generate_acceptance_criteria: bool = False,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "requirements:write")
    service_cls = _GENERATION_SERVICES.get(kind)
    action = _GENERATION_CONFIRM_ACTIONS.get(kind)
    if service_cls is None or action is None:
        raise MCPToolError("unsupported_generation_kind", 400, kind)

    async def mutate(session, operation, project):
        if kind == "scope":
            return await confirm_scope_draft(
                session,
                actor_user_id=context.principal.user_id,
                draft_id=draft_id,
                requested_branch_ref=branch_ref,
                project_internal_id=project.internal_id,
                delegation=context.principal.delegation,
            )
        service = service_cls()
        common = {
            "draft_id": draft_id,
            "owner_user_id": context.principal.user_id,
            "session": session,
            "workspace_id": operation.target_workspace_id,
        }
        if kind == "acceptance_criteria":
            return await service.confirm_draft(**common)
        if kind == "scenario":
            return await service.confirm_draft(
                **common,
                generate_acceptance_criteria=generate_acceptance_criteria,
            )
        return await service.confirm_draft(**common)

    result = await _action(
        context,
        action=action,
        project_ref=project_ref,
        branch_ref=branch_ref,
        payload={
            "generate_acceptance_criteria": generate_acceptance_criteria
            if kind == "scenario"
            else None
        },
        resources={"draft_id": draft_id},
        expected_model_revision=expected_model_revision,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    if kind == "scope":
        return _scope_confirm_result(result)
    return _stable(result)


async def discard_generation_draft(
    context: MCPPrincipalContext,
    kind: str,
    draft_id: str,
) -> dict:
    require_scope(context, "requirements:write")
    if kind == "scope":
        async with AsyncSessionLocal() as session:
            try:
                result = await discard_scope_draft(
                    session,
                    actor_user_id=context.principal.user_id,
                    draft_id=draft_id,
                    delegation=context.principal.delegation,
                )
                await session.commit()
                return result
            except Exception:
                await session.rollback()
                raise
    service_cls = _GENERATION_SERVICES.get(kind)
    if service_cls is None:
        raise MCPToolError("unsupported_generation_kind", 400, kind)
    return await service_cls().discard_draft(draft_id, context.principal.user_id)


async def confirm_project_creation_draft(
    context: MCPPrincipalContext,
    draft_id: str,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "project.create")

    async def mutate(session, operation, project):
        return await ProjectCreationService().confirm_draft(draft_id, session)

    result = await _action(
        context,
        action="project.creation.confirm",
        project_ref=None,
        branch_ref=None,
        payload={},
        resources={"draft_id": draft_id},
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result)


async def discard_project_creation_draft(
    context: MCPPrincipalContext,
    draft_id: str,
) -> dict:
    require_scope(context, "project.create")
    return await ProjectCreationService().discard_draft(
        draft_id, context.principal.user_id
    )

async def accept_project_creation_choice(
    context: MCPPrincipalContext,
    group_id: str,
    choice_id: str,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "project.create")

    async def mutate(session, operation, project):
        return await ProjectCreationChoiceGroupService().accept_choice(
            group_id, choice_id, session=session
        )

    result = await _action(
        context,
        action="project.creation.choice.accept",
        project_ref=None,
        branch_ref=None,
        payload={},
        resources={"group_id": group_id, "choice_id": choice_id},
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result)


async def defer_project_creation_choice(
    context: MCPPrincipalContext,
    group_id: str,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "project.create")

    async def mutate(session, operation, project):
        return await ProjectCreationChoiceGroupService().defer_choice_group(
            group_id, session=session
        )

    result = await _action(
        context,
        action="project.creation.choice.defer",
        project_ref=None,
        branch_ref=None,
        payload={},
        resources={"group_id": group_id},
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result)


async def discard_project_creation_choice(
    context: MCPPrincipalContext,
    group_id: str,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "project.create")
    return await ProjectCreationChoiceGroupService().discard_choice_group(
        group_id, context.principal.user_id
    )

async def inline_export_json(
    context: MCPPrincipalContext,
    payload: dict[str, Any],
) -> dict:
    require_scope(context, "exports:read")
    if not payload:
        raise MCPToolError("inline_input_required", 422, "Inline input is required")
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return {
        "capability_id": "export_json",
        "input_hash": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "result": {"mediaType": "application/json", "data": payload},
    }


async def inline_semantic_compare(
    context: MCPPrincipalContext,
    left: dict[str, Any],
    right: dict[str, Any],
) -> dict:
    require_scope(context, "capabilities:invoke")
    canonical = json.dumps(
        {"left": left, "right": right},
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    diff = version_control.compute_semantic_diff(left, right)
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
    return {
        "capability_id": "semantic_compare",
        "input_hash": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "result": {
            "changed": changed,
            "summary": diff["summary"],
            "entries": diff["entries"],
            "equal": not diff["entries"],
        },
    }


async def generate_acceptance_criteria_inline(
    context: MCPPrincipalContext,
    *,
    scenario_name: str,
    scenario_content: str,
    actor_name: str = "",
    actor_description: str = "",
    feature_name: str = "",
    feature_description: str = "",
    user_requirements: str = "",
    user_feedback: str | None = None,
) -> dict:
    require_scope(context, "generation:invoke")
    from pydantic import ValidationError

    from backend.api.modules.project_lifecycle.public import (
        InlineAcceptanceCriteriaRequest,
    )

    try:
        request = InlineAcceptanceCriteriaRequest(
            scenario={"name": scenario_name, "content": scenario_content},
            actor=(
                {"name": actor_name, "description": actor_description}
                if actor_name
                else None
            ),
            feature=(
                {"name": feature_name, "description": feature_description}
                if feature_name
                else None
            ),
            user_requirements=user_requirements,
            user_feedback=user_feedback,
        )
    except ValidationError as error:
        raise MCPToolError("validation_error", 422, str(error)) from error
    canonical = json.dumps(
        request.model_dump(exclude_none=True),
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    ).encode("utf-8")

    from backend.mcp.runtime import llm_context_scope
    from backend.api.modules.requirements_core.public import (
        generate_inline_acceptance_criteria,
    )

    async with AsyncSessionLocal() as session:
        try:
            async with llm_context_scope(context, session, project_id=None):
                criteria = await generate_inline_acceptance_criteria(
                    scenario_name=request.scenario.name,
                    scenario_content=request.scenario.content,
                    actor_name=request.actor.name if request.actor else "",
                    actor_description=(
                        request.actor.description if request.actor else ""
                    ),
                    feature_name=request.feature.name if request.feature else "",
                    feature_description=(
                        request.feature.description if request.feature else ""
                    ),
                    user_requirements=request.user_requirements,
                    user_feedback=request.user_feedback,
                )
        except MCPToolError:
            raise
        except ValueError as error:
            raise MCPToolError("generation_invalid", 502, str(error)) from error

    return {
        "capability_id": "acceptance_criteria_generation",
        "schema_version": "a08.inline-generation.v1",
        "input_hash": hashlib.sha256(canonical).hexdigest(),
        "result": {
            "scenario": {
                "name": request.scenario.name,
                "content": request.scenario.content,
            },
            "actor": request.actor.name if request.actor else None,
            "feature": request.feature.name if request.feature else None,
            "acceptance_criteria": list(criteria),
        },
    }


async def update_project_configuration(
    context: MCPPrincipalContext,
    project_ref: str,
    content_locale: str | None,
    *,
    content_locale_provided: bool,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "projects:manage")
    from backend.api.modules.project_configuration.public import (
        update_project_configuration_command,
    )

    payload: dict[str, Any] = {}
    if content_locale_provided:
        payload["content_locale"] = content_locale

    async def mutate(session, operation, project):
        result = await update_project_configuration_command(
            session=session,
            project_public_id=project_ref,
            user_id=context.principal.user_id,
            content_locale=content_locale,
            update_content_locale=content_locale_provided,
            delegation=context.principal.delegation,
        )
        return result.model_dump(mode="json")

    result = await _action(
        context,
        action="project.configuration.update",
        project_ref=project_ref,
        branch_ref=None,
        payload=payload,
        resources=None,
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result)


async def update_generation_strategies(
    context: MCPPrincipalContext,
    project_ref: str,
    payload: dict[str, Any],
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "projects:manage")
    from backend.api.modules.project_configuration.public import (
        update_generation_strategies_command,
    )

    async def mutate(session, operation, project):
        result = await update_generation_strategies_command(
            session=session,
            project_public_id=project_ref,
            user_id=context.principal.user_id,
            payload=payload,
            delegation=context.principal.delegation,
        )
        return result.model_dump(mode="json")

    result = await _action(
        context,
        action="project.generation_strategy.update",
        project_ref=project_ref,
        branch_ref=None,
        payload=payload,
        resources=None,
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result, lambda payload: {"result": payload})


async def transition_project_stage(
    context: MCPPrincipalContext,
    project_ref: str,
    action: str,
    force: bool = False,
    branch_ref: str | None = None,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "projects:manage")
    from backend.api.modules.project_lifecycle.public import (
        transition_project_stage_command,
    )

    async def mutate(session, operation, project):
        result = await transition_project_stage_command(
            session=session,
            project_public_id=project_ref,
            user_id=context.principal.user_id,
            action=action,
            force=force,
            branch_ref=branch_ref,
            delegation=context.principal.delegation,
        )
        return result

    result = await _action(
        context,
        action="project.stage.transition",
        project_ref=project_ref,
        branch_ref=branch_ref,
        payload={"action": action, "force": force},
        resources=None,
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result)


async def delete_perception_slot(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "requirements:write")
    from backend.api.modules.project_lifecycle.public import (
        delete_perception_slot_command,
    )

    async def mutate(session, operation, project):
        result = await delete_perception_slot_command(
            session=session,
            project_public_id=project_ref,
            user_id=context.principal.user_id,
            branch_ref=branch_ref,
            delegation=context.principal.delegation,
        )
        return result

    result = await _action(
        context,
        action="project.perception_slot.delete",
        project_ref=project_ref,
        branch_ref=branch_ref,
        payload={},
        resources=None,
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result)

async def update_finding_status(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str,
    finding_id: str,
    status: str,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "diagnostics:write")
    from backend.api.modules.diagnosis_quality.public import (
        update_finding_status_command,
    )

    async def mutate(session, operation, project):
        result = await update_finding_status_command(
            session=session,
            project_public_id=project_ref,
            user_id=context.principal.user_id,
            branch_ref=branch_ref,
            finding_id=finding_id,
            status=status,
            delegation=context.principal.delegation,
        )
        return {**result, "project_id": project_ref}

    result = await _action(
        context,
        action="diagnosis.finding.status.update",
        project_ref=project_ref,
        branch_ref=branch_ref,
        payload={"finding_id": finding_id, "status": status},
        resources=None,
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result)

async def create_knowledge_workspace(context: MCPPrincipalContext) -> dict:
    require_scope(context, "knowledge:write")
    async with AsyncSessionLocal() as session:
        result = await KnowledgeApplicationService.create_account_workspace(
            session, context.principal
        )
        await session.commit()
        return result.model_dump(mode="json")


async def upload_knowledge_document(
    context: MCPPrincipalContext,
    workspace_id: str,
    filename: str,
    content_type: str,
    content_base64: str,
) -> dict:
    require_scope(context, "knowledge:write")
    async with AsyncSessionLocal() as session:
        result = await KnowledgeApplicationService.upload_workspace_document(
            session,
            context.principal,
            workspace_id,
            filename=filename,
            content_type=content_type,
            content=base64.b64decode(content_base64),
        )
        await session.commit()
        return result.model_dump(mode="json")


async def delete_knowledge_document(
    context: MCPPrincipalContext,
    workspace_id: str,
    document_id: str,
) -> dict:
    require_scope(context, "knowledge:write")
    async with AsyncSessionLocal() as session:
        result = await KnowledgeApplicationService.delete_workspace_document(
            session, context.principal, workspace_id, document_id
        )
        await session.commit()
        return {"document_id": result}


async def retry_knowledge_document(
    context: MCPPrincipalContext,
    workspace_id: str,
    document_id: str,
) -> dict:
    require_scope(context, "knowledge:write")
    async with AsyncSessionLocal() as session:
        result = await KnowledgeApplicationService.retry_workspace_document(
            session, context.principal, workspace_id, document_id
        )
        await session.commit()
        return result.model_dump(mode="json")


async def upload_project_knowledge_document(
    context: MCPPrincipalContext,
    project_ref: str,
    filename: str,
    content_type: str,
    content_base64: str,
) -> dict:
    require_scope(context, "knowledge:write")
    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        result = await KnowledgeApplicationService.upload_project_document(
            session,
            context.principal,
            project.public_id,
            filename=filename,
            content_type=content_type,
            content=base64.b64decode(content_base64),
        )
        await session.commit()
        return result.model_dump(mode="json")


async def set_project_knowledge_ai_enabled(
    context: MCPPrincipalContext,
    project_ref: str,
    document_id: str,
    ai_enabled: bool,
) -> dict:
    require_scope(context, "knowledge:write")
    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        result = await KnowledgeApplicationService.set_project_document_ai_enabled(
            session,
            context.principal,
            project.public_id,
            document_id,
            ai_enabled,
        )
        await session.commit()
        return result.model_dump(mode="json")


async def delete_project_knowledge_document(
    context: MCPPrincipalContext,
    project_ref: str,
    document_id: str,
) -> dict:
    require_scope(context, "knowledge:write")
    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        result = await KnowledgeApplicationService.delete_project_document(
            session, context.principal, project.public_id, document_id
        )
        await session.commit()
        return {"document_id": result}


async def retry_project_knowledge_document(
    context: MCPPrincipalContext,
    project_ref: str,
    document_id: str,
) -> dict:
    require_scope(context, "knowledge:write")
    async with AsyncSessionLocal() as session:
        project = await _project(session, context, project_ref)
        result = await KnowledgeApplicationService.retry_project_document(
            session, context.principal, project.public_id, document_id
        )
        await session.commit()
        return result.model_dump(mode="json")

async def write_requirement_kind(
    context: MCPPrincipalContext,
    kind: str,
    operation: str,
    project_ref: str,
    branch_ref: str,
    fields: dict[str, Any] | None,
    object_ref: str | None,
    expected_model_revision: int,
    idempotency_key: str | None = None,
) -> dict:
    allowed = {
        "actor": "requirement.actor.write",
        "feature": "requirement.feature.write",
        "scenario": "requirement.scenario.write",
        "business_object": "requirement.business_object.write",
        "flow": "requirement.flow.write",
        "domain_rule": "requirement.rule.write",
        "acceptance_criterion": "requirement.scenario.write",
    }
    if kind not in allowed:
        raise MCPToolError("unsupported_requirement_kind", 400, kind)
    if operation == "create":
        item = {
            "op": "create",
            "kind": kind,
            "client_ref": "input",
            "fields": fields or {},
        }
    elif operation in {"update", "delete"}:
        if not object_ref:
            raise MCPToolError("object_ref_required", 400, "object_ref is required")
        if isinstance(object_ref, dict):
            ref_value = object_ref
        else:
            text = str(object_ref)
            if ":" in text:
                ref_kind, logical_uuid = text.split(":", 1)
                if ref_kind == "rule":
                    ref_kind = "domain_rule"
                if ref_kind != kind:
                    raise MCPToolError(
                        "object_ref_kind_mismatch",
                        400,
                        f"object_ref kind does not match {kind}",
                    )
            else:
                logical_uuid = text
            if not logical_uuid:
                raise MCPToolError("invalid_ref", 400, "object_ref is invalid")
            ref_value = {"kind": kind, "logical_uuid": logical_uuid}
        item = {
            "op": operation,
            "kind": kind,
            "ref": ref_value,
            "fields": fields or {},
        }
    else:
        raise MCPToolError("unsupported_operation", 400, operation)
    return await apply_changes(
        context,
        project_ref,
        branch_ref,
        [item],
        expected_model_revision=expected_model_revision,
        idempotency_key=idempotency_key,
    )

async def update_merge_policy(
    context: MCPPrincipalContext,
    project_ref: str,
    policy: str,
    expected_policy_revision: int,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "versions:write")
    from backend.api.modules.version_control.public import (
        update_merge_policy_command,
    )

    async def mutate(session, operation, project):
        return await update_merge_policy_command(
            session=session,
            project_public_id=project_ref,
            user_id=context.principal.user_id,
            policy=policy,
            expected_policy_revision=expected_policy_revision,
            delegation=context.principal.delegation,
        )

    result = await _action(
        context,
        action="project.merge_policy.update",
        project_ref=project_ref,
        branch_ref=None,
        payload={
            "policy": policy,
            "expected_policy_revision": expected_policy_revision,
        },
        resources=None,
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result)

async def update_account_preferences(
    context: MCPPrincipalContext,
    preferred_locale: str,
) -> dict:
    async with AsyncSessionLocal() as session:
        locale = await UserPreferencesService().update_locale_for_user(
            session=session,
            user_id=context.principal.user_id,
            preferred_locale=preferred_locale,
        )
        await session.commit()
        return {"preferred_locale": locale}

async def set_scope_kano(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str,
    status: str,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "requirements:write")
    if status not in {"skipped", "missing"}:
        raise MCPToolError("invalid_kano_status", 400, status)
    action = "requirement.scope.kano.skip" if status == "skipped" else "requirement.scope.kano.reset"

    async def mutate(session, operation, project):
        return await ScopeService().set_kano_status(
            project_id=project.internal_id,
            status=status,
            session=session,
            workspace_id=operation.target_workspace_id,
        )

    result = await _action(
        context,
        action=action,
        project_ref=project_ref,
        branch_ref=branch_ref,
        payload={},
        expected_model_revision=None,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result)

async def update_node_status(
    context: MCPPrincipalContext,
    project_ref: str,
    branch_ref: str,
    node_kind: str,
    node_id: int,
    confirmation_status: str,
    expected_model_revision: int,
    idempotency_key: str | None = None,
) -> dict:
    require_scope(context, "requirements:write")

    async def mutate(session, operation, project):
        result = await NodeStatusCommands().update_status(
            session=session,
            principal=context.principal,
            project_public_id=project.public_id,
            branch_ref=branch_ref,
            command=UpdateNodeStatusCommand(
                node_kind=node_kind,
                node_id=node_id,
                confirmation_status=confirmation_status,
            ),
        )
        return result.model_dump(mode="json") if hasattr(result, "model_dump") else asdict(result)

    result = await _action(
        context,
        action="node_status.update",
        project_ref=project_ref,
        branch_ref=branch_ref,
        payload={
            "node_kind": node_kind,
            "node_id": node_id,
            "confirmation_status": confirmation_status,
        },
        expected_model_revision=expected_model_revision,
        idempotency_key=idempotency_key,
        callback=mutate,
    )
    return _stable(result)


async def mark_notifications_read(
    context: MCPPrincipalContext,
    notification_ids: list[int],
) -> dict:
    async with AsyncSessionLocal() as session:
        await NotificationService().mark_read(
            context.principal.user_id, notification_ids, session
        )
        await session.commit()
        return {"message": "notifications_marked_read"}
