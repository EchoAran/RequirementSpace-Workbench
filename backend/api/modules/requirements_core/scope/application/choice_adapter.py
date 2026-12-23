from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.modules.decision_workflow.ports.ports import (
    BaseGenerationChoiceAdapter,
    CandidateContext,
    GenerationCandidate,
)
from backend.api.modules.requirements_core.ports import get_scope_generation_service


class ScopeGenerationChoiceAdapter(BaseGenerationChoiceAdapter):
    """Generates multiple scope/Kano candidates for features."""

    generation_type = "scope"

    def __init__(self):
        self._service = get_scope_generation_service()

    async def prepare_materialized_input(self, context: CandidateContext) -> object | None:
        """Load the scope input in a short independent read session.

        Candidate tasks never share or rollback the caller's AsyncSession.
        """
        if context.session is None or context.project_id is None or context.workspace_id is None:
            raise ValueError("scope_input_context_missing")
        bind = context.session.bind
        if bind is None:
            raise ValueError("scope_input_session_unbound")
        database = getattr(getattr(bind, "url", None), "database", None)
        if database in (None, "", ":memory:"):
            # In-memory SQLite (especially StaticPool) owns one connection;
            # opening a second session would nest BEGIN on that connection.
            # Reading sequentially on the caller session still happens before
            # the concurrent fan-out and never calls rollback on it.
            return await self._service._load_generation_input(
                project_id=context.project_id,
                session=context.session,
                workspace_id=context.workspace_id,
            )
        async with AsyncSession(bind=bind, expire_on_commit=False) as read_session:
            return await self._service._load_generation_input(
                project_id=context.project_id,
                session=read_session,
                workspace_id=context.workspace_id,
            )

    async def generate_candidate(self, context: CandidateContext) -> GenerationCandidate:
        """Generate one scope/Kano candidate."""
        # Full scope can be heavy; limit to 2 candidates
        from backend.api.modules.decision_workflow.ports.ports import build_strategy_feedback
        strategy_hint = build_strategy_feedback(context, "生成范围分析")
        feedback = context.user_feedback or ""
        combined = f"{strategy_hint}\n{feedback}".strip()

        generation_input = context.materialized_input
        if generation_input is None:
            generation_input = await self.prepare_materialized_input(context)
        draft_payload, response_payload = await self._service._generate_preview(
            generation_input,
            combined,
        )

        scopes = response_payload.get("scopes", [])

        # Build lightweight preview (omit base64 for candidate comparison)
        strat_lbl = context.strategy_label or context.strategy
        return GenerationCandidate(
            title=f"{strat_lbl} — {len(scopes)} 项范围决策",
            rationale=f"按 {strat_lbl} 策略生成的范围分析",
            payload=draft_payload,
            preview={
                "scope_count": len(scopes),
                "scopes": [
                    {
                        "feature_name": s.get("feature_name", ""),
                        "scope_status": s.get("scope_status", ""),
                        "reason": s.get("reason", "")[:200],
                        "kano_category": s.get("kano_category", ""),
                    }
                    for s in scopes
                ],
            },
            draft_type="scope",
            apply_mode="draft_payload",
            comparison_summary=self._make_comparison_summary(strat_lbl, scopes),
            apply_behavior="overwrite",
            apply_behavior_description="此方案将替换当前范围决策",
            strategy_id=context.strategy_id,
            strategy_label=context.strategy_label,
        )

    async def apply_candidate(self, payload: dict, session, **kwargs) -> dict:
        workspace_id = kwargs["workspace_id"]
        result = await self._service._persist_scope_generation_draft(
            draft=payload, session=session, workspace_id=workspace_id,
        )
        # Update Kano Status to generated (completed)
        from backend.database.model import BranchWorkspaceModel
        ws = await session.get(BranchWorkspaceModel, workspace_id)
        if ws:
            ws.kano_status = "generated"

        from backend.api.modules.requirements_core.public import get_notifier
        await get_notifier().mark_stale(
            project_id=payload["project_id"],
            stages={"scope"},
            perception_kinds={"SCOPE"},
            session=session,
            workspace_id=workspace_id,
        )
        return result

    def is_duplicate(self, candidate: GenerationCandidate, existing: list[GenerationCandidate]) -> bool:
        def _scope_keys(c: GenerationCandidate) -> frozenset:
            return frozenset(
                (s.get("feature_id"), s.get("scope_status"))
                for s in (c.payload or {}).get("scopes", [])
            )
        return any(_scope_keys(e) == _scope_keys(candidate) for e in existing)

    async def is_context_stale(self, choice, session) -> tuple[bool, str | None]:
        from backend.database.model import FeatureModel
        payload = choice.payload or {}
        for s in payload.get("scopes", []):
            fid = s.get("feature_id")
            if fid:
                feature = await session.get(FeatureModel, fid)
                if not feature:
                    return True, f"功能（id={fid}）已被删除，此候选可能不适用"
        return False, None

    @staticmethod
    def _make_comparison_summary(strategy, scopes):
        descriptions = {
            "balanced": "范围划分均衡",
            "comprehensive": "全面范围分析",
            "minimal": "核心范围定义",
            "risk_averse": "保守范围",
            "workflow_first": "流程驱动范围",
        }
        desc = descriptions.get(strategy, strategy)
        current = sum(1 for s in scopes if s.get("scope_status") == "current")
        postponed = sum(1 for s in scopes if s.get("scope_status") == "postponed")
        excluded = sum(1 for s in scopes if s.get("scope_status") == "exclude")
        return f"{desc}：{len(scopes)} 项（当前={current}, 推迟={postponed}, 不纳入={excluded}）"
