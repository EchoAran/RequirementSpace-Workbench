"""
Branch Application Service.
负责分支的生命周期管理（创建、列表、详情、重命名、删除）与分支上下文解析。
基于 SQLAlchemy Session 提供高内聚的同步领域函数。
"""
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.api.modules.version_control.application.confirmation_metadata import (
    build_confirmation_entries,
    candidate_entries_from_commit,
    inherit_confirmations,
)
from backend.api.modules.version_control.application.workspace_restoration import (
    copy_workspace,
    restore_workspace_from_state,
)
from backend.api.modules.version_control.application.workspace_serializer import (
    serialize_workspace,
)
from backend.api.modules.version_control.domain.serializer import (
    compute_state_hash,
    to_deterministic_json,
)
from backend.api.modules.version_control.schemas import (
    BranchCreateRequest,
    BranchDetailResponse,
    BranchPermissions,
    BranchSummaryResponse,
    BranchUpdateRequest,
    WorkspaceDirtySummary,
)
from backend.database.model import (
    BranchWorkspaceModel,
    ProjectModel,
    RequirementBranchModel,
    RequirementCommitModel,
)


def resolve_branch_context(
    db: Session,
    project_id: int,
    branch_ref: str | None = None,
    user_id: int | None = None,
) -> tuple[RequirementBranchModel | None, BranchWorkspaceModel | None, dict[str, Any]]:
    """
    根据请求中的 branch_ref (支持 public_id, id, name) 解析对应的分支与 BranchWorkspace。
    如果未传入 branch_ref，则默认回退至 main 主分支。
    """
    branch: RequirementBranchModel | None = None
    from sqlalchemy.orm import joinedload

    if branch_ref is not None and str(branch_ref).strip() != "":
        ref_str = str(branch_ref).strip()
    # Public identifiers and names are accepted branch references.
        stmt = select(RequirementBranchModel).options(joinedload(RequirementBranchModel.head_commit)).where(
            RequirementBranchModel.project_id == project_id,
            RequirementBranchModel.status == "active",
            (RequirementBranchModel.public_id == ref_str) | (RequirementBranchModel.name == ref_str)
        )
        branch = db.scalars(stmt).first()

    # Numeric references may identify the physical primary key.
        if not branch and ref_str.isdigit():
            stmt = select(RequirementBranchModel).options(joinedload(RequirementBranchModel.head_commit)).where(
                RequirementBranchModel.project_id == project_id,
                RequirementBranchModel.status == "active",
                RequirementBranchModel.id == int(ref_str)
            )
            branch = db.scalars(stmt).first()

        if not branch:
            raise ValueError(f"Branch '{branch_ref}' not found in project {project_id}")
    else:
        # 回退至默认 main 分支
        stmt = select(RequirementBranchModel).options(joinedload(RequirementBranchModel.head_commit)).where(
            RequirementBranchModel.project_id == project_id,
            RequirementBranchModel.status == "active",
            RequirementBranchModel.name == "main",
        )
        branch = db.scalars(stmt).first()

    if not branch:
        raise ValueError(f"Branch 'main' not found in project {project_id}")

    workspace = db.scalars(
        select(BranchWorkspaceModel).where(
            BranchWorkspaceModel.project_id == project_id,
            BranchWorkspaceModel.branch_id == branch.id,
        )
    ).first()

    if not workspace:
        raise ValueError(
            f"BranchWorkspace not found for branch '{branch.name}' (id: {branch.id}) in project {project_id}"
        )

    # 查找用户的项目角色与写/增/删权限
    is_owner_or_admin = False
    is_editor_or_above = False
    if user_id is not None:
        project = db.get(ProjectModel, project_id)
        if project and project.owner_user_id == user_id:
            is_owner_or_admin = True
            is_editor_or_above = True
        else:
            from backend.database.model import ProjectMemberModel
            member = db.scalars(
                select(ProjectMemberModel).where(
                    ProjectMemberModel.project_id == project_id,
                    ProjectMemberModel.user_id == user_id,
                    ProjectMemberModel.status == "active",
                )
            ).first()
            if member:
                if member.role in ("owner", "admin"):
                    is_owner_or_admin = True
                    is_editor_or_above = True
                elif member.role == "editor":
                    is_editor_or_above = True

    # 编辑能力按当前负责人判定；创建人只作为历史来源，转交后不再据此获得写权限。
    is_responsible = (user_id is not None and branch.responsible_user_id == user_id)
    is_protected_branch = bool(branch.is_protected or branch.is_default or branch.name == "main")

    if is_protected_branch:
        can_write = False
        can_delete = False
        can_rename = False
    else:
        # 可写条件必须同时满足“角色允许写（editor 及以上）”和“是负责人或 admin/owner”
        can_write = is_editor_or_above and (is_owner_or_admin or is_responsible)
        can_delete = is_editor_or_above and (is_owner_or_admin or is_responsible)
        can_rename = is_editor_or_above and (is_owner_or_admin or is_responsible)

    permissions = {
        "can_write": can_write,
        "can_delete": can_delete,
        "can_rename": can_rename,
        "is_protected": is_protected_branch,
    }

    return branch, workspace, permissions


def compute_workspace_dirty_summary(
    db: Session,
    workspace: BranchWorkspaceModel | None,
    head_commit: RequirementCommitModel | None,
) -> WorkspaceDirtySummary:
    """比较工作区当前状态与 head commit 状态，返回是否脏及修改实体数量。

    该比较必须基于与 Commit state_json 同构的规范化状态，否则物理主键差异会误报脏数据。
    序列化失败属于真实错误，直接向上抛出让调用方感知，而不是静默返回“未修改”。
    """
    if not workspace or not head_commit or not head_commit.state_json:
        return WorkspaceDirtySummary(is_dirty=False, modified_entities_count=0)

    import json

    from backend.api.modules.version_control.application.workspace_serializer import (
        serialize_workspace,
    )
    current_state = serialize_workspace(db, workspace)
    head_state = json.loads(head_commit.state_json)
    if current_state == head_state:
        return WorkspaceDirtySummary(is_dirty=False, modified_entities_count=0)

    modified_count = 0
    if current_state.get("project_metadata") != head_state.get("project_metadata"):
        modified_count += 1
    for key in (
        "actors",
        "features",
        "feature_relations",
        "scenarios",
        "business_objects",
        "flows",
        "scopes",
    ):
        current_items = {e["logical_uuid"]: e for e in current_state.get(key, [])}
        head_items = {e["logical_uuid"]: e for e in head_state.get(key, [])}
        modified_count += len(set(current_items) - set(head_items))
        modified_count += len(set(head_items) - set(current_items))
        for entity_uuid in set(current_items) & set(head_items):
            if current_items[entity_uuid] != head_items[entity_uuid]:
                modified_count += 1
    return WorkspaceDirtySummary(is_dirty=True, modified_entities_count=modified_count)


def list_branches(
    db: Session,
    project_id: int,
    user_id: int | None = None,
) -> list[BranchSummaryResponse]:
    """列表列出项目下的所有活跃分支及其上下文数据。"""
    stmt = (
        select(RequirementBranchModel)
        .where(
            RequirementBranchModel.project_id == project_id,
            RequirementBranchModel.status == "active",
        )
        .order_by(RequirementBranchModel.is_default.desc(), RequirementBranchModel.created_at.asc())
    )
    branches = db.scalars(stmt).all()

    result: list[BranchSummaryResponse] = []
    for b in branches:
        head_commit = db.get(RequirementCommitModel, b.head_commit_id) if b.head_commit_id else None
        source_commit = db.get(RequirementCommitModel, b.source_commit_id) if b.source_commit_id else None

        _, ws, perms = resolve_branch_context(db, project_id, b.public_id, user_id)
        dirty_summary = compute_workspace_dirty_summary(db, ws, head_commit)

        result.append(
            BranchSummaryResponse(
                id=b.id,
                public_id=b.public_id,
                project_id=b.project_id,
                name=b.name,
                description=b.description,
                head_commit_id=b.head_commit_id,
                head_commit_public_id=head_commit.public_id if head_commit else None,
                source_commit_id=b.source_commit_id,
                source_commit_public_id=source_commit.public_id if source_commit else None,
                is_protected=b.is_protected or b.is_default or b.name == "main",
                is_default=b.is_default,
                responsible_user_id=b.responsible_user_id,
                status=b.status,
                created_at=b.created_at,
                updated_at=b.updated_at,
                permissions=BranchPermissions(**perms),
                workspace_dirty=dirty_summary,
            )
        )
    return result


def get_branch_detail(
    db: Session,
    project_id: int,
    branch_ref: str,
    user_id: int | None = None,
) -> BranchDetailResponse:
    """获取单个分支的详细建模信息与 BranchWorkspace 摘要。"""
    branch, workspace, permissions = resolve_branch_context(db, project_id, branch_ref, user_id)
    if not branch or not workspace:
        raise ValueError(f"Branch '{branch_ref}' not found in project {project_id}")

    head_commit = db.get(RequirementCommitModel, branch.head_commit_id) if branch.head_commit_id else None
    source_commit = db.get(RequirementCommitModel, branch.source_commit_id) if branch.source_commit_id else None
    dirty_summary = compute_workspace_dirty_summary(db, workspace, head_commit)

    return BranchDetailResponse(
        id=branch.id,
        public_id=branch.public_id,
        project_id=branch.project_id,
        name=branch.name,
        description=branch.description,
        head_commit_id=branch.head_commit_id,
        head_commit_public_id=head_commit.public_id if head_commit else None,
        source_commit_id=branch.source_commit_id,
        source_commit_public_id=source_commit.public_id if source_commit else None,
        is_protected=branch.is_protected or branch.is_default or branch.name == "main",
        is_default=branch.is_default,
        responsible_user_id=branch.responsible_user_id,
        status=branch.status,
        created_at=branch.created_at,
        updated_at=branch.updated_at,
        permissions=BranchPermissions(**permissions),
        workspace_id=workspace.id,
        user_requirements=workspace.user_requirements,
        kano_status=workspace.kano_status,
        unlocked_stages=workspace.unlocked_stages,
        workspace_dirty=dirty_summary,
    )


def create_branch(
    db: Session,
    project_id: int,
    req: BranchCreateRequest,
    user_id: int | None = None,
    responsible_user_id: int | None = None,
) -> BranchDetailResponse:
    """从指定 Commit 或源分支 Head 创建新分支，并恢复全新的 BranchWorkspace 实体数据。

    写入依据必须由外层动作显式声明（HTTP 入口由共同协议登记，直接调用由调用方声明
    一次 initialization 上下文）；本函数不在缺上下文时自动升级为依据，内部恢复也不
    另立上下文，避免初始化依据泄漏到后续用户命令。
    """
    # Branch creation requires editor access.
    if user_id is not None:
        project = db.get(ProjectModel, project_id)
        is_editor_or_above = False
        if project and project.owner_user_id == user_id:
            is_editor_or_above = True
        else:
            from backend.database.model import ProjectMemberModel
            member = db.scalars(
                select(ProjectMemberModel).where(
                    ProjectMemberModel.project_id == project_id,
                    ProjectMemberModel.user_id == user_id,
                )
            ).first()
            if member and member.role in ("owner", "admin", "editor"):
                is_editor_or_above = True
        if not is_editor_or_above:
            raise PermissionError("insufficient_project_role: Branch creation requires at least 'editor' role.")

    # Branch names are unique within a project.
    stmt = select(RequirementBranchModel).where(
        RequirementBranchModel.project_id == project_id,
        RequirementBranchModel.name == req.name,
    )
    if db.scalars(stmt).first():
        raise ValueError(f"Branch name '{req.name}' already exists in project {project_id}")

    # The source commit and workspace define the branch baseline.
    source_commit: RequirementCommitModel | None = None
    source_workspace: BranchWorkspaceModel | None = None

    src_branch: RequirementBranchModel | None = None
    if req.source_commit_public_id:
        c_stmt = select(RequirementCommitModel).where(
            RequirementCommitModel.project_id == project_id,
            RequirementCommitModel.public_id == req.source_commit_public_id,
        )
        source_commit = db.scalars(c_stmt).first()
        if not source_commit:
            raise ValueError(f"Source commit '{req.source_commit_public_id}' not found")
        if req.source_branch_public_id:
            src_branch = db.scalars(
                select(RequirementBranchModel).where(
                    RequirementBranchModel.project_id == project_id,
                    (RequirementBranchModel.public_id == req.source_branch_public_id)
                    | (RequirementBranchModel.name == req.source_branch_public_id),
                )
            ).first()
    elif req.source_branch_public_id:
        b_stmt = select(RequirementBranchModel).where(
            RequirementBranchModel.project_id == project_id,
            (RequirementBranchModel.public_id == req.source_branch_public_id) | (RequirementBranchModel.name == req.source_branch_public_id)
        )
        src_branch = db.scalars(b_stmt).first()
        if not src_branch:
            raise ValueError(f"Source branch '{req.source_branch_public_id}' not found")
        source_commit = db.get(RequirementCommitModel, src_branch.head_commit_id) if src_branch.head_commit_id else None
    else:
        # 默认基于 main 主分支 head
        m_stmt = select(RequirementBranchModel).where(
            RequirementBranchModel.project_id == project_id,
            RequirementBranchModel.name == "main",
        )
        main_branch = db.scalars(m_stmt).first()
        if main_branch:
            source_commit = db.get(RequirementCommitModel, main_branch.head_commit_id) if main_branch.head_commit_id else None
            ws_stmt = select(BranchWorkspaceModel).where(
                BranchWorkspaceModel.project_id == project_id,
                BranchWorkspaceModel.branch_id == main_branch.id,
            )
            source_workspace = db.scalars(ws_stmt).first()

    if src_branch is not None:
        source_workspace = db.scalars(
            select(BranchWorkspaceModel).where(
                BranchWorkspaceModel.project_id == project_id,
                BranchWorkspaceModel.branch_id == src_branch.id,
            )
        ).first()

    if req.source_mode == "workspace":
        if source_workspace is None:
            raise ValueError("source_workspace_not_found")
        if req.source_workspace_revision is None:
            raise ValueError("source_workspace_revision_required")
        if source_workspace.model_revision != req.source_workspace_revision:
            raise ValueError(
                "source_workspace_revision_changed: "
                f"expected {req.source_workspace_revision}, "
                f"current {source_workspace.model_revision}"
            )
    elif req.source_mode == "commit" and source_commit is None:
        raise ValueError("source_commit_required")
    elif req.source_mode == "head" and source_commit is None:
        raise ValueError("source_head_required")

    # The branch record is created before its workspace copy.
    head_commit_id = source_commit.id if source_commit else None
    owner_user_id = db.scalar(
        select(ProjectModel.owner_user_id).where(ProjectModel.id == project_id)
    )
    new_branch = RequirementBranchModel(
        project_id=project_id,
        name=req.name,
        description=req.description or "",
        head_commit_id=head_commit_id,
        source_commit_id=head_commit_id,
        is_protected=False,
        is_default=False,
        created_by_user_id=user_id,
        responsible_user_id=responsible_user_id or user_id or owner_user_id,
        status="active",
    )
    db.add(new_branch)
    db.flush()

    # Each branch owns one isolated workspace.
    new_workspace = BranchWorkspaceModel(
        project_id=project_id,
        branch_id=new_branch.id,
        user_requirements="",
        kano_status="missing",
        unlocked_stages="",
    )
    db.add(new_workspace)
    db.flush()

    # Workspace content is restored from the explicitly selected source state.
    confirmations: list[dict[str, Any]] = []
    source_state_hash: str | None = None
    if req.source_mode == "workspace" and source_workspace is not None:
        copy_workspace(db, source_workspace, new_workspace)
        db.flush()
        source_state = serialize_workspace(db, new_workspace)
        source_state_hash = compute_state_hash(to_deterministic_json(source_state))
        candidates = build_confirmation_entries(
            db, source_workspace.id, source_state
        )
        confirmations = inherit_confirmations(
            db,
            project_id=project_id,
            workspace_id=new_workspace.id,
            branch_public_id=new_branch.public_id,
            normalized_state=source_state,
            candidates=candidates,
        )
    elif source_commit and source_commit.state_json:
        import json
        state_dict = json.loads(source_commit.state_json)
        source_state_hash = source_commit.state_hash
        restore_workspace_from_state(db, new_workspace, state_dict)
        db.flush()
        restored_state = serialize_workspace(db, new_workspace)
        confirmations = inherit_confirmations(
            db,
            project_id=project_id,
            workspace_id=new_workspace.id,
            branch_public_id=new_branch.public_id,
            normalized_state=restored_state,
            candidates=candidate_entries_from_commit(source_commit, db),
        )
    elif source_workspace:
        copy_workspace(db, source_workspace, new_workspace)
        db.flush()
        copied_state = serialize_workspace(db, new_workspace)
        candidates = build_confirmation_entries(
            db, source_workspace.id, copied_state
        )
        confirmations = inherit_confirmations(
            db,
            project_id=project_id,
            workspace_id=new_workspace.id,
            branch_public_id=new_branch.public_id,
            normalized_state=copied_state,
            candidates=candidates,
        )

    db.flush()
    new_branch.creation_metadata_json = {
        "source_mode": req.source_mode
        or ("commit" if req.source_commit_public_id else "head"),
        "source_branch_public_id": src_branch.public_id if src_branch else None,
        "source_commit_public_id": source_commit.public_id if source_commit else None,
        "source_workspace_revision": (
            req.source_workspace_revision if req.source_mode == "workspace" else None
        ),
        "source_state_hash": source_state_hash,
        "confirmation_count": len(confirmations),
        "confirmations": confirmations,
    }
    db.flush()

    return get_branch_detail(db, project_id, new_branch.public_id, user_id)


def rename_branch(
    db: Session,
    project_id: int,
    branch_ref: str,
    req: BranchUpdateRequest,
    user_id: int | None = None,
) -> BranchDetailResponse:
    """重命名非受保护分支。"""
    branch, _workspace, permissions = resolve_branch_context(db, project_id, branch_ref, user_id)
    if not branch:
        raise ValueError(f"Branch '{branch_ref}' not found")
    if not permissions.get("can_rename", False):
        raise ValueError("Cannot rename protected main branch or branch owned by another user")

    if req.name and req.name != branch.name:
        stmt = select(RequirementBranchModel).where(
            RequirementBranchModel.project_id == project_id,
            RequirementBranchModel.name == req.name,
            RequirementBranchModel.id != branch.id,
        )
        if db.scalars(stmt).first():
            raise ValueError(f"Branch name '{req.name}' already exists in project {project_id}")
        branch.name = req.name

    if req.description is not None:
        branch.description = req.description

    db.flush()

    return get_branch_detail(db, project_id, branch.public_id, user_id)


def transfer_branch_responsibility(
    db: Session,
    project_id: int,
    branch_ref: str,
    responsible_user_id: int,
    user_id: int | None = None,
) -> BranchDetailResponse:
    """把普通分支转交给当前有效的 editor 及以上成员。

    创建人历史保留在 ``created_by_user_id``，转交只改负责人。撤权或降权后成员不再是
    有效成员，转交与后续写入都按当前成员关系判定。
    """
    from backend.database.model import AuditLogModel, ProjectMemberModel

    branch, _workspace, _permissions = resolve_branch_context(
        db, project_id, branch_ref, user_id
    )
    if branch is None:
        raise ValueError(f"Branch '{branch_ref}' not found")
    project = db.get(ProjectModel, project_id)
    if project is None:
        raise ValueError("project_not_found")

    actor_role = None
    if user_id is not None:
        if project.owner_user_id == user_id:
            actor_role = "owner"
        else:
            actor = db.scalars(
                select(ProjectMemberModel).where(
                    ProjectMemberModel.project_id == project_id,
                    ProjectMemberModel.user_id == user_id,
                    ProjectMemberModel.status == "active",
                )
            ).first()
            actor_role = actor.role if actor else None
    if actor_role not in ("owner", "admin"):
        raise PermissionError("insufficient_project_role: only owner/admin can transfer")

    if branch.is_protected or branch.is_default or branch.name == "main":
        raise ValueError("protected_branch_not_transferable")

    new_responsible_role = None
    if project.owner_user_id == responsible_user_id:
        new_responsible_role = "owner"
    else:
        target_member = db.scalars(
            select(ProjectMemberModel).where(
                ProjectMemberModel.project_id == project_id,
                ProjectMemberModel.user_id == responsible_user_id,
                ProjectMemberModel.status == "active",
            )
        ).first()
        new_responsible_role = target_member.role if target_member else None
    if new_responsible_role not in ("owner", "admin", "editor"):
        raise ValueError("responsible_user_must_be_active_editor")

    previous_responsible_user_id = branch.responsible_user_id
    branch.responsible_user_id = responsible_user_id
    db.add(
        AuditLogModel(
            project_id=project_id,
            actor_user_id=user_id,
            action_type="branch_responsibility_transferred",
            summary=f"分支 {branch.name} 负责人变更",
            target_type="branch",
            target_id=branch.public_id,
            payload={
                "previous_responsible_user_id": previous_responsible_user_id,
                "responsible_user_id": responsible_user_id,
            },
        )
    )
    db.flush()
    return get_branch_detail(db, project_id, branch.public_id, user_id)


def delete_branch(
    db: Session,
    project_id: int,
    branch_ref: str,
    user_id: int | None = None,
) -> dict[str, Any]:
    """删除非受保护分支及关联的 BranchWorkspace。"""
    branch, _workspace, permissions = resolve_branch_context(db, project_id, branch_ref, user_id)
    if not branch:
        raise ValueError(f"Branch '{branch_ref}' not found")
    if not permissions.get("can_delete", False):
        raise ValueError("Cannot delete protected or default main branch, or branch owned by another user")

    # 检查是否有未关闭/未合并的 Merge Request（覆盖 source 与 target 两侧）
    from backend.database.model import MergeRequestModel
    active_mr = db.scalars(
        select(MergeRequestModel).where(
            MergeRequestModel.status.in_(["open", "approved", "changes_requested", "mergeable"]),
            (MergeRequestModel.source_branch_id == branch.id)
            | (MergeRequestModel.target_branch_id == branch.id),
        )
    ).first()
    if active_mr:
        raise ValueError(
            f"Cannot delete branch '{branch.name}' because it is involved in active Merge Request "
            f"'{active_mr.title}' (status: {active_mr.status})"
        )

    # End the lifecycle without deleting the row: MRs, commits and audit history keep
    # stable references to the source/target branch identity.
    branch.status = "deleted"
    from sqlalchemy import update

    from backend.database.model import (
        ChoiceGroupModel,
        ChoiceModel,
        CollaborationTaskModel,
    )

    branch_workspace = db.scalars(
        select(BranchWorkspaceModel).where(
            BranchWorkspaceModel.branch_id == branch.id
        )
    ).first()
    if branch_workspace is not None:
        db.execute(
            update(CollaborationTaskModel)
            .where(
                CollaborationTaskModel.workspace_id == branch_workspace.id,
                CollaborationTaskModel.status == "open",
            )
            .values(status="superseded")
        )
        db.execute(
            update(ChoiceGroupModel)
            .where(
                ChoiceGroupModel.workspace_id == branch_workspace.id,
                ChoiceGroupModel.status.in_(
                    ["open", "pending", "needs_confirmation"]
                ),
            )
            .values(status="stale")
        )
        db.execute(
            update(ChoiceModel)
            .where(
                ChoiceModel.workspace_id == branch_workspace.id,
                ChoiceModel.status == "candidate",
            )
            .values(status="stale")
        )
    db.flush()

    return {
        "status": "success",
        "message": f"Branch '{branch_ref}' deleted successfully",
        "project_id": project_id,
    }


def get_active_branch_preference(db: Session, project_id: int, user_id: int) -> str:
    """获取用户在指定项目中的当前活跃分支偏好，默认回退为 main。"""
    from backend.database.model import RequirementBranchModel, UserBranchPreferenceModel
    pref = db.execute(
        select(UserBranchPreferenceModel.branch_name).where(
            UserBranchPreferenceModel.user_id == user_id,
            UserBranchPreferenceModel.project_id == project_id,
        )
    ).scalar_one_or_none()
    if pref:
        b = db.execute(
            select(RequirementBranchModel).where(
                RequirementBranchModel.project_id == project_id,
                RequirementBranchModel.name == pref,
                RequirementBranchModel.status == "active",
            )
        ).scalar_one_or_none()
        if b:
            return pref
    return "main"


def set_active_branch_preference(db: Session, project_id: int, user_id: int, branch_name: str) -> str:
    """更新用户在指定项目中的当前活跃分支偏好。"""
    from backend.database.model import RequirementBranchModel, UserBranchPreferenceModel
    b = db.execute(
        select(RequirementBranchModel).where(
            RequirementBranchModel.project_id == project_id,
            RequirementBranchModel.name == branch_name,
            RequirementBranchModel.status == "active",
        )
    ).scalar_one_or_none()
    if not b:
        raise ValueError(f"Branch '{branch_name}' not found or inactive")

    pref = db.execute(
        select(UserBranchPreferenceModel).where(
            UserBranchPreferenceModel.user_id == user_id,
            UserBranchPreferenceModel.project_id == project_id,
        )
    ).scalar_one_or_none()
    if not pref:
        pref = UserBranchPreferenceModel(
            user_id=user_id,
            project_id=project_id,
            branch_name=branch_name,
        )
        db.add(pref)
    else:
        pref.branch_name = branch_name
    db.flush()
    return branch_name


async def _member_access(
    session,
    *,
    project_public_id: str,
    user_id: int,
    delegation=None,
):
    from backend.application.access import load_principal, require_project_member

    await load_principal(session, user_id)
    if delegation is None:
        return await require_project_member(session, project_public_id, user_id)
    return await require_project_member(
        session,
        project_public_id,
        user_id,
        delegation=delegation,
    )


async def get_active_branch_preference_for_member(
    session,
    *,
    project_public_id: str,
    user_id: int,
    delegation=None,
) -> str:
    access = await _member_access(
        session,
        project_public_id=project_public_id,
        user_id=user_id,
        delegation=delegation,
    )
    return await session.run_sync(
        lambda db: get_active_branch_preference(db, access.project.id, user_id)
    )


async def set_active_branch_preference_for_member(
    session,
    *,
    project_public_id: str,
    user_id: int,
    branch_name: str,
    delegation=None,
) -> str:
    from backend.application.errors import ApplicationError

    access = await _member_access(
        session,
        project_public_id=project_public_id,
        user_id=user_id,
        delegation=delegation,
    )
    try:
        return await session.run_sync(
            lambda db: set_active_branch_preference(
                db, access.project.id, user_id, branch_name
            )
        )
    except ValueError as error:
        message = str(error)
        if "not found" in message.lower():
            raise ApplicationError(
                "branch_not_found", 404, message
            ) from error
        raise ApplicationError("invalid_branch", 400, message) from error


async def resolve_branch_head_public_id(
    session,
    *,
    project_id: int,
    branch_ref: str | None,
    user_id: int | None,
    required: bool = True,
) -> str | None:
    """Return the branch head commit public id or a stable business error."""
    from backend.application.access import resolve_branch_access
    from backend.application.errors import ApplicationError

    access = await resolve_branch_access(
        session,
        project_id,
        branch_ref,
        user_id,
        require_write=False,
    )
    branch = access.branch
    if branch is None or branch.head_commit_id is None:
        if required:
            raise ApplicationError(
                "branch_head_missing", 409, "branch_head_missing"
            )
        return None
    commit = await session.get(RequirementCommitModel, branch.head_commit_id)
    if commit is None:
        if required:
            raise ApplicationError(
                "branch_head_missing", 409, "branch_head_missing"
            )
        return None
    return commit.public_id
