from datetime import UTC, datetime
import logging

from sqlalchemy import select
from sqlalchemy.orm import selectinload

# Phase 1: generation choice 依赖
from backend.api.modules.decision_workflow.candidate_generation.application.generation_choice_service import (
    get_adapter,
    get_generation_choice_applier,
)
from backend.api.modules.decision_workflow.choice_group.application.contracts import (
    AcceptChoiceCommand,
    ChoiceActionResult,
    ChoiceGroupResult,
    ChoiceResult,
    DiscardChoiceGroupCommand,
    RejectChoiceCommand,
)
from backend.api.modules.decision_workflow.choice_group.schemas import (
    ChoiceGroupResponse,
    ChoiceResponse,
)
from backend.application.errors import ApplicationError
from backend.application.graph_patch import get_graph_patch_applier
from backend.application.requirement_candidates import (
    OPERATIONS_APPLY_MODE,
    accept_operations_candidate,
)
from backend.application.operations import record_operation_result
from backend.core.issue_resolution.ai.base_ai_solver import RepairProposal
from backend.core.logging import get_logger, log_event
from backend.core.logging.events import CHOICE_GROUP_RESOLVED, FLOW_REFINEMENT_REJECTED
from backend.core.notifier import get_notifier
from backend.core.observability import emit_how_lifecycle_event
from backend.database.model import AuditLogModel, ChoiceGroupModel, ChoiceModel

logger = get_logger(__name__)


def _choice_error(error: ValueError, *, status_map: dict[str, int] | None = None) -> ApplicationError:
    code = str(error)
    status_code = (status_map or {}).get(code, 400)
    return ApplicationError(code, status_code)

_NODE_INVALIDATION = {
    "actor": (
        {"what"},
        {"ACTOR", "SCENARIO", "ACCEPTANCE_CRITERION"},
    ),
    "feature": (
        {"what", "how", "scope"},
        {"FEATURE", "SCENARIO", "ACCEPTANCE_CRITERION", "FLOW"},
    ),
    "scenario": (
        {"what"},
        {"SCENARIO", "ACCEPTANCE_CRITERION"},
    ),
    "acceptance_criterion": (
        {"what"},
        {"ACCEPTANCE_CRITERION"},
    ),
    "business_object": ({"how", "scope"}, {"FLOW"}),
    "flow": ({"how"}, {"FLOW"}),
    "flow_step": ({"how"}, {"FLOW"}),
    "scope": ({"scope"}, {"SCOPE"}),
}

_LINK_INVALIDATION = {
    "feature_actor_relation": (
        {"what", "how", "scope"},
        {"FEATURE", "SCENARIO", "ACCEPTANCE_CRITERION", "FLOW"},
    ),
    "feature_actor": (
        {"what", "how", "scope"},
        {"FEATURE", "SCENARIO", "ACCEPTANCE_CRITERION", "FLOW"},
    ),
    "flow_feature_relation": ({"how"}, {"FLOW"}),
    "flow_feature": ({"how"}, {"FLOW"}),
}


class ChoiceService:
    def __init__(self):
        self.patch_engine = None

    async def create_choice_group(
        self,
        project_id: int,
        source_type: str | None,
        source_id: str | None,
        issue_code: str | None,
        issue_id: str | None,
        stage: str | None,
        target: dict | None,
        context_hash: str | None,
        candidates: list[RepairProposal],
        session,
        workspace_id: int,
    ) -> dict:
        """Create a ChoiceGroup from AI solver candidates (issue repair path)."""
        if not candidates:
            raise ValueError("empty_candidates")
        valid = [c for c in candidates if c.patch and c.title]
        if len(valid) < 2:
            raise ValueError("insufficient_valid_candidates")

        group = ChoiceGroupModel(
            project_id=project_id,
            workspace_id=workspace_id,
            status="open",
            selection_mode="single",
            source_type=source_type,
            source_id=source_id,
            issue_code=issue_code,
            issue_id=issue_id,
            stage=stage,
            target=target if target else None,
            context_hash=context_hash,
        )
        session.add(group)
        await session.flush()

        created_choices = await self._create_repair_choices(
            valid,
            group_id=group.id,
            workspace_id=workspace_id,
            project_id=project_id,
            issue_code=issue_code,
            session=session,
        )
        await session.flush()

        from backend.database.model import ProjectModel
        proj_stmt = select(ProjectModel.public_id).where(ProjectModel.id == project_id)
        project_public_id = (await session.execute(proj_stmt)).scalar_one()
        return self._build_repair_choice_group_response(
            group,
            created_choices,
            project_public_id=project_public_id,
        )

    @staticmethod
    async def _create_repair_choices(
        candidates,
        *,
        group_id: int,
        workspace_id: int,
        project_id: int,
        issue_code: str | None,
        session,
    ) -> list[ChoiceModel]:
        created_choices = []
        for candidate in candidates:
            choice = ChoiceModel(
                choice_group_id=group_id,
                workspace_id=workspace_id,
                title=candidate.title,
                rationale=candidate.rationale,
                status="candidate",
                patch=candidate.patch,
                apply_mode="patch",
            )
            from backend.core.issue_resolution.impact_preview import build_impact_preview
            try:
                preview = await build_impact_preview(
                    candidate.patch,
                    project_id,
                    issue_code or "",
                    session,
                )
                choice.impact_preview = preview
            except Exception:
                pass
            session.add(choice)
            created_choices.append(choice)
        return created_choices

    @staticmethod
    def _build_repair_choice_group_response(
        group: ChoiceGroupModel,
        choices: list[ChoiceModel],
        *,
        project_public_id: str,
    ) -> dict:
        return {
            "id": group.id,
            "project_id": project_public_id,
            "status": group.status,
            "selection_mode": group.selection_mode,
            "source_type": group.source_type,
            "source_id": group.source_id,
            "issue_code": group.issue_code,
            "issue_id": group.issue_id,
            "stage": group.stage,
            "target": group.target,
            "context_hash": group.context_hash,
            "choices": [
                {
                    "id": choice.id,
                    "title": choice.title,
                    "rationale": choice.rationale,
                    "status": choice.status,
                    "patch": choice.patch,
                }
                for choice in choices
            ],
        }

    async def list_choice_groups(
        self,
        project_id: int,
        status: str | None,
        session,
        workspace_id: int,
    ) -> list[ChoiceGroupResponse]:
        """List choice groups in a project workspace, optionally filtered by status."""
        query = (
            select(ChoiceGroupModel)
            .where(ChoiceGroupModel.project_id == project_id)
            .options(
                selectinload(ChoiceGroupModel.choices),
                selectinload(ChoiceGroupModel.project)
            )
        )
        query = query.where(ChoiceGroupModel.workspace_id == workspace_id)
        if status:
            query = query.where(ChoiceGroupModel.status == status)

        res = await session.execute(query)
        groups = res.scalars().all()

        return [self._to_response(group) for group in groups]

    async def get_choice_group(
        self,
        project_id: int,
        group_id: int,
        session,
        workspace_id: int,
    ) -> ChoiceGroupResponse:
        """读取单个候选组：Web 与应用看到同一份候选内容。"""
        res = await session.execute(
            select(ChoiceGroupModel)
            .where(
                ChoiceGroupModel.id == group_id,
                ChoiceGroupModel.project_id == project_id,
                ChoiceGroupModel.workspace_id == workspace_id,
            )
            .options(
                selectinload(ChoiceGroupModel.choices),
                selectinload(ChoiceGroupModel.project),
            )
        )
        group = res.scalar_one_or_none()
        if group is None:
            raise ApplicationError(
                "choice_group_not_found",
                404,
                detail={"code": "choice_group_not_found"},
            )
        return self._to_response(group)

    @staticmethod
    def _to_response(group: ChoiceGroupModel) -> ChoiceGroupResponse:
        return ChoiceGroupResponse(
                id=group.id,
                project_id=group.project.public_id,
                slot_id=group.slot_id,
                status=group.status,
                selection_mode=group.selection_mode,
                source_type=group.source_type,
                source_id=group.source_id,
                issue_code=group.issue_code,
                issue_id=group.issue_id,
                stage=group.stage,
                target=group.target,
                context_hash=group.context_hash,
                # Phase 1: 扩展字段
                generation_type=group.generation_type,
                origin_endpoint=group.origin_endpoint,
                candidate_count=group.candidate_count,
                success_count=group.success_count,
                failure_count=group.failure_count,
                status_detail=group.status_detail,
                choices=[
                    ChoiceResponse(
                        id=c.id,
                        choice_group_id=c.choice_group_id,
                        title=c.title,
                        rationale=c.rationale,
                        status=c.status,
                        patch=c.patch,
                        impact_preview=c.impact_preview,
                        # Phase 1: 扩展字段
                        payload=c.payload,
                        draft_type=c.draft_type,
                        apply_mode=c.apply_mode or "patch",
                        preview=c.preview,
                        score=c.score,
                        error=c.error,
                        created_at=c.created_at,
                        updated_at=c.updated_at,
                    )
                    for c in group.choices
                ],
            created_at=group.created_at,
            updated_at=group.updated_at,
        )

    async def accept_choice(
        self,
        command: AcceptChoiceCommand,
        session,
    ) -> ChoiceActionResult:
        """
        Accepts a choice. Dispatches based on choice.apply_mode:
        - "patch": apply GraphPatch (existing issue repair behavior)
        - "draft_payload": apply via GenerationChoiceApplier (new generation path)
        Stale check runs before draft_payload acceptance unless force=True.
        """
        try:
            choice, group = await self._load_choice_for_acceptance(
                command.project_id,
                command.choice_id,
                session,
                workspace_id=command.workspace_id,
            )
            if choice.apply_mode == "patch":
                result = await self._accept_patch_mode_choice(
                    choice,
                    group,
                    project_id=command.project_id,
                    choice_id=command.choice_id,
                    session=session,
                    workspace_id=command.workspace_id,
                )
            elif choice.apply_mode == OPERATIONS_APPLY_MODE:
                result = ChoiceActionResult(
                    **await accept_operations_candidate(
                        session,
                        project_id=command.project_id,
                        workspace_id=command.workspace_id,
                        choice_id=command.choice_id,
                        accepted_by_user_id=command.accepted_by_user_id,
                    )
                )
            elif choice.apply_mode == "draft_payload":
                result = await self._accept_draft_payload_choice(
                    choice,
                    group,
                    project_id=command.project_id,
                    choice_id=command.choice_id,
                    session=session,
                    force=command.force,
                    workspace_id=command.workspace_id,
                    expected_workspace_version=command.expected_workspace_version,
                )
            else:
                raise ValueError(f"unsupported_choice_apply_mode: {choice.apply_mode}")
        except ValueError as error:
            raise _choice_error(
                error,
                status_map={
                    "choice_not_found": 404,
                    "choice_group_already_resolved": 409,
                },
            ) from error

        log_event(
            logger,
            logging.INFO,
            "domain",
            CHOICE_GROUP_RESOLVED,
            "Choice group resolved",
            project_id=command.project_id,
            choice_group_id=group.id,
            status="resolved",
        )
        # 非 HTTP 入口也要写入对外结果：另一入口同键重放得到同一份公开正文。
        record_operation_result(session, result)
        return result

    async def resolve_choice_target(
        self,
        project_id: int,
        choice_id: int,
        session,
        workspace_id: int,
    ):
        """确认候选存在且属于项目/工作区；供需要外部配置前的入口校验复用。

        返回候选行本身：入口据此判断本次采纳是否需要打开工作台模型上下文。
        """
        try:
            choice, _group = await self._load_scoped_choice(
                project_id, choice_id, session, workspace_id
            )
        except ValueError as error:
            raise _choice_error(error, status_map={"choice_not_found": 404}) from error
        return choice

    @staticmethod
    async def _load_scoped_choice(project_id, choice_id, session, workspace_id: int):
        choice_res = await session.execute(
            select(ChoiceModel)
            .where(ChoiceModel.id == choice_id)
            .options(selectinload(ChoiceModel.choice_group))
        )
        choice = choice_res.scalar_one_or_none()
        if not choice:
            raise ValueError("choice_not_found")

        group = choice.choice_group
        if not group or group.project_id != project_id or (
            group.workspace_id != workspace_id
        ):
            raise ValueError("choice_not_found")
        return choice, group

    @staticmethod
    async def _load_choice_for_acceptance(project_id, choice_id, session, workspace_id: int):
        choice, group = await ChoiceService._load_scoped_choice(
            project_id, choice_id, session, workspace_id
        )
        if group.status == "resolved":
            raise ValueError("choice_group_already_resolved")
        return choice, group

    async def _accept_patch_mode_choice(
        self,
        choice,
        group,
        *,
        project_id: int,
        choice_id: int,
        session,
        workspace_id: int,
    ) -> ChoiceActionResult:
        result = await self._accept_patch_choice(
            choice,
            group,
            project_id,
            session,
            workspace_id=workspace_id,
        )
        return ChoiceActionResult(
            message=_accept_message(result),
            choice_id=choice_id,
            status="accepted",
            resolved_issue_ids=result.get("resolved_issue_ids", []),
            remaining_issue_ids=result.get("remaining_issue_ids", []),
            new_issue_ids=result.get("new_issue_ids", []),
            partially_resolved=result.get("partially_resolved", False),
            is_stale=False,
            apply_behavior="merge",
            apply_behavior_description="应用补丁到当前项目状态",
        )

    async def _accept_draft_payload_choice(
        self,
        choice,
        group,
        *,
        project_id: int,
        choice_id: int,
        session,
        force: bool,
        workspace_id: int,
        expected_workspace_version: str | int | None = None,
    ) -> ChoiceActionResult:
        stale_response = await self._check_generation_choice_staleness(
            choice,
            group,
            project_id=project_id,
            choice_id=choice_id,
            session=session,
            force=force,
        )
        if stale_response:
            return stale_response

        if choice.status == "failed" or not isinstance(choice.payload, dict):
            raise ValueError(
                f"cannot_accept_failed_choice: choice {choice.id} status is {choice.status}"
            )

        applier = get_generation_choice_applier()
        draft_type = choice.draft_type or group.generation_type or ""
        try:
            await applier.apply(
                draft_type,
                choice.payload,
                session,
                project_id=project_id,
                workspace_id=workspace_id,
                expected_workspace_version=expected_workspace_version,
            )
        except ApplicationError:
            # 修订/权限前置由共享协议给出，必须保持 428/409 原样，不能降级为应用失败。
            raise
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(f"choice_apply_failed: {exc}") from exc

        choice.status = "accepted"
        await self._reject_siblings(choice, group, session)
        await self._delete_linked_perception_slot(group, session)
        group.status = "resolved"
        self._record_generation_choice_acceptance(
            choice,
            group,
            project_id=project_id,
            choice_id=choice_id,
            draft_type=draft_type,
            session=session,
        )
        await session.flush()
        adapter_info = _get_apply_behavior(draft_type, choice)
        return ChoiceActionResult(
            message="choice_accepted",
            choice_id=choice_id,
            status="accepted",
            is_stale=False,
            apply_behavior=adapter_info["behavior"],
            apply_behavior_description=adapter_info["description"],
        )

    @staticmethod
    async def _check_generation_choice_staleness(
        choice,
        group,
        *,
        project_id: int,
        choice_id: int,
        session,
        force: bool,
    ) -> ChoiceActionResult | None:
        if not group.generation_type:
            return None
        # P3 contract: for "flow" and "rule", force=True cannot bypass stale validation
        if force and group.generation_type not in ("flow", "rule"):
            return None
        adapter = get_adapter(group.generation_type)
        is_stale, stale_reason = await adapter.is_context_stale(choice, session)
        if not is_stale:
            return None

        group.status = "stale"
        group.status_detail = {
            **(group.status_detail or {}),
            "stale_reason": stale_reason,
            "stale_at": str(datetime.now(UTC)),
        }
        session.add(AuditLogModel(
            project_id=project_id,
            action_type="generation_choice_group_stale",
            summary=f"候选过期: {stale_reason}",
            target_type="choice",
            target_id=str(choice_id),
            payload={
                "generation_type": group.generation_type,
                "choice_id": choice_id,
                "stale_reason": stale_reason,
            },
        ))
        await session.flush()
        return ChoiceActionResult(
            message="choice_context_stale",
            choice_id=choice_id,
            status="candidate",
            is_stale=True,
            stale_reason=stale_reason,
        )

    @staticmethod
    def _record_generation_choice_acceptance(
        choice,
        group,
        *,
        project_id: int,
        choice_id: int,
        draft_type: str,
        session,
    ) -> None:
        session.add(AuditLogModel(
            project_id=project_id,
            action_type="generation_choice_accepted",
            summary=f"接受 {draft_type} 候选: {choice.title}",
            target_type="choice",
            target_id=str(choice_id),
            payload={
                "draft_type": draft_type,
                "choice_id": choice_id,
                "generation_type": group.generation_type,
                "candidate_count": group.candidate_count,
                "success_count": group.success_count,
                "context_hash": group.context_hash,
            },
        ))

    async def _accept_patch_choice(
        self,
        choice,
        group,
        project_id,
        session,
        workspace_id: int,
    ) -> dict:
        """Apply a patch-type choice (existing issue repair logic)."""
        applier = self.patch_engine or get_graph_patch_applier()
        await applier.apply_patch(
            project_id, choice.patch, session, workspace_id=workspace_id
        )
        choice.status = "accepted"
        await self._reject_siblings(choice, group, session)
        group.status = "resolved"

        await self._delete_linked_perception_slot(group, session)
        stages, kinds = self._collect_patch_invalidation(choice.patch)
        if stages:
            await get_notifier().mark_stale(
                project_id=project_id,
                stages=stages,
                perception_kinds=kinds or None,
                session=session,
                workspace_id=workspace_id,
            )

        issue_diff = await self._verify_patch_choice_resolution(
            group,
            project_id,
            session,
            workspace_id=workspace_id,
        )
        self._record_choice_acceptance_audit(
            choice,
            group,
            project_id,
            issue_diff,
            session,
        )
        await session.flush()
        return issue_diff

    @staticmethod
    async def _delete_linked_perception_slot(group, session) -> None:
        if group.slot_id is None:
            return
        from backend.database.model import PerceptionSlotModel

        slot_res = await session.execute(
            select(PerceptionSlotModel).where(PerceptionSlotModel.id == group.slot_id)
        )
        slot = slot_res.scalar_one_or_none()
        if slot:
            await session.delete(slot)
        group.slot_id = None

    @staticmethod
    def _collect_patch_invalidation(patch: dict) -> tuple[set, set]:
        stages = set()
        kinds = set()
        for op in ["addNodes", "updateNodes", "deleteNodes"]:
            for node in patch.get(op, []):
                invalidation = _NODE_INVALIDATION.get(node.get("kind"))
                if invalidation:
                    stages.update(invalidation[0])
                    kinds.update(invalidation[1])

        for link in patch.get("addLinks", []):
            link_type = link.get("type") or link.get("relationType") or link.get("relation_type")
            invalidation = _LINK_INVALIDATION.get(link_type)
            if invalidation:
                stages.update(invalidation[0])
                kinds.update(invalidation[1])
        return stages, kinds

    @staticmethod
    async def _verify_patch_choice_resolution(group, project_id, session, workspace_id: int) -> dict:
        resolved_ids, remaining_ids, new_ids = [], [], []
        is_partial = False
        if group.source_type == "issue_repair" and group.stage and group.issue_id and group.issue_code:
            from backend.core.detectors import HowIssueDetector, ScopeIssueDetector, WhatIssueDetector
            from backend.core.issue_resolution.resolution_verifier import (
                verify_issue_resolved,
            )
            from backend.schemas import IssueStage
            _det_map = {
                IssueStage.WHAT.value: WhatIssueDetector(),
                IssueStage.HOW.value: HowIssueDetector(),
                IssueStage.SCOPE.value: ScopeIssueDetector(),
            }
            _det = _det_map.get(group.stage)
            before_ids = set()
            if _det:
                before = await _det.detect(
                    project_id=project_id,
                    session=session,
                    workspace_id=workspace_id,
                )
                before_ids = {i.issueId for i in before}
            try:
                resolved_ids, remaining_ids = await verify_issue_resolved(
                    project_id=project_id,
                    issue_code=group.issue_code,
                    issue_id=group.issue_id,
                    stage=group.stage,
                    session=session,
                    workspace_id=workspace_id,
                )
            except Exception:
                pass
            if _det:
                after = await _det.detect(
                    project_id=project_id,
                    session=session,
                    workspace_id=workspace_id,
                )
                after_ids = {i.issueId for i in after}
                new_ids = list(after_ids - before_ids)
                target_remaining = [
                    i.issueId for i in after
                    if i.issueId in (before_ids & after_ids) and i.code == group.issue_code
                ]
                is_partial = len(resolved_ids) > 0 and len(target_remaining) > 0

        return {
            "resolved_issue_ids": resolved_ids,
            "remaining_issue_ids": remaining_ids,
            "new_issue_ids": new_ids,
            "partially_resolved": is_partial,
        }

    @staticmethod
    def _record_choice_acceptance_audit(
        choice,
        group,
        project_id,
        issue_diff,
        session,
    ) -> None:
        session.add(AuditLogModel(
            project_id=project_id,
            action_type="accept_choice",
            summary=f"接受选项: {choice.title}",
            target_type="choice",
            target_id=str(choice.id),
            payload={
                "issue_code": group.issue_code,
                "resolution_type": "choice",
                "choice_id": str(choice.id),
                "solver_name": choice.title,
                "context_hash": group.context_hash,
                "resolved_issue_ids": issue_diff["resolved_issue_ids"],
                "new_issue_ids": issue_diff["new_issue_ids"],
                "partially_resolved": issue_diff["partially_resolved"],
            },
        ))

    async def _reject_siblings(self, accepted_choice, group, session):
        """Mark all other choices in the group as rejected."""
        all_choices_res = await session.execute(
            select(ChoiceModel).where(
                ChoiceModel.choice_group_id == group.id,
                ChoiceModel.id != accepted_choice.id,
            )
        )
        for c in all_choices_res.scalars().all():
            c.status = "rejected"

    async def reject_choice(
        self,
        command: RejectChoiceCommand,
        session,
    ) -> ChoiceActionResult:
        """Marks a choice as rejected."""
        try:
            choice_res = await session.execute(
                select(ChoiceModel)
                .where(ChoiceModel.id == command.choice_id)
                .options(selectinload(ChoiceModel.choice_group))
            )
            choice = choice_res.scalar_one_or_none()
            if not choice:
                raise ValueError("choice_not_found")

            group = choice.choice_group
            if (
                not group
                or group.project_id != command.project_id
                or group.workspace_id != command.workspace_id
            ):
                raise ValueError("choice_not_found")

            choice.status = "rejected"

            # Phase 6: audit log with generation type if applicable
            gen_type = group.generation_type if group else None
            if gen_type == "flow_refinement":
                payload = choice.payload or {}
                emit_how_lifecycle_event(
                    FLOW_REFINEMENT_REJECTED,
                    capability="flow_refinement",
                    project_id=command.project_id,
                    workspace_id=group.workspace_id,
                    flow_logical_uuid=payload.get("target_flow_logical_uuid"),
                    correlation_id=payload.get("context_hash"),
                )
            action = "generation_choice_rejected" if gen_type else "reject_choice"
            session.add(AuditLogModel(
                project_id=command.project_id,
                action_type=action,
                summary=f"拒绝候选: {choice.title}",
                target_type="choice",
                target_id=str(command.choice_id),
                payload={"generation_type": gen_type} if gen_type else {},
            ))

            await session.flush()
        except ValueError as error:
            raise _choice_error(
                error,
                status_map={
                    "choice_not_found": 404,
                },
            ) from error

        return ChoiceActionResult(
            message="choice_rejected",
            choice_id=command.choice_id,
            status="rejected",
        )

    async def discard_choice_group(
        self,
        command: DiscardChoiceGroupCommand,
        session,
    ) -> ChoiceGroupResult:
        """
        Phase 1: 丢弃整个 choice group。
        只允许丢弃 open/stale/failed 的 group。丢弃后不写入真实模型。
        diskard 的 group 不再可操作。
        """
        try:
            res = await session.execute(
                select(ChoiceGroupModel)
                .where(
                    ChoiceGroupModel.id == command.group_id,
                    ChoiceGroupModel.project_id == command.project_id,
                    ChoiceGroupModel.workspace_id == command.workspace_id,
                )
                .options(
                    selectinload(ChoiceGroupModel.choices),
                    selectinload(ChoiceGroupModel.project)
                )
            )
            group = res.scalar_one_or_none()
            if not group:
                raise ValueError("choice_group_not_found")

            if group.status == "resolved":
                raise ValueError("resolved_group_cannot_be_discarded")

            group.status = "discarded"
            for choice in group.choices:
                choice.status = "discarded"
            self._record_choice_group_discarded(
                group,
                project_id=command.project_id,
                group_id=command.group_id,
                session=session,
            )

            await session.flush()
        except ValueError as error:
            raise _choice_error(
                error,
                status_map={
                    "choice_group_not_found": 404,
                    "resolved_group_cannot_be_discarded": 409,
                },
            ) from error

        return self._build_choice_group_result(group)

    @staticmethod
    def _record_choice_group_discarded(
        group: ChoiceGroupModel,
        *,
        project_id: int,
        group_id: int,
        session,
    ) -> None:
        is_generation = group.generation_type is not None
        session.add(AuditLogModel(
            project_id=project_id,
            action_type=(
                "generation_choice_group_discarded"
                if is_generation
                else "discard_choice_group"
            ),
            summary=(
                f"丢弃{'生成' if is_generation else '修复'}候选组: "
                f"{group.generation_type or group.source_type or group.issue_code or ''} "
                f"(id={group_id})"
            ),
            target_type="choice_group",
            target_id=str(group_id),
            payload={
                "generation_type": group.generation_type,
                "source_type": group.source_type,
                "candidate_count": group.candidate_count,
                "success_count": group.success_count,
            },
        ))

    @staticmethod
    def _build_choice_group_result(
        group: ChoiceGroupModel,
    ) -> ChoiceGroupResult:
        return ChoiceGroupResult(
            id=group.id,
            project_id=group.project.public_id,
            slot_id=group.slot_id,
            status=group.status,
            selection_mode=group.selection_mode,
            source_type=group.source_type,
            source_id=group.source_id,
            issue_code=group.issue_code,
            issue_id=group.issue_id,
            stage=group.stage,
            target=group.target,
            context_hash=group.context_hash,
            generation_type=group.generation_type,
            origin_endpoint=group.origin_endpoint,
            candidate_count=group.candidate_count,
            success_count=group.success_count,
            failure_count=group.failure_count,
            status_detail=group.status_detail,
            choices=[
                ChoiceResult(
                    id=choice.id,
                    choice_group_id=choice.choice_group_id,
                    title=choice.title,
                    rationale=choice.rationale,
                    status=choice.status,
                    patch=choice.patch,
                    impact_preview=choice.impact_preview,
                    payload=choice.payload,
                    draft_type=choice.draft_type,
                    apply_mode=choice.apply_mode or "patch",
                    preview=choice.preview,
                    score=choice.score,
                    error=choice.error,
                    created_at=choice.created_at,
                    updated_at=choice.updated_at,
                )
                for choice in group.choices
            ],
            created_at=group.created_at,
            updated_at=group.updated_at,
        )


# ── 内部辅助函数 ──

def _accept_message(result: dict) -> str:
    if result.get("partially_resolved"):
        return "choice_accepted_partially"
    return "choice_accepted"


def _get_apply_behavior(draft_type: str, choice: ChoiceModel) -> dict:
    if draft_type in {"scenario", "acceptance_criteria", "flow"}:
        return {
            "behavior": "overwrite",
            "description": "采纳该方案会替换对应的现有 AI 生成内容",
        }
    """从 choice 数据中提取采纳行为说明。暂用 draft_type 给出默认值。"""
    behaviors = {
        "actor": ("overwrite", "此方案将替换项目当前参与者列表"),
        "scenario": ("append", "此方案将新增场景到现有列表"),
        "feature": ("overwrite", "此方案将替换项目的完整功能树"),
        "acceptance_criteria": ("append", "此方案将新增验收标准到现有列表"),
        "flow": ("append", "此方案将新增流程到现有列表"),
        "scope": ("overwrite", "此方案将替换当前范围决策"),
        "project_creation": ("overwrite", "此方案将把项目草稿写入当前项目"),
    }
    return {
        "behavior": behaviors.get(draft_type, ("append", ""))[0],
        "description": behaviors.get(draft_type, ("", ""))[1],
    }
