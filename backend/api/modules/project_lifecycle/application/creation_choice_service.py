import hashlib
import json
import logging
import time
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.modules.decision_workflow.public import (
    BaseGenerationChoiceAdapter,
    CandidateContext,
    GenerationCandidate,
    GenerationChoiceSettings,
    GenerativeDraftStore,
    get_generation_choice_applier,
    run_candidate_generation,
)
from backend.core.llm_locale_validation import LLMContentLocaleMismatchError
from backend.database.model import ChoiceGroupModel, ChoiceModel

logger = logging.getLogger(__name__)


# ═══════════════════════════════════════════════════════════════════
# ProjectCreationChoiceAdapter
# ═══════════════════════════════════════════════════════════════════

class ProjectCreationChoiceAdapter(BaseGenerationChoiceAdapter):
    """Adapter that generates multiple complete project draft candidates.

    Each candidate calls the existing _generate_preview() once, so
    N candidates make N LLM calls (balanced/comprehensive/minimal…).
    """

    generation_type = "project_creation"

    @property
    def _service(self):
        from backend.api.modules.project_lifecycle.ports import get_project_creation_service
        return get_project_creation_service()

    async def generate_candidate(self, context: CandidateContext) -> GenerationCandidate:
        """Generate one complete project draft candidate.

        The strategy hint is injected into the prompt via user_feedback so
        existing generators do not require signature changes.
        """
        # Build a strategy-aware user_feedback
        from backend.api.modules.decision_workflow.ports.ports import build_strategy_feedback
        strategy_hint = build_strategy_feedback(context, "生成项目草稿")
        feedback = context.user_feedback or ""
        combined_feedback = f"{strategy_hint}\n{feedback}".strip()

        # Call the existing preview generator (it internally calls
        # _generate_project_preview + _generate_actor_and_feature_previews)
        draft_payload, response_payload = (
            await self._service._generate_preview(
                user_requirements=context.target.get("user_requirements", "")
                if context.target else "",
                user_feedback=combined_feedback,
                knowledge_context=context.target.get("knowledge_context")
                if context.target else None,
            )
        )

        # Add knowledge_workspace_id to draft_payload so it gets bound upon choice acceptance
        if context.target and context.target.get("knowledge_workspace_id"):
            draft_payload["knowledge_workspace_id"] = context.target.get("knowledge_workspace_id")

        strat_lbl = context.strategy_label or context.strategy
        title = self._make_title(strat_lbl, response_payload)
        project_preview = response_payload.get("project_preview", {})
        actors = response_payload.get("actors", [])
        features = response_payload.get("features", [])

        return GenerationCandidate(
            title=title,
            rationale=f"按 {strat_lbl} 策略生成的项目草稿",
            payload=draft_payload,
            preview={
                "project_name": project_preview.get("project_name", ""),
                "project_description": project_preview.get("project_description", ""),
                "actor_count": len(actors),
                "actors": [a.get("actor_name", "") for a in actors],
                "feature_count": len(features),
                "features": [f.get("feature_name", "") for f in features],
            },
            draft_type="project_creation",
            apply_mode="draft_payload",
            comparison_summary=self._make_comparison_summary(
                strat_lbl, project_preview, actors, features,
            ),
            apply_behavior="overwrite",
            apply_behavior_description="此方案将基于候选创建新项目",
            strategy_id=context.strategy_id,
            strategy_label=context.strategy_label,
        )

    async def apply_candidate(self, payload: dict, session: AsyncSession, **kwargs) -> dict:
        """把候选内容替换进命令指定的工作区。

        已有项目接收创建型候选必须带显式目标分支（``workspace_id``）；不再自行选择默认
        工作区，替换语义由候选声明的 overwrite 行为表达。
        """
        project_id = kwargs.get("project_id")
        workspace_id = kwargs.get("workspace_id")
        if project_id is None or workspace_id is None:
            raise ValueError("creation_choice_requires_explicit_workspace")
        project = await self._service.apply_creation_payload_to_existing_project(
            project_id=project_id,
            payload=payload,
            workspace_id=workspace_id,
            session=session,
        )
        return {
            "project_id": project.public_id,
            "project_name": project.name,
            "project_description": project.description,
        }

    # ---- duplicate detection ----

    def is_duplicate(
        self, candidate: GenerationCandidate, existing: list[GenerationCandidate]
    ) -> bool:
        """Detect duplicates by comparing project name + actor names + feature names."""
        def _key(c: GenerationCandidate) -> tuple:
            p = c.payload or {}
            pp = p.get("project_preview", {}) or {}
            actors = frozenset(
                a.get("actor_name", "") for a in (p.get("actors") or [])
            )
            features = frozenset(
                f.get("feature_name", "") for f in (p.get("features") or [])
            )
            return (pp.get("project_name", ""), actors, features)

        c_key = _key(candidate)
        return any(_key(e) == c_key for e in existing)

    # ---- helpers ----

    @staticmethod
    def _make_title(strategy: str, response: dict) -> str:
        names = {
            "balanced": "均衡方案",
            "comprehensive": "全面方案",
            "minimal": "精简方案",
            "risk_averse": "保守方案",
            "workflow_first": "流程优先方案",
        }
        suffix = names.get(strategy, f"{strategy}方案")
        proj_name = response.get("project_preview", {}).get("project_name", "")
        return f"{proj_name} — {suffix}" if proj_name else suffix

    @staticmethod
    def _make_comparison_summary(
        strategy: str,
        project_preview: dict,
        actors: list[dict],
        features: list[dict],
    ) -> str:
        descriptions = {
            "balanced": "功能与复杂度均衡",
            "comprehensive": "功能全面、覆盖完整",
            "minimal": "最小可用、快速启动",
            "risk_averse": "保守设计、风险可控",
            "workflow_first": "流程驱动、步骤清晰",
        }
        desc = descriptions.get(strategy, strategy)
        actor_names = ", ".join(a.get("actor_name", "") for a in actors[:3])
        return (
            f"{desc}：{len(actors)} 名参与者（{actor_names}），"
            f"{len(features)} 项功能"
        )


# ═══════════════════════════════════════════════════════════════════
# ProjectCreationChoiceGroupService
# ═══════════════════════════════════════════════════════════════════

ONBOARDING_DRAFT_TYPE = "project_creation_choice_group"

DEFERRED_PROJECT_NAME_LIMIT = 60


def _deferred_project_name(payload: dict) -> str:
    """暂缓建项的名称取调用方原始意图的首段，不额外调用模型补全。"""
    intent = " ".join(str(payload.get("user_requirements") or "").split())
    return intent[:DEFERRED_PROJECT_NAME_LIMIT] or "未命名需求空间"


class ProjectCreationChoiceGroupService:
    """Manages choice groups stored in GenerativeDraftModel during onboarding.

    Since choice_groups.project_id cannot be null yet, we use the
    GenerativeDraftModel as temporary storage until Phase 6 unification.
    """

    def __init__(self):
        self._settings = GenerationChoiceSettings.from_env()
        self._adapter = ProjectCreationChoiceAdapter()
        # Register applier for project_creation if not already done
        applier = get_generation_choice_applier()
        if "project_creation" not in applier._adapter_classes:
            applier.register("project_creation", ProjectCreationChoiceAdapter)

    # ── Public API ──────────────────────────────────────────────

    async def create_choice_group(
        self,
        user_requirements: str,
        owner_user_id: int,
        candidate_count: int | None = None,
        user_feedback: str | None = None,
        session: AsyncSession | None = None,
        knowledge_workspace_id: str | None = None,
    ) -> dict:
        """Generate N project draft candidates and store as a choice group draft."""
        config = self._settings.with_overrides(candidate_count)
        group_id = f"pcg_{uuid4().hex[:12]}"

        knowledge_context = await self._load_creation_knowledge_context(
            knowledge_workspace_id=knowledge_workspace_id,
            owner_user_id=owner_user_id,
            user_requirements=user_requirements,
            user_feedback=user_feedback,
            session=session,
        )
        result = await self._generate_creation_candidates(
            config=config,
            user_requirements=user_requirements,
            user_feedback=user_feedback,
            knowledge_context=knowledge_context,
            knowledge_workspace_id=knowledge_workspace_id,
        )
        deduped = self._deduplicate_creation_candidates(result.candidates)
        group_status, status_detail = self._build_creation_status(
            result,
            deduped,
            partial_success_min=config.partial_success_min,
        )
        choices = self._build_creation_choices(group_id, deduped, result.errors)
        group_payload = self._build_creation_group_payload(
            group_id=group_id,
            group_status=group_status,
            user_requirements=user_requirements,
            result=result,
            deduped=deduped,
            status_detail=status_detail,
            choices=choices,
            knowledge_workspace_id=knowledge_workspace_id,
        )

        # Save to GenerativeDraftModel
        if session:

            await GenerativeDraftStore.save_draft(
                project_id=None,
                draft_id=group_id,
                draft_type=ONBOARDING_DRAFT_TYPE,
                payload=group_payload,
                owner_user_id=owner_user_id,
                session=session,
            )

        return self._build_response(group_payload)

    async def _load_creation_knowledge_context(
        self,
        *,
        knowledge_workspace_id: str | None,
        owner_user_id: int,
        user_requirements: str,
        user_feedback: str | None,
        session: AsyncSession | None,
    ):
        from backend.core.config import KNOWLEDGE_BASE_ENABLED

        if not (knowledge_workspace_id and KNOWLEDGE_BASE_ENABLED and session):
            return None

        from backend.application.errors import ApplicationError

        from backend.database.model import KnowledgeWorkspaceModel
        from backend.services.knowledge.context_builder import KnowledgeContextBuilder

        ws_res = await session.execute(
            select(KnowledgeWorkspaceModel).where(
                KnowledgeWorkspaceModel.public_id == knowledge_workspace_id
            )
        )
        workspace = ws_res.scalar_one_or_none()
        if not workspace:
            raise ApplicationError("workspace_not_found", 404)
        if workspace.owner_user_id != owner_user_id:
            raise ApplicationError("forbidden", 403)
        if workspace.status != "active":
            raise ApplicationError("workspace_inactive", 400)

        query_parts = [user_requirements]
        if user_feedback:
            query_parts.append(user_feedback)
        query_parts.append("生成项目名称、项目描述、参与者、功能树、业务边界")
        return await KnowledgeContextBuilder.build(
            workspace_id=workspace.id,
            purpose="project_creation",
            query=" ".join(query_parts),
            token_budget=4000,
            session=session,
        )

    async def _generate_creation_candidates(
        self,
        *,
        config: GenerationChoiceSettings,
        user_requirements: str,
        user_feedback: str | None,
        knowledge_context,
        knowledge_workspace_id: str | None,
    ):
        base_context = CandidateContext(
            index=0,
            strategy="balanced",
            user_feedback=user_feedback,
            target={
                "user_requirements": user_requirements,
                "knowledge_context": knowledge_context,
                "knowledge_workspace_id": knowledge_workspace_id,
            },
            project_id=None,
        )
        result = await run_candidate_generation(
            count=config.candidate_count,
            max_concurrency=config.max_concurrency,
            timeout_seconds=config.timeout_seconds,
            generate_one=self._adapter.generate_candidate,
            base_context=base_context,
        )
        if any(
            error.message == LLMContentLocaleMismatchError.code
            for error in result.errors
        ):
            raise LLMContentLocaleMismatchError()
        return result

    def _deduplicate_creation_candidates(
        self,
        candidates: list[GenerationCandidate],
    ) -> list[GenerationCandidate]:
        deduped = []
        for candidate in candidates:
            if not self._adapter.is_duplicate(candidate, deduped):
                deduped.append(candidate)
        return deduped

    @staticmethod
    def _build_creation_status(result, deduped, *, partial_success_min: int):
        group_status = "failed" if len(deduped) < partial_success_min else "open"
        status_detail = {}
        if result.errors:
            status_detail["errors"] = [
                {
                    "index": error.index,
                    "strategy": error.strategy,
                    "error_type": error.error_type,
                    "message": error.message,
                }
                for error in result.errors
            ]
            status_detail["error_summary"] = (
                f"{result.total_count} 个候选已生成，"
                f"其中 {result.success_count} 个成功，{result.failure_count} 个失败"
            )
        if len(deduped) > 1:
            status_detail["comparison_summary"] = " | ".join(
                f"{candidate.title}: {candidate.comparison_summary}"
                for candidate in deduped
            )
        return group_status, status_detail

    @staticmethod
    def _build_creation_choices(group_id, candidates, errors) -> list[dict]:
        choices = [
            {
                "id": f"pcc_{group_id}_{index}",
                "title": candidate.title,
                "rationale": candidate.rationale,
                "status": "candidate",
                "draft_type": "project_creation",
                "apply_mode": "draft_payload",
                "payload": candidate.payload,
                "preview": candidate.preview,
                "score": candidate.score,
                "comparison_summary": candidate.comparison_summary,
                "apply_behavior": candidate.apply_behavior,
                "apply_behavior_description": candidate.apply_behavior_description,
                "strategy_id": candidate.strategy_id,
                "strategy_label": candidate.strategy_label,
            }
            for index, candidate in enumerate(candidates)
        ]
        choices.extend(
            {
                "id": f"pcc_{group_id}_fail_{error.index}",
                "title": f"方案 {error.index+1} ({error.strategy})",
                "rationale": "",
                "status": "failed",
                "draft_type": "project_creation",
                "apply_mode": "draft_payload",
                "payload": {},
                "preview": {},
                "score": {},
                "comparison_summary": "",
                "error": {
                    "error_type": error.error_type,
                    "message": error.message,
                },
                "strategy_id": error.strategy,
                "strategy_label": error.strategy,
            }
            for error in errors
        )
        return choices

    @staticmethod
    def _build_creation_group_payload(
        *,
        group_id: str,
        group_status: str,
        user_requirements: str,
        result,
        deduped,
        status_detail: dict,
        choices: list[dict],
        knowledge_workspace_id: str | None = None,
    ) -> dict:
        context_hash = hashlib.sha256(
            json.dumps(
                {"user_requirements": user_requirements},
                sort_keys=True,
            ).encode()
        ).hexdigest()[:16]
        return {
            "choice_group_id": group_id,
            "status": group_status,
            "draft_type": ONBOARDING_DRAFT_TYPE,
            "generation_type": "project_creation",
            "user_requirements": user_requirements,
            "knowledge_workspace_id": knowledge_workspace_id,
            "candidate_count": result.total_count,
            "success_count": len(deduped),
            "failure_count": result.failure_count,
            "status_detail": status_detail,
            "context_hash": context_hash,
            "choices": choices,
            "created_at": time.time(),
            "updated_at": time.time(),
        }

    async def get_choice_group(
        self, group_id: str, owner_user_id: int, session: AsyncSession | None = None
    ) -> dict | None:
        """Load a single onboarding choice group by id."""

        try:
            payload = await GenerativeDraftStore.get_draft(group_id, owner_user_id, session)
        except ValueError:
            return None
        if payload.get("draft_type") != ONBOARDING_DRAFT_TYPE:
            return None
        return self._build_response(payload)

    async def list_open_choice_groups(
        self, owner_user_id: int, session: AsyncSession | None = None
    ) -> list[dict]:
        """List all open onboarding choice groups."""
        from backend.database.model import GenerativeDraftModel
        result = await session.execute(
            select(GenerativeDraftModel)
            .where(
                GenerativeDraftModel.draft_type == ONBOARDING_DRAFT_TYPE,
                GenerativeDraftModel.owner_user_id == owner_user_id
            )
        )
        groups = []
        for draft in result.scalars().all():
            payload = draft.payload
            if payload.get("status") == "open":
                groups.append(self._build_response(payload))
        return groups

    async def accept_choice(
        self,
        group_id: str,
        choice_id: str,
        session: AsyncSession | None = None,
    ) -> dict:
        """接受创建前候选：初始化项目并把候选内容写入新的可编辑分支。

        草稿解析由原子认领约束：接受与暂缓争用同一草稿时只有一个会建项；同一候选的
        等价请求收敛到原成功，不同候选或相反类别得到明确冲突。
        """
        from backend.api.modules.project_lifecycle.application.creation_claim import (
            RESOLUTION_ACCEPTED,
            claim_creation_draft,
            creation_resolution_hook,
            load_draft,
            save_draft_payload,
        )
        from backend.api.modules.project_lifecycle.application.provision_service import (
            ProjectProvisionService,
            ProvisionProjectCommand,
            provision_actor,
            provision_result_payload,
        )
        from backend.application.operations import register_finalize_hook

        owner_user_id = provision_actor(session)

        def require_candidate(payload: dict | None) -> None:
            for c in (payload or {}).get("choices") or []:
                if c.get("id") == choice_id:
                    return
            raise ValueError("choice_not_found")

        # 认领先于读取载荷：写事务已确定，草稿状态与候选引用都在同一权威快照内判定。
        resolution = await claim_creation_draft(
            session,
            group_id,
            owner_user_id,
            kind=RESOLUTION_ACCEPTED,
            subject_id=choice_id,
            kind_conflict_code="choice_group_already_deferred",
            verify_subject=require_candidate,
        )
        if resolution is not None:
            return dict(resolution.result)

        draft_type, payload = await load_draft(session, group_id, owner_user_id)
        if draft_type != ONBOARDING_DRAFT_TYPE:
            raise ValueError("invalid_onboarding_draft_type")

        if payload.get("status") != "open":
            raise ValueError("choice_group_not_open")

        target_choice = None
        for c in payload.get("choices", []):
            if c["id"] == choice_id:
                target_choice = c
                break
        if not target_choice:
            raise ValueError("choice_not_found")
        if target_choice.get("status") != "candidate":
            raise ValueError("choice_not_candidate")

        candidate = target_choice.get("payload") or {}
        project_preview = candidate.get("project_preview") or {}
        knowledge_workspace_id = candidate.get("knowledge_workspace_id")
        provisioned = await ProjectProvisionService().provision(
            ProvisionProjectCommand(
                name=project_preview.get("project_name") or "",
                description=project_preview.get("project_description") or "",
                initial_intent=(
                    candidate.get("user_requirements")
                    or payload.get("user_requirements", "")
                ),
                knowledge_refs=(
                    (knowledge_workspace_id,) if knowledge_workspace_id else ()
                ),
                initial_payload={
                    "actors": candidate.get("actors", []),
                    "features": candidate.get("features", []),
                },
            ),
            session,
        )
        result = provision_result_payload(provisioned)

        payload["status"] = "resolved"
        for c in payload.get("choices", []):
            if c["id"] == choice_id:
                c["status"] = "accepted"
            else:
                c["status"] = "rejected"
        payload["updated_at"] = time.time()
        payload["resolved_project_id"] = provisioned.project_public_id
        await save_draft_payload(session, group_id, owner_user_id, payload)
        register_finalize_hook(
            session,
            creation_resolution_hook(
                group_id,
                owner_user_id,
                kind=RESOLUTION_ACCEPTED,
                subject_id=choice_id,
                result=result,
            ),
        )
        return result

    async def discard_choice_group(
        self, group_id: str, owner_user_id: int, session: AsyncSession | None = None
    ) -> dict:
        """Discard an onboarding choice group without creating a project.

        终态判定与接受、暂缓共用同一事务顺序：先提交的接受或暂缓在这里得到明确冲突，
        后到的丢弃既不会覆盖已落地的终态，也不会留下额外写入。
        """
        # 已接受／已暂缓的候选组不能再被丢弃：终态只由第一次解析决定。
        from backend.api.modules.project_lifecycle.application.creation_claim import (
            require_unresolved_draft,
        )

        await require_unresolved_draft(session, group_id, owner_user_id)

        payload = await GenerativeDraftStore.get_draft(group_id, owner_user_id, session)
        payload["status"] = "discarded"
        for c in payload.get("choices", []):
            c["status"] = "discarded"
        payload["updated_at"] = time.time()

        await GenerativeDraftStore.save_draft(
            project_id=None,
            draft_id=group_id,
            draft_type=ONBOARDING_DRAFT_TYPE,
            payload=payload,
            owner_user_id=owner_user_id,
            session=session,
        )

        return {"message": "choice_group_discarded", "group_id": group_id}

    async def defer_choice_group(
        self,
        group_id: str,
        session: AsyncSession | None = None,
    ) -> dict:
        """暂缓创建前候选：建立同样的项目上下文，把候选迁入编辑分支的候选模型。

        暂缓与接受共用同一份认领；同一个候选组和迁移后的候选行都指向这次建立的
        编辑工作区，组上已选的知识同样绑定到新项目。
        """
        from backend.api.modules.project_lifecycle.application.creation_claim import (
            RESOLUTION_DEFERRED,
            claim_creation_draft,
            creation_resolution_hook,
            load_draft,
            save_draft_payload,
        )
        from backend.api.modules.project_lifecycle.application.provision_service import (
            ProjectProvisionService,
            ProvisionProjectCommand,
            provision_actor,
            provision_result_payload,
        )
        from backend.application.operations import register_finalize_hook

        owner_user_id = provision_actor(session)
        draft_type, payload = await load_draft(session, group_id, owner_user_id)
        if draft_type != ONBOARDING_DRAFT_TYPE:
            raise ValueError("invalid_onboarding_draft_type")

        resolution = await claim_creation_draft(
            session,
            group_id,
            owner_user_id,
            kind=RESOLUTION_DEFERRED,
            kind_conflict_code="choice_group_already_accepted",
        )
        if resolution is not None:
            return dict(resolution.result)

        if payload.get("status") != "open":
            raise ValueError("choice_group_not_open")

        knowledge_workspace_id = payload.get("knowledge_workspace_id")
        provisioned = await ProjectProvisionService().provision(
            ProvisionProjectCommand(
                name=_deferred_project_name(payload),
                description="",
                initial_intent=payload.get("user_requirements", ""),
                knowledge_refs=(
                    (knowledge_workspace_id,) if knowledge_workspace_id else ()
                ),
            ),
            session,
        )
        result = provision_result_payload(provisioned)

        group = await self._create_migrated_choice_group(
            group_id,
            payload,
            project_public_id=provisioned.project_public_id,
            workspace_id=provisioned.editable_workspace_id,
            session=session,
        )
        await self._create_migrated_choices(
            group,
            payload.get("choices", []),
            workspace_id=provisioned.editable_workspace_id,
            session=session,
        )

        payload["status"] = "deferred"
        payload["updated_at"] = time.time()
        payload["deferred_project_id"] = provisioned.project_public_id
        payload["migrated_choice_group_id"] = group.id
        await save_draft_payload(session, group_id, owner_user_id, payload)
        register_finalize_hook(
            session,
            creation_resolution_hook(
                group_id,
                owner_user_id,
                kind=RESOLUTION_DEFERRED,
                subject_id=None,
                result=result,
            ),
        )
        return result

    @staticmethod
    async def _create_migrated_choice_group(
        group_id: str,
        payload: dict,
        *,
        project_public_id: str,
        workspace_id: int,
        session: AsyncSession | None,
    ) -> ChoiceGroupModel:
        from backend.database.model import ProjectModel

        project_id_internal = (
            await session.execute(
                select(ProjectModel.id).where(
                    ProjectModel.public_id == project_public_id
                )
            )
        ).scalar_one()
        group = ChoiceGroupModel(
            project_id=project_id_internal,
            workspace_id=workspace_id,
            status="open",
            selection_mode="single",
            generation_type="project_creation",
            target={
                "source": "onboarding_defer",
                "onboarding_choice_group_id": group_id,
            },
            context_hash=payload.get("context_hash"),
            origin_endpoint="/api/project_creation_choice_groups/defer",
            candidate_count=payload.get("candidate_count"),
            success_count=payload.get("success_count"),
            failure_count=payload.get("failure_count"),
            status_detail={
                **(payload.get("status_detail") or {}),
                "migrated_from_onboarding": True,
                "onboarding_choice_group_id": group_id,
            },
        )
        session.add(group)
        await session.flush()
        return group

    @staticmethod
    async def _create_migrated_choices(
        group: ChoiceGroupModel,
        candidates: list[dict],
        *,
        workspace_id: int,
        session: AsyncSession | None,
    ) -> list[ChoiceModel]:
        choices = []
        for candidate in candidates:
            choice = ChoiceModel(
                choice_group_id=group.id,
                workspace_id=workspace_id,
                title=candidate.get("title", ""),
                rationale=candidate.get("rationale", ""),
                status=candidate.get("status", "candidate"),
                patch={},
                impact_preview=None,
                payload=candidate.get("payload") or {},
                draft_type=candidate.get("draft_type", "project_creation"),
                apply_mode=candidate.get("apply_mode", "draft_payload"),
                preview=candidate.get("preview") or {},
                score=candidate.get("score"),
                error=candidate.get("error"),
                strategy_id=candidate.get("strategy_id"),
                strategy_label=candidate.get("strategy_label"),
            )
            session.add(choice)
            choices.append(choice)
        await session.flush()
        return choices

    # ── Helpers ─────────────────────────────────────────────────

    @staticmethod
    def _build_response(payload: dict) -> dict:
        """Convert the stored payload dict into an API response."""
        return {
            "id": payload.get("choice_group_id", ""),
            "status": payload.get("status", "open"),
            "generation_type": payload.get("generation_type", "project_creation"),
            "user_requirements": payload.get("user_requirements", ""),
            "candidate_count": payload.get("candidate_count"),
            "success_count": payload.get("success_count"),
            "failure_count": payload.get("failure_count"),
            "status_detail": payload.get("status_detail"),
            "context_hash": payload.get("context_hash"),
            "created_at": payload.get("created_at"),
            "updated_at": payload.get("updated_at"),
            "resolved_project_id": payload.get("resolved_project_id"),
            "choices": [
                {
                    "id": c.get("id", ""),
                    "title": c.get("title", ""),
                    "rationale": c.get("rationale", ""),
                    "status": c.get("status", ""),
                    "draft_type": c.get("draft_type", "project_creation"),
                    "apply_mode": c.get("apply_mode", "draft_payload"),
                    "payload": c.get("payload", {}),
                    "preview": c.get("preview", {}),
                    "score": c.get("score"),
                    "comparison_summary": c.get("comparison_summary", ""),
                    "error": c.get("error"),
                }
                for c in payload.get("choices", [])
            ],
        }
