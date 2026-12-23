"""节点直接确认的应用能力。

直接确认只更新 node_status、写审计并按既有规则冲销 open 任务；不创建 CollaborationTask。
事务由调用方通过 ApplicationExecutor 持有，本服务只 flush。
"""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import BaseModel
from sqlalchemy import select

from backend.application.errors import ApplicationError
from backend.core.actor_context import ActorContext
from backend.database.model import (
    ActorModel,
    BusinessObjectAttributeModel,
    BusinessObjectModel,
    FeatureModel,
    FlowModel,
    FlowStepModel,
    ScenarioAcceptanceCriterionModel,
    ScenarioModel,
    ScopeModel,
)
from backend.services.audit_service import AuditService

audit_service = AuditService()

_CONFIRMATION_STATUS_LABEL = {
    "ai_assumption": "AI 假设",
    "needs_confirmation": "待确认",
    "confirmed": "已确认",
}

NODE_KIND_MODEL_MAP = {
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

_NODE_KIND_LABEL = {
    "actor": "角色",
    "feature": "功能",
    "scope": "范围",
    "scenario": "场景",
    "acceptance_criterion": "验收标准",
    "business_object": "业务对象",
    "business_object_attribute": "业务对象属性",
    "flow": "流程",
    "flow_step": "流程步骤",
}


class UpdateNodeStatusCommand(BaseModel):
    node_kind: str
    node_id: int
    confirmation_status: str


class BatchUpdateNodeStatusCommand(BaseModel):
    nodes: list[UpdateNodeStatusCommand]
    confirmation_status: str


class NodeStatusConfirmationService:
    async def update_node_status(
        self,
        project_id: int,
        command: UpdateNodeStatusCommand,
        actor: ActorContext,
        session,
        workspace_id: int,
    ) -> dict:
        model_class = self._resolve_model(command.node_kind)
        result = await self._apply_status_update(
            model_class,
            project_id,
            command.node_id,
            command.confirmation_status,
            session,
            workspace_id=workspace_id,
        )
        if result is None:
            raise ApplicationError(
                "node_not_found",
                404,
                detail=f"{command.node_kind}(id={command.node_id}) not found",
            )

        decision_task = None
        if not result.get("skipped"):
            decision_task = await self._record_confirmation_decision(
                session,
                project_id=project_id,
                workspace_id=workspace_id,
                node_kind=command.node_kind,
                node=result["node"],
                new_status=command.confirmation_status,
                actor=actor,
            )
            await self._write_audit_log(
                project_id,
                command.node_kind,
                command.node_id,
                result["old_status"],
                result["new_status"],
                actor,
                session,
            )

        await session.flush()
        return {
            "success": True,
            "confirmation_status": command.confirmation_status,
            "decision_task_id": decision_task.id if decision_task else None,
            "decision_task_ref": (
                decision_task.stable_public_ref if decision_task else None
            ),
        }

    async def batch_update_node_status(
        self,
        project_id: int,
        command: BatchUpdateNodeStatusCommand,
        actor: ActorContext,
        session,
        workspace_id: int,
    ) -> dict:
        # 先全量解析并校验所有目标；任一非法目标都不得留下部分状态或决定记录。
        validated = []
        for node_command in command.nodes:
            model_class = NODE_KIND_MODEL_MAP.get(node_command.node_kind)
            if not model_class:
                raise ApplicationError(
                    "batch_node_status_invalid",
                    400,
                    detail={
                        "code": "batch_node_status_invalid",
                        "node_kind": node_command.node_kind,
                        "node_id": node_command.node_id,
                        "reason": "unknown_node_kind",
                    },
                )
            node = await self._load_status_node(
                model_class,
                project_id,
                node_command.node_id,
                session,
                workspace_id=workspace_id,
            )
            if node is None:
                raise ApplicationError(
                    "batch_node_status_invalid",
                    400,
                    detail={
                        "code": "batch_node_status_invalid",
                        "node_kind": node_command.node_kind,
                        "node_id": node_command.node_id,
                        "reason": "not_found",
                    },
                )
            validated.append((node_command, node))

        results = []
        for node_command, node in validated:
            old_status = node.confirmation_status
            new_status = command.confirmation_status
            if old_status == new_status:
                results.append(
                    {
                        "node_kind": node_command.node_kind,
                        "node_id": node_command.node_id,
                        "status": "skipped",
                    }
                )
                continue
            node.confirmation_status = new_status
            await self._record_confirmation_decision(
                session,
                project_id=project_id,
                workspace_id=workspace_id,
                node_kind=node_command.node_kind,
                node=node,
                new_status=new_status,
                actor=actor,
            )
            await self._write_audit_log(
                project_id,
                node_command.node_kind,
                node_command.node_id,
                old_status,
                new_status,
                actor,
                session,
            )
            results.append(
                {
                    "node_kind": node_command.node_kind,
                    "node_id": node_command.node_id,
                    "status": "updated",
                }
            )

        await session.flush()
        return {
            "success": True,
            "updated_count": len(results),
            "results": results,
            "errors": [],
        }

    @staticmethod
    async def _record_confirmation_decision(
        session,
        *,
        project_id: int,
        workspace_id: int,
        node_kind: str,
        node,
        new_status: str,
        actor: ActorContext,
    ):
        from backend.application.confirmation_gateway import (
            mark_needs_confirmation_and_invalidate,
            record_direct_confirmation,
        )

        if new_status == "confirmed":
            return await record_direct_confirmation(
                session,
                project_id=project_id,
                workspace_id=workspace_id,
                kind=node_kind,
                node=node,
                actor_id=actor.user_id,
            )
        await mark_needs_confirmation_and_invalidate(
            session,
            project_id=project_id,
            workspace_id=workspace_id,
            kind=node_kind,
            node=node,
            actor_id=actor.user_id,
            reason="status_changed",
        )
        return None

    @staticmethod
    def _resolve_model(node_kind: str):
        model_class = NODE_KIND_MODEL_MAP.get(node_kind)
        if not model_class:
            raise ApplicationError(
                "unknown_node_kind",
                400,
                detail=f"Unknown node_kind: {node_kind}",
            )
        return model_class

    @staticmethod
    async def _load_status_node(
        model_class,
        project_id: int,
        node_id: int,
        session,
        workspace_id: int,
    ):
        if model_class is ScopeModel:
            stmt = (
                select(ScopeModel)
                .join(FeatureModel, ScopeModel.feature_id == FeatureModel.id)
                .where(
                    FeatureModel.project_id == project_id,
                    ScopeModel.id == node_id,
                    FeatureModel.workspace_id == workspace_id,
                )
            )
        elif model_class is ScenarioAcceptanceCriterionModel:
            stmt = (
                select(ScenarioAcceptanceCriterionModel)
                .join(ScenarioModel, ScenarioAcceptanceCriterionModel.scenario_id == ScenarioModel.id)
                .where(
                    ScenarioModel.project_id == project_id,
                    ScenarioAcceptanceCriterionModel.id == node_id,
                    ScenarioModel.workspace_id == workspace_id,
                )
            )
        elif model_class is BusinessObjectAttributeModel:
            stmt = (
                select(BusinessObjectAttributeModel)
                .join(
                    BusinessObjectModel,
                    BusinessObjectAttributeModel.business_object_id == BusinessObjectModel.id,
                )
                .where(
                    BusinessObjectModel.project_id == project_id,
                    BusinessObjectAttributeModel.id == node_id,
                    BusinessObjectModel.workspace_id == workspace_id,
                )
            )
        elif model_class is FlowStepModel:
            stmt = (
                select(FlowStepModel)
                .join(FlowModel, FlowStepModel.flow_id == FlowModel.id)
                .where(
                    FlowModel.project_id == project_id,
                    FlowStepModel.id == node_id,
                    FlowModel.workspace_id == workspace_id,
                )
            )
        else:
            stmt = select(model_class).where(
                model_class.project_id == project_id,
                model_class.id == node_id,
                model_class.workspace_id == workspace_id,
            )
        return (await session.execute(stmt)).scalar_one_or_none()

    @staticmethod
    async def _apply_status_update(
        model_class,
        project_id: int,
        node_id: int,
        new_status: str,
        session,
        workspace_id: int,
    ) -> dict | None:
        """执行单个节点的状态更新，返回审计日志所需信息；节点不存在时返回 None。"""
        if model_class is ScopeModel:
            stmt = (
                select(ScopeModel)
                .join(FeatureModel, ScopeModel.feature_id == FeatureModel.id)
                .where(
                    FeatureModel.project_id == project_id,
                    ScopeModel.id == node_id,
                )
            )
            stmt = stmt.where(FeatureModel.workspace_id == workspace_id)
        elif model_class is ScenarioAcceptanceCriterionModel:
            stmt = (
                select(ScenarioAcceptanceCriterionModel)
                .join(ScenarioModel, ScenarioAcceptanceCriterionModel.scenario_id == ScenarioModel.id)
                .where(
                    ScenarioModel.project_id == project_id,
                    ScenarioAcceptanceCriterionModel.id == node_id,
                )
            )
            stmt = stmt.where(ScenarioModel.workspace_id == workspace_id)
        elif model_class is BusinessObjectAttributeModel:
            stmt = (
                select(BusinessObjectAttributeModel)
                .join(
                    BusinessObjectModel,
                    BusinessObjectAttributeModel.business_object_id == BusinessObjectModel.id,
                )
                .where(
                    BusinessObjectModel.project_id == project_id,
                    BusinessObjectAttributeModel.id == node_id,
                )
            )
            stmt = stmt.where(BusinessObjectModel.workspace_id == workspace_id)
        elif model_class is FlowStepModel:
            stmt = (
                select(FlowStepModel)
                .join(FlowModel, FlowStepModel.flow_id == FlowModel.id)
                .where(
                    FlowModel.project_id == project_id,
                    FlowStepModel.id == node_id,
                )
            )
            stmt = stmt.where(FlowModel.workspace_id == workspace_id)
        else:
            stmt = select(model_class).where(
                model_class.project_id == project_id,
                model_class.id == node_id,
            )
            stmt = stmt.where(model_class.workspace_id == workspace_id)
        result = await session.execute(stmt)
        obj = result.scalar_one_or_none()
        if obj is None:
            return None

        old_status = obj.confirmation_status
        if old_status == new_status:
            return {"skipped": True, "node_kind": model_class.__tablename__, "node_id": node_id}

        obj.confirmation_status = new_status
        return {
            "skipped": False,
            "node_kind": model_class.__tablename__,
            "node_id": node_id,
            "node": obj,
            "old_status": old_status,
            "new_status": new_status,
        }

    @staticmethod
    async def _write_audit_log(
        project_id: int,
        node_kind: str,
        node_id: int,
        old_status: str,
        new_status: str,
        actor: ActorContext,
        session,
    ) -> None:
        """写入状态变更审计日志。"""
        kind_label = _NODE_KIND_LABEL.get(node_kind, node_kind)
        old_label = _CONFIRMATION_STATUS_LABEL.get(old_status, old_status)
        new_label = _CONFIRMATION_STATUS_LABEL.get(new_status, new_status)

        if new_status == "confirmed":
            summary = f"直接确认{kind_label}(id={node_id}): {old_label} → {new_label}"
        else:
            summary = f"节点确认状态变更: {kind_label}(id={node_id}) {old_label} → {new_label}"

        diff = {"confirmation_status": {"before": old_status, "after": new_status}}

        await audit_service.record(
            session=session,
            project_id=project_id,
            action_type="update_confirmation_status",
            summary=summary,
            target_type=node_kind,
            target_id=node_id,
            actor=actor,
            diff=diff,
            payload={
                "old_status": old_status,
                "new_status": new_status,
                "old_label": old_label,
                "new_label": new_label,
            },
        )

