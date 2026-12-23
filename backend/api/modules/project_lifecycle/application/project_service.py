from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.api.modules.project_lifecycle.schemas.project import (
    FindingsByView,
    ProjectDetailResponse,
    ProjectListItemResponse,
    WorkspaceHydrationResponse,
)
from backend.core.detectors import (
    HowIssueDetector,
    ScopeIssueDetector,
    WhatIssueDetector,
)
from backend.core.locale import SupportedLocale
from backend.core.localized_messages import localized_message
from backend.core.prompt_resolver import get_content_locale
from backend.database.model import (
    BusinessObjectModel,
    FeatureModel,
    FlowModel,
    ProjectMemberModel,
    ProjectMemberStatus,
    ProjectModel,
    ScenarioModel,
)

from .project_detail import (
    build_project_detail_response,
    build_visible_perception_slot,
    load_project_detail_model,
    load_unresolved_export_gates,
)
from .project_markdown_sections import (
    build_feature_markdown_lines,
    build_how_markdown_lines,
)
from .stage_transition_helpers import (
    STAGES_ORDER,
    build_blocked_transition_result,
    build_stage_transition_audit,
    get_source_stage_state,
    get_stage_transition_config,
    parse_unlocked_stages,
)
from .stage_progress.activity import (
    WorkspaceContentSignals,
    load_workspace_content_signals,
    workspace_content_signals_from_loaded,
)


async def _resolve_branch_context(session, project_id: int, branch_ref: str | None = None, user_id: int | None = None):
    from backend.api.modules.version_control.public import resolve_branch_context
    return await session.run_sync(
        lambda s: resolve_branch_context(s, project_id, branch_ref, user_id)
    )


class ActivityCursorExpired(ValueError):
    """The supplied cursor is ahead of the observable workspace stream."""


class ProjectService:
    async def list_projects(self, user_id: int, session: AsyncSession) -> list[ProjectListItemResponse]:
        from sqlalchemy import func

        # Subquery to calculate member count for each project
        member_count_subquery = (
            select(func.count(ProjectMemberModel.id))
            .where(
                ProjectMemberModel.project_id == ProjectModel.id,
                ProjectMemberModel.status == ProjectMemberStatus.ACTIVE.value
            )
            .correlate(ProjectModel)
            .scalar_subquery()
        )

        stmt = (
            select(ProjectModel, ProjectMemberModel.role, member_count_subquery)
            .join(ProjectMemberModel, ProjectModel.id == ProjectMemberModel.project_id)
            .where(
                ProjectMemberModel.user_id == user_id,
                ProjectMemberModel.status == ProjectMemberStatus.ACTIVE.value
            )
            .options(
                selectinload(ProjectModel.perception_slots),
                selectinload(ProjectModel.actors),
                selectinload(ProjectModel.features).selectinload(FeatureModel.child_relations),
                selectinload(ProjectModel.features).selectinload(FeatureModel.scope),
                selectinload(ProjectModel.scenarios).selectinload(ScenarioModel.acceptance_criteria),
                selectinload(ProjectModel.business_objects).selectinload(BusinessObjectModel.attributes),
                selectinload(ProjectModel.flows).selectinload(FlowModel.steps),
            )
            .order_by(ProjectModel.updated_at.desc())
        )
        result = await session.execute(stmt)
        rows = result.all()

        from backend.database.model import BranchWorkspaceModel, RequirementBranchModel
        main_ws_res = await session.execute(
            select(
                RequirementBranchModel.project_id,
                BranchWorkspaceModel.id,
                BranchWorkspaceModel.unlocked_stages,
                BranchWorkspaceModel.kano_status,
            )
            .join(
                BranchWorkspaceModel,
                BranchWorkspaceModel.branch_id == RequirementBranchModel.id,
            )
            .where(
                RequirementBranchModel.project_id.in_([p.id for p, _, _ in rows]),
                RequirementBranchModel.name == "main",
            )
        )
        main_ws_map = {
            project_id: (ws_id, unlocked, kano_status)
            for project_id, ws_id, unlocked, kano_status in main_ws_res.all()
        }
        main_content_signals = await load_workspace_content_signals(
            session,
            {
                ws_id: (project_id, kano_status)
                for project_id, (ws_id, _unlocked, kano_status) in main_ws_map.items()
            },
        )

        response = []
        for p, role, member_count in rows:
            # 1. Sum up all nodes inside this project space to get node_count
            node_count = (
                len(p.actors)
                + len(p.features)
                + len(p.scenarios)
                + sum(len(s.acceptance_criteria) for s in p.scenarios)
                + len(p.business_objects)
                + sum(len(bo.attributes) for bo in p.business_objects)
                + len(p.flows)
                + sum(len(fl.steps) for fl in p.flows)
            )

            # Compute effective updated_at from project and child entities
            all_timestamps = [p.updated_at]
            for entity in (
                p.actors
                + p.features
                + p.scenarios
                + p.business_objects
                + p.flows
                + (p.perception_slots or [])
            ):
                if entity.updated_at:
                    all_timestamps.append(entity.updated_at)
            effective_updated_at = max(all_timestamps) if all_timestamps else p.updated_at

            main_ws_id, main_unlocked, _main_kano = main_ws_map[p.id]
            issue_count = await self._count_visible_open_issues(
                project=p,
                session=session,
                workspace_id=main_ws_id,
                unlocked_stages=main_unlocked,
            )
            status_code, status = self._derive_project_status(
                signals=main_content_signals[main_ws_id],
                issue_count=issue_count,
                perception_slot=None,
            )

            response.append(
                ProjectListItemResponse(
                    id=p.public_id,
                    project_id=p.public_id,
                    name=p.name,
                    idea=p.user_requirements,
                    description=p.description,
                    updated_at=effective_updated_at,
                    status_code=status_code,
                    status=status,
                    issue_count=issue_count,
                    node_count=node_count,
                    membership_role=role,
                    owner_user_id=p.owner_user_id,
                    member_count=member_count,
                )
            )
        return response

    async def _count_visible_open_issues(
        self,
        project: ProjectModel,
        session: AsyncSession,
        workspace_id: int,
        unlocked_stages: str,
    ) -> int:
        from backend.api.modules.diagnosis_quality.public import FindingService
        finding_service = FindingService()

        visible_stages = self._get_visible_issue_stages(
            unlocked_stages
        )
        issue_count = 0
        for stage in visible_stages:
            findings = await finding_service.list_findings(
                project_id=project.id,
                stage=stage,
                view="issues",
                action=None,
                session=session,
                workspace_id=workspace_id,
            )
            issue_count += len(findings)

        return issue_count

    def _derive_project_status(
        self,
        signals: WorkspaceContentSignals,
        issue_count: int,
        perception_slot=None,
    ) -> tuple[str, str]:
        has_any_content = signals.content.has_any
        has_scope_pending = signals.has_scope_pending
        is_scope_ready = signals.is_scope_ready
        has_modeling_backbone = signals.has_modeling_backbone

        if not has_any_content:
            return "not_started", "未开始"

        if perception_slot is not None:
            return "needs_attention", "待处理卡点"

        if issue_count > 0:
            return "has_issues", "存在待处理问题"

        if has_modeling_backbone and has_scope_pending:
            return "scope_pending", "范围待确认"

        if has_modeling_backbone and (is_scope_ready or not signals.has_leaf_features):
            return "converged", "已基本收敛"

        return "in_progress", "建模中"

    def _get_visible_issue_stages(self, unlocked_stages: str) -> list[str]:
        visible_stages: list[str] = []
        for stage in ("what", "how", "scope"):
            if self._is_stage_visible(stage, unlocked_stages):
                visible_stages.append(stage)
        return visible_stages

    @staticmethod
    def _get_issue_detectors():
        return {
            "what": WhatIssueDetector(),
            "how": HowIssueDetector(),
            "scope": ScopeIssueDetector(),
        }

    async def get_project_detail(
        self,
        project_id: int,
        session: AsyncSession,
        branch_ref: str | None = None,
        user_id: int | None = None,
    ) -> ProjectDetailResponse:
        from .stage_progress.loader import _load_project
        project = await _load_project(project_id, session)

        _branch_obj, ws_obj, _perms = await _resolve_branch_context(
            session, project_id, branch_ref, user_id
        )
        ws_id = ws_obj.id
        project = await load_project_detail_model(project_id, session, workspace_id=ws_id)

        effective_stages = ws_obj.unlocked_stages

        perception_slot = await build_visible_perception_slot(
            project,
            session,
            self._is_stage_visible,
            workspace_id=ws_id,
            unlocked_stages=effective_stages,
        )
        issue_count = await self._count_visible_open_issues(
            project=project,
            session=session,
            workspace_id=ws_id,
            unlocked_stages=effective_stages,
        )
        content_signals = workspace_content_signals_from_loaded(
            project, ws_obj.kano_status
        )
        status_code, status = self._derive_project_status(
            signals=content_signals,
            issue_count=issue_count,
            perception_slot=perception_slot,
        )
        unresolved_gates = await load_unresolved_export_gates(
            project.id,
            session=session,
            workspace_id=ws_id,
        )
        detail_response = build_project_detail_response(
            project=project,
            workspace=ws_obj,
            perception_slot=perception_slot,
            issue_count=issue_count,
            status_code=status_code,
            status=status,
            unresolved_gates=unresolved_gates,
        )
        if _branch_obj is not None:
            detail_response.activity_cursor = (
                f"workspace:{_branch_obj.public_id}:"
                f"{getattr(ws_obj, 'activity_sequence', 0)}"
            )
        detail_response.model_revision = getattr(ws_obj, "model_revision", None)
        return detail_response

    async def delete_project(self, project_id: int, session: AsyncSession) -> dict:
        stmt = select(ProjectModel).where(ProjectModel.id == project_id)
        result = await session.execute(stmt)
        p = result.scalar_one_or_none()
        if p is None:
            raise ValueError("project_not_found")

        await session.delete(p)
        await session.flush()
        return {"project_id": p.public_id, "message": "project_deleted"}

    async def delete_perception_slot(
        self,
        project_id: int,
        session: AsyncSession,
        workspace_id: int,
    ) -> dict:
        from backend.database.model import PerceptionSlotModel

        stmt = select(ProjectModel).where(ProjectModel.id == project_id)
        result = await session.execute(stmt)
        p = result.scalar_one_or_none()
        if p is None:
            raise ValueError("project_not_found")

        slot_stmt = select(PerceptionSlotModel).where(
            PerceptionSlotModel.project_id == project_id,
            PerceptionSlotModel.workspace_id == workspace_id,
        )

        slots = (await session.execute(slot_stmt)).scalars().all()
        for slot in slots:
            await session.delete(slot)
        return {"project_id": p.public_id, "message": "perception_slot_deleted"}

    @staticmethod
    def _is_stage_visible(
        stage: str | None,
        unlocked_stages: str,
    ) -> bool:
        if stage is None:
            return True

        unlocked = {
            item.strip()
            for item in (unlocked_stages or "").split(",")
            if item.strip()
        }

        if stage == "what":
            return True
        if stage == "how":
            return "what" in unlocked
        if stage == "scope":
            return "how" in unlocked
        if stage == "preview":
            return "scope" in unlocked

        return False

    async def update_project(self, project_id: int, name: str, description: str, session: AsyncSession) -> dict:
        stmt = select(ProjectModel).where(ProjectModel.id == project_id)
        result = await session.execute(stmt)
        p = result.scalar_one_or_none()
        if p is None:
            raise ValueError("project_not_found")

        p.name = name.strip()
        p.description = description.strip()
        await session.flush()
        return {
            "project_id": p.public_id,
            "name": p.name,
            "description": p.description,
            "message": "project_updated"
        }

    async def export_project_markdown(
        self,
        project_id: int,
        session: AsyncSession,
        branch_ref: str | None = None,
        user_id: int | None = None,
    ) -> str:
        """获取项目完整建模详情并序列化输出高格式的 Markdown 需求文档报告"""
        detail = await self.get_project_detail(
            project_id=project_id,
            session=session,
            branch_ref=branch_ref,
            user_id=user_id,
        )
        _branch_obj, ws_obj, _perms = await _resolve_branch_context(
            session, project_id, branch_ref, user_id
        )
        ws_id = ws_obj.id
        tr = localized_message
        locale = get_content_locale()

        # 1. Core Info
        md = []
        md.append(f"# {tr('markdown_title')} - {detail.project_name}")
        md.append("")
        md.append(f"## 1. {tr('markdown_project_info')}")
        md.append(f"- **{tr('markdown_project_name')}**: {detail.project_name}")
        md.append(f"- **{tr('markdown_project_description')}**: {detail.project_description}")
        md.append("")
        md.append("---")
        md.append("")

        # 2. Raw User Requirements
        md.append(f"## 2. {tr('markdown_requirements')}")
        md.append(detail.user_requirements or tr("markdown_no_requirements"))
        md.append("")
        md.append("---")
        md.append("")

        # 3. Actors
        md.append(f"## 3. {tr('markdown_actors')}")
        if not detail.actors:
            md.append(tr("markdown_no_actors"))
        else:
            for a in detail.actors:
                md.append(f"- **{a.actor_name}**: {a.actor_description}")
        md.append("")
        md.append("---")
        md.append("")

        md.extend(build_feature_markdown_lines(detail, tr))

        md.extend(build_how_markdown_lines(detail, tr))
        # Fetch gate findings for export action
        from backend.api.modules.diagnosis_quality.public import FindingService
        finding_service = FindingService()
        gate_findings = await finding_service.list_findings(
            project_id=project_id,
            stage="all",
            view="gate",
            action="export",
            session=session,
            workspace_id=ws_id,
        )
        if gate_findings:
            md.append(f"## {tr('markdown_gates')}")
            md.append(tr("markdown_gates_warning"))
            for gf in gate_findings:
                if locale == "en-US":
                    md.append(
                        f"- **[{gf.code}]**: {tr('markdown_unresolved_gate')}"
                    )
                else:
                    md.append(f"- **[{gf.title}]**: {gf.description}")
            md.append("")

        return "\n".join(md)

    async def export_project_spl_syntax(
        self,
        project_id: int,
        session: AsyncSession,
        content_locale: SupportedLocale,
        branch_ref: str | None = None,
        user_id: int | None = None,
    ) -> str:
        from backend.integration.skill_backed_services.spl_syntax_export_service import (
            SplSyntaxExportService,
        )
        detail = await self.get_project_detail(
            project_id=project_id,
            session=session,
            branch_ref=branch_ref,
            user_id=user_id,
        )
        service = SplSyntaxExportService()
        return await service.export(detail, content_locale=content_locale)

    async def export_project_spl_syntax_for_user(
        self,
        project_id: int,
        session: AsyncSession,
        user_id: int,
        branch_ref: str | None = None,
    ) -> str:
        """Resolve the account/project effective locale and export SPL syntax."""
        from backend.api.modules.auth_account.public import get_account_identity
        from backend.core.locale import resolve_effective_locale

        project = await session.get(ProjectModel, project_id)
        if project is None:
            raise ValueError("project_not_found")
        account = await get_account_identity(session, user_id)
        content_locale = resolve_effective_locale(
            project.content_locale,
            account.preferred_locale,
        )[0]
        return await self.export_project_spl_syntax(
            project_id=project_id,
            session=session,
            content_locale=content_locale,
            branch_ref=branch_ref,
            user_id=user_id,
        )

    async def export_project_spl_semantic(
        self,
        project_id: int,
        session: AsyncSession,
        llm_ctx,
        branch_ref: str | None = None,
        user_id: int | None = None,
    ) -> str:
        from backend.integration.skill_backed_services.spl_semantic_export_service import (
            SplSemanticExportService,
        )
        detail = await self.get_project_detail(
            project_id=project_id,
            session=session,
            branch_ref=branch_ref,
            user_id=user_id,
        )
        service = SplSemanticExportService()
        return await service.export(detail, llm_ctx)

    async def preview_scope_impact(
        self,
        project_id: int,
        feature_id: int,
        next_status: str,
        session: AsyncSession,
        branch_ref: str | None = None,
        user_id: int | None = None,
    ) -> dict:
        """根据变更的功能节点进行图引用深层依赖分析，评估暂缓或启用对其他建模资产的影响范围"""
        detail = await self.get_project_detail(project_id, session, branch_ref=branch_ref, user_id=user_id)

        # 1. Find all features recursively
        all_features = {f.feature_id: f for f in detail.features}
        if feature_id not in all_features:
            feat_res = await session.execute(
                select(FeatureModel).where(
                    FeatureModel.project_id == project_id,
                    FeatureModel.id == feature_id,
                )
            )
            feat_row = feat_res.scalar_one_or_none()
            if feat_row is None:
                raise ValueError("feature_not_found")
            return {
                "affected_scenarios": [],
                "affected_flows": [],
                "affected_business_objects": [],
                "summary": f"功能点 '{feat_row.name}' 影响范围评估完成（无级联依赖）",
            }

        affected_feature_ids = set()
        def collect_features(f_id):
            affected_feature_ids.add(f_id)
            feat = all_features[f_id]
            for child_id in feat.children_ids:
                if child_id in all_features:
                    collect_features(child_id)

        collect_features(feature_id)

        # 2. Scenarios directly under these features
        affected_scenarios = []
        for f_id in affected_feature_ids:
            feat = all_features[f_id]
            for sc in feat.scenarios:
                affected_scenarios.append(f"场景: {sc.scenario_name} (隶属功能: {feat.feature_name})")

        # 3. Flows that link to these features
        affected_flows = []
        affected_flow_ids = set()
        for fl in detail.flows:
            has_ref = False
            for f_id in fl.feature_ids:
                if f_id in affected_feature_ids:
                    has_ref = True
                    break
            if has_ref:
                affected_flows.append(f"泳道流: {fl.flow_name}")
                affected_flow_ids.add(fl.flow_id)

        # 4. Business Objects referenced in affected flows
        affected_business_objects = []
        affected_bo_ids = set()
        for fl_id in affected_flow_ids:
            fl = next((f for f in detail.flows if f.flow_id == fl_id), None)
            if fl:
                for st in fl.flow_steps:
                    for bo_id in st.input_business_object_ids + st.output_business_object_ids:
                        if bo_id not in affected_bo_ids:
                            affected_bo_ids.add(bo_id)
                            bo = next((b for b in detail.business_objects if b.business_object_id == bo_id), None)
                            if bo:
                                affected_business_objects.append(f"实体: {bo.business_object_name}")

        return {
            "affected_scenarios": [
                scenario.scenario_name
                for feature in detail.features
                if feature.feature_id in affected_feature_ids
                for scenario in feature.scenarios
            ],
            "affected_flows": [
                flow.flow_name for flow in detail.flows if flow.flow_id in affected_flow_ids
            ],
            "affected_business_objects": [
                item.business_object_name
                for item in detail.business_objects
                if item.business_object_id in affected_bo_ids
            ],
            "summary": "scope_impact_summary",
        }

    async def get_stage_progress(
        self,
        project_id: int,
        public_project_id: str,
        session: AsyncSession,
        branch_ref: str | None = None,
        user_id: int | None = None,
    ) -> dict:
        """Compute unified What, How, and Scope stage progress."""
        from .stage_progress import get_stage_progress
        _branch_obj, ws_obj, _perms = await _resolve_branch_context(
            session, project_id, branch_ref, user_id
        )
        ws_id = ws_obj.id

        return await get_stage_progress(
            project_id,
            public_project_id,
            session,
            workspace_id=ws_id,
        )

    async def stage_transition(
        self,
        project_id: int,
        action: str,
        force: bool,
        session: AsyncSession,
        operator_id: int | None = None,
        branch_ref: str | None = None,
    ) -> dict:
        from backend.api.modules.diagnosis_quality.public import FindingService

        stmt = select(ProjectModel).where(ProjectModel.id == project_id)
        result = await session.execute(stmt)
        p = result.scalar_one_or_none()
        if p is None:
            raise ValueError("project_not_found")

        _branch_obj, ws_obj, perms = await _resolve_branch_context(
            session, project_id, branch_ref, operator_id
        )
        if not perms["can_write"]:
            raise PermissionError("protected_branch_cannot_write")

        config = get_stage_transition_config(action, p.public_id)
        effective_stages_str = ws_obj.unlocked_stages
        unlocked_set, ordered_unlocked = parse_unlocked_stages(
            effective_stages_str
        )

        # Force may skip findings, but never incomplete mandatory checks.
        stage_progress = await self.get_stage_progress(
            project_id,
            p.public_id,
            session,
            branch_ref=branch_ref,
            user_id=operator_id,
        )
        source_status, content_complete = get_source_stage_state(
            stage_progress,
            config.gate_stage,
        )
        already_unlocked = config.unlock_stage in unlocked_set

        # 3. Check gate findings
        finding_service = FindingService()
        findings = await finding_service.list_findings(
            project_id=project_id,
            stage=config.gate_stage,
            view="gate",
            action=config.gate_action,
            session=session,
            workspace_id=ws_obj.id,
        )

        if not already_unlocked:
            if source_status in ("locked", "analysis_running") or not content_complete:
                return build_blocked_transition_result(
                    action,
                    ordered_unlocked,
                    findings,
                )

        # 4. Handle force and findings
        if findings and not force:
            return build_blocked_transition_result(
                action,
                ordered_unlocked,
                findings,
            )

        # 5. Perform stage unlock
        unlocked_set.add(config.unlock_stage)
        ordered_unlocked = [s for s in STAGES_ORDER if s in unlocked_set]
        ws_obj.unlocked_stages = ",".join(ordered_unlocked)

        audit_log = build_stage_transition_audit(
            project_id=project_id,
            public_project_id=p.public_id,
            action=action,
            config=config,
            force=force,
            findings=findings,
            operator_id=operator_id,
        )
        session.add(audit_log)
        await session.commit()

        return {
            "status": "unlocked",
            "action": action,
            "unlocked_stage": config.unlock_stage,
            "target_route": config.target_route,
            "unlocked_stages": ordered_unlocked,
            "blocking_findings": [],
        }

    async def get_workspace_hydration(
        self,
        project_id: int,
        session: AsyncSession,
        branch_ref: str | None = None,
        user_id: int | None = None,
        background_tasks = None,
    ) -> WorkspaceHydrationResponse:
        """Unified aggregation for workspace entry, reducing 7 waterfall HTTP requests to 1 roundtrip."""
        from backend.api.modules.decision_workflow.public import ChoiceService
        from backend.api.modules.diagnosis_quality.public import FindingResponse, FindingService

        detail = await self.get_project_detail(
            project_id=project_id,
            session=session,
            branch_ref=branch_ref,
            user_id=user_id,
        )

        stage_progress_dict = await self.get_stage_progress(
            project_id=project_id,
            public_project_id=detail.project_id,
            session=session,
            branch_ref=branch_ref,
            user_id=user_id,
        )

        branch_obj, ws_obj, _perms = await _resolve_branch_context(
            session, project_id, branch_ref, user_id
        )
        ws_id = ws_obj.id
        model_revision = ws_obj.model_revision
        head_commit_public_id = None
        if branch_obj.head_commit_id is not None:
            from backend.database.model import RequirementCommitModel

            head_commit = await session.get(
                RequirementCommitModel, branch_obj.head_commit_id
            )
            if head_commit is not None:
                head_commit_public_id = head_commit.public_id
        activity_cursor = f"workspace:{branch_obj.public_id}:{ws_obj.activity_sequence}"

        finding_service = FindingService()
        findings_dict = await finding_service.list_all_findings_views(
            project_id=project_id,
            session=session,
            stage="all",
            background_tasks=background_tasks,
            public_project_id=detail.project_id,
            workspace_id=ws_id,
        )

        choice_service = ChoiceService()
        raw_choices = await choice_service.list_choice_groups(
            project_id=project_id,
            session=session,
            status="open",
            workspace_id=ws_id,
        )
        choice_groups = raw_choices

        issues_res = [FindingResponse.model_validate(f) for f in findings_dict.get("issues", [])]
        next_res = [FindingResponse.model_validate(f) for f in findings_dict.get("next_action", [])]
        gate_res = [FindingResponse.model_validate(f) for f in findings_dict.get("gate", [])]
        health_res = [FindingResponse.model_validate(f) for f in findings_dict.get("health", [])]

        all_findings = issues_res + next_res + gate_res + health_res

        return WorkspaceHydrationResponse(
            project_id=detail.project_id,
            project_detail=detail,
            backend_findings=all_findings,
            findings_by_view=FindingsByView(
                issues=issues_res,
                next_action=next_res,
                gate=gate_res,
                health=health_res,
            ),
            choice_groups=choice_groups,
            stage_progress=stage_progress_dict,
            model_revision=model_revision,
            head_commit_public_id=head_commit_public_id,
            activity_cursor=activity_cursor,
        )

    async def _job_input_basis(
        self,
        session,
        project_id: int,
        project_public_id: str,
        *,
        branch_public_id: str | None,
        snapshot: dict | None,
        input_hash: str | None,
        captured_at,
    ):
        import hashlib
        import json

        from backend.api.modules.project_lifecycle.schemas.project import (
            JobInputBasis,
        )
        data = snapshot or {}
        model_revision = data.get(
            "modelRevision",
            data.get("model_revision", data.get("_model_revision")),
        )
        read_ref = data.get("_read_ref") or {}
        if not read_ref and branch_public_id:
            read_ref = {
                "kind": "workspace",
                "read_kind": "workspace",
                "branch_ref": branch_public_id,
                "model_revision": model_revision,
            }
        if not input_hash:
            input_hash = hashlib.sha256(
                json.dumps(data, sort_keys=True, ensure_ascii=False, default=str).encode(
                    "utf-8"
                )
            ).hexdigest()
        return JobInputBasis(
            project_id=project_public_id,
            branch_ref=branch_public_id,
            read_ref=read_ref,
            model_revision=model_revision if isinstance(model_revision, int) else None,
            input_hash=input_hash,
            knowledge_refs=data.get("_knowledge_refs", []) or [],
            captured_at=captured_at.isoformat() if captured_at else None,
        )

    async def get_job_projection(
        self,
        project_id: int,
        project_public_id: str,
        user_id: int,
        job_ref: str,
        session: AsyncSession,
    ):
        from backend.api.modules.project_lifecycle.schemas.project import (
            JobRefResponse,
        )
        from backend.database.model import (
            PerceptionJobModel,
            PreviewShadowDraftModel,
            PrototypePreviewModel,
            RequirementBranchModel,
            BranchWorkspaceModel,
        )

        kind, _, raw_id = job_ref.partition(":")
        if kind not in {"prototype", "perception", "shadow"} or not raw_id:
            raise ValueError("invalid_job_ref")
        if kind == "shadow":
            row = await session.scalar(
                select(PreviewShadowDraftModel).where(
                    PreviewShadowDraftModel.draft_id == raw_id,
                    PreviewShadowDraftModel.project_id == project_id,
                )
            )
        else:
            try:
                row_id = int(raw_id)
            except ValueError as error:
                raise ValueError("invalid_job_ref") from error
            model = {
                "prototype": PrototypePreviewModel,
                "perception": PerceptionJobModel,
            }[kind]
            row = await session.get(model, row_id)
        if row is None or row.project_id != project_id:
            raise ValueError("job_not_found")

        branch_public_id = None
        workspace_id = getattr(row, "workspace_id", None)
        if workspace_id:
            branch_public_id = await session.scalar(
                select(RequirementBranchModel.public_id)
                .join(
                    BranchWorkspaceModel,
                    BranchWorkspaceModel.branch_id == RequirementBranchModel.id,
                )
                .where(BranchWorkspaceModel.id == workspace_id)
            )
        if kind == "prototype":
            snapshot = row.input_snapshot or {}
            branch_public_id = snapshot.get("_branch_ref") or branch_public_id
            status_map = {"generating": "running", "ready": "succeeded", "failed": "failed"}
            status = status_map.get(row.status, row.status)
            job_ref_value = f"prototype:{row.id}"
            input_hash = None
            error = row.error_message or None
            result_ref = {"kind": "prototype_preview", "id": row.id}
            created_at, updated_at = row.created_at, row.updated_at
            knowledge_snapshot = snapshot
        elif kind == "perception":
            snapshot = dict(row.input_basis_json or {})
            snapshot["context_hash"] = row.context_hash
            snapshot["target"] = row.target_id
            status_map = {"running": "running", "done": "succeeded", "failed": "failed"}
            status = status_map.get(row.status, row.status)
            job_ref_value = f"perception:{row.id}"
            input_hash = row.context_hash
            error = row.error_message or None
            result_ref = {"kind": "perception_job", "id": row.id}
            created_at, updated_at = row.created_at, row.updated_at
            knowledge_snapshot = snapshot
        else:
            snapshot = dict(row.base_snapshot_json or {})
            snapshot["base_snapshot_hash"] = row.base_snapshot_hash
            snapshot["shadow_snapshot_hash"] = row.shadow_snapshot_hash
            status_map = {"generating": "running", "ready": "succeeded", "failed": "failed"}
            status = status_map.get(row.status, row.status)
            job_ref_value = f"shadow:{row.draft_id}"
            input_hash = row.base_snapshot_hash
            error = row.error_message or None
            result_ref = {"kind": "shadow_draft", "id": row.draft_id}
            created_at, updated_at = row.created_at, row.updated_at
            knowledge_snapshot = snapshot

        basis = await self._job_input_basis(
            session,
            project_id,
            project_public_id,
            branch_public_id=branch_public_id,
            snapshot=knowledge_snapshot,
            input_hash=input_hash,
            captured_at=created_at,
        )
        current_revision = None
        branch_exists = False
        if branch_public_id:
            from backend.database.model import (
                BranchWorkspaceModel,
                RequirementBranchModel,
            )

            current_revision = await session.scalar(
                select(BranchWorkspaceModel.model_revision)
                .join(
                    RequirementBranchModel,
                    RequirementBranchModel.id == BranchWorkspaceModel.branch_id,
                )
                .where(RequirementBranchModel.public_id == branch_public_id)
            )
            branch_exists = current_revision is not None
        from backend.database.model import KnowledgeDocumentModel

        current_documents = (
            await session.execute(
                select(KnowledgeDocumentModel).where(
                    KnowledgeDocumentModel.project_id == project_id,
                    KnowledgeDocumentModel.status == "ready",
                )
            )
        ).scalars().all()
        current_by_public_id = {
            document.public_id: document for document in current_documents
        }
        knowledge_valid = True
        for captured_document in basis.knowledge_refs:
            current_document = current_by_public_id.get(
                captured_document.get("documentId")
            )
            if (
                current_document is None
                or current_document.sha256 != captured_document.get("sha256")
                or current_document.status != captured_document.get("status")
            ):
                knowledge_valid = False
                break
        current_validity = {
            "branchExists": branch_exists,
            "currentModelRevision": current_revision,
            "capturedModelRevision": basis.model_revision,
            "knowledgeValid": knowledge_valid,
            "stale": (
                (branch_exists and basis.model_revision is not None and current_revision != basis.model_revision)
                or not knowledge_valid
            ),
        }
        normalized_error = None if status == "succeeded" else error
        progress = 100 if status == "succeeded" else (0 if status == "running" else None)
        return JobRefResponse(
            job_ref=job_ref_value,
            kind=kind,
            status=status,
            project_id=project_public_id,
            input_basis=basis,
            progress=progress,
            result_ref=result_ref,
            error=normalized_error,
            resumable=False,
            current_validity=current_validity,
            created_at=created_at.isoformat() if created_at else None,
            updated_at=updated_at.isoformat() if updated_at else None,
        )

    async def list_job_projections(
        self,
        project_id: int,
        project_public_id: str,
        user_id: int,
        session: AsyncSession,
        limit: int = 50,
    ):
        from backend.api.modules.project_lifecycle.schemas.project import (
            JobListResponse,
        )
        from backend.database.model import (
            PerceptionJobModel,
            PreviewShadowDraftModel,
            PrototypePreviewModel,
        )

        refs: list[str] = []
        for model, kind in (
            (PrototypePreviewModel, "prototype"),
            (PerceptionJobModel, "perception"),
            (PreviewShadowDraftModel, "shadow"),
        ):
            rows = (
                await session.execute(
                    select(model)
                    .where(model.project_id == project_id)
                    .order_by(model.created_at.desc())
                    .limit(limit)
                )
            ).scalars().all()
            for row in rows:
                refs.append(f"{kind}:{row.id}" if kind != "shadow" else f"shadow:{row.draft_id}")
        jobs = []
        for ref in refs[:limit]:
            jobs.append(
                await self.get_job_projection(
                    project_id,
                    project_public_id,
                    user_id,
                    ref,
                    session,
                )
            )
        jobs.sort(key=lambda job: job.created_at or "", reverse=True)
        return JobListResponse(jobs=jobs)

    async def get_sync_ready(
        self,
        project_id: int,
        session: AsyncSession,
        branch_ref: str | None,
        user_id: int,
        after: str | None,
    ):
        """Return the authoritative cursor/revision from one consistent workspace read."""
        from backend.api.modules.project_lifecycle.schemas.project import (
            ActivityStreamReady,
        )
        from backend.api.modules.version_control.public import resolve_state

        branch_obj, ws_obj, _perms = await _resolve_branch_context(
            session, project_id, branch_ref, user_id
        )
        sequence = ws_obj.activity_sequence
        if after is not None:
            parts = after.split(":")
            if len(parts) != 3 or parts[0] != "workspace":
                raise ValueError("invalid_activity_cursor")
            if parts[1] != branch_obj.public_id:
                raise ValueError("invalid_activity_cursor")
            try:
                sequence = int(parts[2])
            except ValueError as error:
                raise ValueError("invalid_activity_cursor") from error
            if sequence < 0:
                raise ValueError("invalid_activity_cursor")
            if sequence > ws_obj.activity_sequence:
                raise ActivityCursorExpired(
                    f"workspace:{branch_obj.public_id}:{sequence}"
                )
        _state, read_ref = await session.run_sync(
            lambda db: resolve_state(
                db, project_id, f"workspace:{branch_obj.public_id}"
            )
        )
        cursor = f"workspace:{branch_obj.public_id}:{sequence}"
        return ActivityStreamReady(
            branch_ref=branch_obj.public_id,
            cursor=cursor,
            model_revision=ws_obj.model_revision,
            read_ref=read_ref.model_dump(mode="json"),
        )

    async def list_activity_since(
        self,
        project_id: int,
        session: AsyncSession,
        branch_ref: str,
        user_id: int,
        after: str,
        limit: int = 200,
    ):
        return await self.list_activity_events(
            project_id=project_id,
            session=session,
            branch_ref=branch_ref,
            user_id=user_id,
            after=after,
            limit=limit,
        )

    async def list_activity_events(
        self,
        project_id: int,
        session: AsyncSession,
        branch_ref: str | None,
        user_id: int,
        after: str | None,
        limit: int,
    ):
        from sqlalchemy import select

        from backend.api.modules.project_lifecycle.schemas.project import (
            ActivityEventResponse,
            ActivityFeedResponse,
        )
        from backend.database.model import ActivityEventModel

        branch_obj, ws_obj, _perms = await _resolve_branch_context(
            session, project_id, branch_ref, user_id
        )
        sequence = 0
        if after:
            parts = after.split(":")
            if len(parts) != 3 or parts[0] != "workspace" or parts[1] != branch_obj.public_id:
                raise ValueError("invalid_activity_cursor")
            sequence = int(parts[2])

        rows = (
            await session.execute(
                select(ActivityEventModel)
                .where(
                    ActivityEventModel.scope_type == "workspace",
                    ActivityEventModel.scope_id == ws_obj.id,
                    ActivityEventModel.sequence > sequence,
                )
                .order_by(ActivityEventModel.sequence)
                .limit(limit)
            )
        ).scalars().all()
        events = [
            ActivityEventResponse(
                sequence=row.sequence,
                cursor=f"workspace:{branch_obj.public_id}:{row.sequence}",
                event_type=row.event_type,
                actor_user_id=row.actor_user_id,
                resource_refs=row.resource_refs or [],
                requires_projection=row.requires_projection,
                audit_log_id=row.audit_log_id,
                receipt_id=row.receipt_id,
                created_at=row.created_at.isoformat() if row.created_at else "",
            )
            for row in rows
        ]
        next_sequence = events[-1].sequence if events else sequence
        return ActivityFeedResponse(
            events=events,
            next_cursor=f"workspace:{branch_obj.public_id}:{next_sequence}",
            model_revision=ws_obj.model_revision,
        )
