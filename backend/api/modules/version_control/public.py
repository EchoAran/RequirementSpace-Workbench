"""
Version Control Domain Module Public Facade.
对外导出的稳定 API 接口与迁移工具。
"""
from backend.api.modules.version_control.application.branch_service import (
    create_branch,
    delete_branch,
    get_active_branch_preference,
    get_active_branch_preference_for_member,
    get_branch_detail,
    list_branches,
    rename_branch,
    resolve_branch_head_public_id,
    resolve_branch_context,
    set_active_branch_preference,
    set_active_branch_preference_for_member,
    transfer_branch_responsibility,
)
from backend.api.modules.version_control.application.branch_commands import (
    create_branch_command,
    delete_branch_command,
    rename_branch_command,
    transfer_branch_responsibility_command,
)
from backend.api.modules.version_control.application.apply_commands import (
    apply_and_commit_command,
)
from backend.api.modules.version_control.application.clean_initialization import (
    create_initial_workspace,
    finalize_initial_commit,
    initialize_project_version_control,
)
from backend.api.modules.version_control.application.commit_service import (
    create_commit,
    get_commit_detail,
    list_commits,
    resolve_commit_in_project,
    revert_commit,
)
from backend.api.modules.version_control.application.commit_commands import (
    create_commit_command,
    revert_commit_command,
)
from backend.api.modules.version_control.application.diff_service import (
    get_diff,
    get_entity_diff,
    resolve_state,
)
from backend.api.modules.version_control.application.errors import (
    BranchNotFoundError,
    CommitNotFoundError,
    HeadChangedError,
    InvalidDiffRefError,
    MergeBlockedError,
    MergeConflictError,
    ProtectedBranchError,
    WorkspaceRevisionChangedError,
)
from backend.api.modules.version_control.application.merge_execution import (
    get_merge_preview,
    perform_merge,
)
from backend.api.modules.version_control.application.merge_commands import (
    create_merge_request_command,
    merge_merge_request_command,
)
from backend.api.modules.version_control.application.merge_service import (
    add_mr_comment,
    close_mr,
    compute_mr_preview,
    create_merge_request,
    get_mr_detail,
    list_merge_requests,
    reopen_mr_comment,
    resolve_mr_comment,
    review_mr,
)
from backend.api.modules.version_control.application.policy_service import (
    update_merge_policy_command,
)
from backend.api.modules.version_control.application.workspace_restoration import (
    copy_workspace,
    restore_workspace_from_state,
)
from backend.api.modules.version_control.application.workspace_serializer import (
    build_workspace_state_dict,
    serialize_workspace,
)
from backend.api.modules.version_control.domain.semantic_diff import (
    compute_semantic_diff,
    find_entity_meta,
)
from backend.api.modules.version_control.domain.semantic_merge import (
    compute_three_way_merge,
)
from backend.api.modules.version_control.domain.serializer import (
    compute_state_hash,
    serialize_requirement_space,
    to_deterministic_json,
)
from backend.api.modules.version_control.domain.uuid_generator import (
    ensure_logical_uuid,
    generate_logical_uuid,
)
from backend.api.modules.version_control.schemas import (
    ApplyAndCommitRequest,
    ApplyAndCommitResponse,
    BranchDetailResponse,
    BranchCreateRequest,
    BranchUpdateRequest,
    CommitDetailResponse,
    CommitCreateRequest,
    MergeResponse,
    MergeRequestDetailResponse,
    MergeRequestCreateRequest,
    MergeCommentCreateRequest,
    MergePolicyResponse,
    MergePolicyUpdateRequest,
    MergeRequestPayload,
    MergeReviewRequest,
)

__all__ = [
    "ApplyAndCommitRequest",
    "ApplyAndCommitResponse",
    "apply_and_commit_command",
    "BranchDetailResponse",
    "BranchCreateRequest",
    "BranchNotFoundError",
    "BranchUpdateRequest",
    "CommitDetailResponse",
    "CommitCreateRequest",
    "CommitNotFoundError",
    "HeadChangedError",
    "InvalidDiffRefError",
    "MergeBlockedError",
    "MergeConflictError",
    "MergeRequestCreateRequest",
    "MergeRequestDetailResponse",
    "MergeCommentCreateRequest",
    "MergeResponse",
    "MergePolicyResponse",
    "MergePolicyUpdateRequest",
    "MergeRequestPayload",
    "MergeReviewRequest",
    "ProtectedBranchError",
    "WorkspaceRevisionChangedError",
    "add_mr_comment",
    "build_workspace_state_dict",
    "close_mr",
    "compute_mr_preview",
    "compute_semantic_diff",
    "compute_state_hash",
    "compute_three_way_merge",
    "copy_workspace",
    "create_branch",
    "create_branch_command",
    "create_commit",
    "create_commit_command",
    "create_initial_workspace",
    "create_merge_request",
    "create_merge_request_command",
    "merge_merge_request_command",
    "delete_branch",
    "delete_branch_command",
    "ensure_logical_uuid",
    "finalize_initial_commit",
    "find_entity_meta",
    "generate_logical_uuid",
    "get_branch_detail",
    "get_active_branch_preference",
    "get_active_branch_preference_for_member",
    "get_commit_detail",
    "get_diff",
    "get_entity_diff",
    "get_merge_preview",
    "get_mr_detail",
    "initialize_project_version_control",
    "list_branches",
    "list_commits",
    "list_merge_requests",
    "normalize_branch_responsible_payload",
    "perform_merge",
    "rename_branch",
    "rename_branch_command",
    "resolve_branch_context",
    "resolve_branch_head_public_id",
    "resolve_commit_in_project",
    "resolve_state",
    "restore_workspace_from_state",
    "revert_commit",
    "revert_commit_command",
    "review_mr",
    "reopen_mr_comment",
    "resolve_mr_comment",
    "set_active_branch_preference",
    "set_active_branch_preference_for_member",
    "serialize_requirement_space",
    "serialize_workspace",
    "to_deterministic_json",
    "transfer_branch_responsibility",
    "transfer_branch_responsibility_command",
    "update_merge_policy_command",
]


def normalize_branch_responsible_payload(payload) -> dict:
    """按转交命令自己的合同生成幂等摘要输入（被忽略字段不参与摘要）。"""
    from pydantic import ValidationError

    from backend.api.modules.version_control.schemas import (
        BranchResponsibleTransferRequest,
    )

    if not isinstance(payload, dict):
        return {}
    try:
        return BranchResponsibleTransferRequest.model_validate(payload).model_dump(
            mode="json"
        )
    except ValidationError:
        return dict(payload)


async def authorize_branch_lifecycle(
    session,
    project_db_id: int,
    branch_public_id: str,
    user_id: int | None,
    permission: str,
    *,
    owner_user_id: int | None = None,
    project_role: str | None = None,
) -> bool:
    """按规范分支身份复用现有规则判定改名/删除权限（传输无关）。

    对象仍存在时使用现行分支规则；对象已删除时按回执中的归属事实与当前项目角色
    重新判定，不复用旧允许结论。
    """

    def _run(sync_session):
        from sqlalchemy import select

        from backend.database.model import RequirementBranchModel

        exists = sync_session.scalars(
            select(RequirementBranchModel.id).where(
                RequirementBranchModel.project_id == project_db_id,
                RequirementBranchModel.public_id == branch_public_id,
                RequirementBranchModel.status == "active",
            )
        ).first()
        if exists is not None:
            _branch, _workspace, permissions = resolve_branch_context(
                sync_session, project_db_id, branch_public_id, user_id
            )
            return bool(permissions.get(permission, False))
        if project_role in {"owner", "admin"}:
            return True
        return owner_user_id is not None and owner_user_id == user_id

    return await session.run_sync(_run)


def _register_lifecycle_authorizers() -> None:
    """把版本模块的现行规则注册为共同动作授权（HTTP 与非 HTTP 同一实现）。"""
    from backend.application.errors import ApplicationError
    from backend.application.operations import register_action_authorizer

    def _authorizer(permission: str, denial: str, *, replay_only: bool = False):
        async def authorize(session, target, actor_user_id, operation=None) -> None:
            if replay_only and (
                operation is None or operation.idempotency_key is None
            ):
                return
            if target.branch_public_id is None or target.project_db_id is None:
                return
            allowed = await authorize_branch_lifecycle(
                session,
                target.project_db_id,
                target.branch_public_id,
                actor_user_id,
                permission,
                owner_user_id=target.owner_user_id,
                project_role=target.actor_role,
            )
            if not allowed:
                raise ApplicationError("branch_action_forbidden", 403, detail=denial)

        return authorize

    register_action_authorizer(
        "branch.rename",
        _authorizer(
            "can_rename",
            "Cannot rename protected main branch or branch owned by another user",
        ),
    )
    register_action_authorizer(
        "branch.delete",
        _authorizer(
            "can_delete",
            "Cannot delete protected or default main branch, or branch owned by another user",
        ),
    )
    register_action_authorizer(
        "version.commit.create",
        _authorizer(
            "can_write",
            "Branch is read-only or protected for current user",
            replay_only=True,
        ),
    )


_register_lifecycle_authorizers()
