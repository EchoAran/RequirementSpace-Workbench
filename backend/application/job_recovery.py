from sqlalchemy import select, update

from backend.database.model import (
    BranchWorkspaceModel,
    GenerativeDraftModel,
    PerceptionJobModel,
    PreviewShadowDraftModel,
    PrototypePreviewModel,
)


async def recover_interrupted_jobs(session_factory) -> dict[str, int]:
    """Mark in-process work that cannot survive a restart as terminal."""
    async with session_factory() as session:
        # Kano generation/regeneration runs in the API process. At startup no
        # such in-process task can still be alive (single-process deployment
        # boundary; shared multi-worker deployments need an external lease).
        # End publication eligibility without touching formal decisions or
        # drafts, and without writing activity/revision through user actions.
        interrupted_kano_runs = (
            await session.execute(
                select(BranchWorkspaceModel.kano_generation_run_id).where(
                    BranchWorkspaceModel.kano_generation_status == "generating",
                    BranchWorkspaceModel.kano_generation_run_id.is_not(None),
                )
            )
        ).scalars().all()
        if interrupted_kano_runs:
            from backend.api.modules.decision_workflow.public import GenerativeDraftStore

            interrupted = set(interrupted_kano_runs)
            draft_rows = (
                await session.execute(
                    select(GenerativeDraftModel).where(
                        GenerativeDraftModel.resolution_payload.is_not(None)
                    )
                )
            ).scalars().all()
            for draft_row in draft_rows:
                meta = dict(draft_row.resolution_payload or {})
                if meta.get(GenerativeDraftStore.SCOPE_RUN_KEY) in interrupted:
                    meta.pop(GenerativeDraftStore.SCOPE_RUN_KEY, None)
                    draft_row.resolution_payload = meta or None
        kano_generation = await session.execute(
            update(BranchWorkspaceModel)
            .where(BranchWorkspaceModel.kano_generation_status == "generating")
            .values(kano_generation_status="failed", kano_generation_run_id=None)
        )
        prototype = await session.execute(
            update(PrototypePreviewModel)
            .where(PrototypePreviewModel.status == "generating")
            .values(status="failed", error_message="interrupted_after_restart")
        )
        perception = await session.execute(
            update(PerceptionJobModel)
            .where(PerceptionJobModel.status == "running")
            .values(status="failed", error_message="interrupted_after_restart")
        )
        shadow = await session.execute(
            update(PreviewShadowDraftModel)
            .where(PreviewShadowDraftModel.status == "generating")
            .values(status="failed", error_message="interrupted_after_restart")
        )
        await session.commit()
        return {
            "prototype": prototype.rowcount or 0,
            "perception": perception.rowcount or 0,
            "shadow": shadow.rowcount or 0,
            "kano_generation": kano_generation.rowcount or 0,
        }
