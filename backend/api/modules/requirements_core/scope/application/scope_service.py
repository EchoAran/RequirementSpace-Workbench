from sqlalchemy import select

from backend.database.model import (
    ConfirmationStatus,
    FeatureModel,
    ScopeModel,
)
from backend.services.audit_service import AuditService

audit_service = AuditService()
from backend.api.modules.requirements_core.scope.schemas import ScopeResponse
from backend.core.notifier import get_notifier

from .commands import ScopeUpsertCommand
from .scope_writer import (
    build_scope_update_diff,
    capture_scope_state,
    load_existing_scope,
    serialize_scope,
    upsert_scope,
)


class ScopeService:
    async def update_scope(
        self,
        project_id: int,
        feature_id: int,
        req: ScopeUpsertCommand,
        session,
        confirmation_status: str = ConfirmationStatus.AI_ASSUMPTION.value,
        *,
        workspace_id: int,
    ) -> ScopeResponse:
        scope = await load_existing_scope(
            session,
            project_id,
            feature_id,
            workspace_id=workspace_id,
        )

        if scope is not None:
            from backend.api.modules.optimistic_lock.public import snapshot_service
            await snapshot_service.check_optimistic_lock(session, "scope", scope, req.last_seen_updated_at)

        before = capture_scope_state(scope)
        scope = upsert_scope(
            session,
            feature_id=feature_id,
            scope=scope,
            request=req,
            confirmation_status=confirmation_status,
            workspace_id=workspace_id,
        )

        await session.flush()

        # 审计日志: 更新范围
        diff = build_scope_update_diff(before, scope)

        await audit_service.record(
            session=session,
            project_id=project_id,
            action_type="update_scope",
            summary=f"手动更新功能范围: feature_id={feature_id}, status={scope.status}",
            target_type="scope",
            target_id=scope.id,
            diff=diff,
        )

        await get_notifier().mark_stale(
            project_id=project_id,
            stages={"scope"},
            session=session,
            workspace_id=workspace_id,
        )

        from backend.api.modules.optimistic_lock.public import snapshot_service
        await snapshot_service.supersede_tasks_on_node_update(session, "scope", scope)

        return serialize_scope(scope)

    async def set_kano_status(
        self,
        project_id: int,
        status: str,
        session,
        workspace_id: int,
    ) -> dict:
        from backend.database.model import BranchWorkspaceModel, ProjectModel


        # Verify project exists
        project_res = await session.execute(select(ProjectModel).where(ProjectModel.id == project_id))
        project = project_res.scalar_one_or_none()
        if project is None:
            raise ValueError("project_not_found")

        ws_res = await session.execute(select(BranchWorkspaceModel).where(BranchWorkspaceModel.id == workspace_id))
        ws = ws_res.scalar_one_or_none()
        if ws is not None:
            ws.kano_status = status

        if status == "missing":
            # Kano 重置清空生成分析的字段，但保留人工决定的状态与理由；
            # 这仍是普通模型写入，必须经过共同执行链而不是直接改 ORM。
            from backend.api.modules.requirements_core.application.operations import (
                apply_requirement_operations,
            )

            scope_rows = (
                await session.execute(
                    select(ScopeModel, FeatureModel.logical_uuid)
                    .join(FeatureModel, ScopeModel.feature_id == FeatureModel.id)
                    .where(
                        FeatureModel.project_id == project_id,
                        FeatureModel.workspace_id == workspace_id,
                    )
                )
            ).all()
            operations = []
            for scope, feature_logical_uuid in scope_rows:
                has_generated_kano_result = any(
                    (
                        scope.positive_summary,
                        scope.negative_summary,
                        scope.positive_picture,
                        scope.negative_picture,
                        scope.kano_category,
                        scope.kano_category_name,
                    )
                )
                if not has_generated_kano_result:
                    continue
                operations.append({
                    "op": "update",
                    "kind": "scope",
                    "ref": {
                        "kind": "feature",
                        "logical_uuid": feature_logical_uuid,
                    },
                    "fields": {
                        "status": scope.status,
                        "reason": scope.reason or "",
                        "positive_summary": "",
                        "negative_summary": "",
                        "positive_picture_base64": "",
                        "negative_picture_base64": "",
                        "kano_category": "",
                        "kano_category_name": "",
                    },
                })
            if operations:
                await apply_requirement_operations(
                    session,
                    project_id=project_id,
                    workspace_id=workspace_id,
                    operations=operations,
                )

        await session.flush()

        # Audit Log
        await audit_service.record(
            session=session,
            project_id=project_id,
            action_type="set_kano_status",
            summary=f"更新项目 Kano 分析状态为: {status}",
            target_type="project",
            target_id=project_id,
            diff={"kano_status": status},
            payload={"kano_status": status},
        )

        await get_notifier().mark_stale(
            project_id=project_id,
            stages={"scope"},
            session=session,
            workspace_id=workspace_id,
        )

        return {
            "project_id": project_id,
            "kano_status": status,
            "message": "kano_status_updated",
        }
