from sqlalchemy import select

from backend.application.background import BackgroundTaskScheduler

from backend.api.modules.diagnosis_quality.perception.application.invalidation import (
    mark_perception_jobs_stale,
)
from backend.api.modules.diagnosis_quality.perception.application.job import (
    PerceptionJobService,
)
from backend.core.suggestions import (
    HowSuggestionPolicy,
    ScopeSuggestionPolicy,
    WhatSuggestionPolicy,
)
from backend.schemas import NextSuggestion


class NextSuggestionService:
    def __init__(self):
        self._policies = {
            "what": WhatSuggestionPolicy(),
            "how": HowSuggestionPolicy(),
            "scope": ScopeSuggestionPolicy(),
        }
        self._perception_job_service = PerceptionJobService()

    async def _build_preview_suggestion(
        self,
        project_id: int,
        public_project_id: str,
        session,
    ) -> dict:
        await self._ensure_project_exists(project_id, session)
        return NextSuggestion(
            sourceType="predefined",
            code="PREVIEW_READY",
            title="查看预览",
            description="当前已处于预览阶段。",
            action={
                "kind": "navigate",
                "route": f"/projects/{public_project_id}/preview",
            },
        ).to_dict()

    async def _replace_transition_suggestion(
        self,
        suggestion,
        *,
        project_id: int,
        stage: str,
        session,
        background_tasks: BackgroundTaskScheduler | None,
        public_project_id: str,
        include_perception: bool,
        transition_code: str | None,
        workspace_id: int,
    ):
        if not include_perception and suggestion.code == transition_code:
            active_slot = (
                await self._perception_job_service
                .get_active_slot_suggestion(
                    project_id=project_id,
                    stage=stage,
                    session=session,
                    public_project_id=public_project_id,
                    workspace_id=workspace_id,
                )
            )
            if active_slot is not None:
                suggestion = active_slot
        if (
            include_perception
            and stage == "what"
            and suggestion.code == "ENTER_HOW"
        ):
            perception = (
                await self._perception_job_service
                .get_next_what_suggestion(
                    project_id=project_id,
                    session=session,
                    background_tasks=background_tasks,
                    public_project_id=public_project_id,
                    workspace_id=workspace_id,
                )
            )
            if perception is not None:
                suggestion = perception
        if (
            include_perception
            and stage == "how"
            and suggestion.code == "ENTER_SCOPE"
        ):
            perception = (
                await self._perception_job_service
                .get_next_how_suggestion(
                    project_id=project_id,
                    session=session,
                    background_tasks=background_tasks,
                    public_project_id=public_project_id,
                    workspace_id=workspace_id,
                )
            )
            if perception is not None:
                suggestion = perception
        return suggestion

    @staticmethod
    def _assert_public_project_id(
        suggestion: dict | None,
        project_id: int,
    ) -> None:
        if not suggestion or not isinstance(suggestion.get("action"), dict):
            return
        action = suggestion["action"]
        route = action.get("route")
        if isinstance(route, str) and (
            f"/projects/{project_id}/" in route
            or route.endswith(f"/projects/{project_id}")
        ):
            raise AssertionError(
                f"Internal integer project ID {project_id} "
                f"leaked in route: {route}"
            )
        payload = action.get("payload")
        if isinstance(payload, dict):
            value = payload.get("project_id")
            if value == project_id or value == str(project_id):
                raise AssertionError(
                    f"Internal integer project ID {project_id} "
                    f"leaked in payload: {payload}"
                )

    async def _build_policy_suggestion(
        self,
        policy,
        *,
        project_id: int,
        stage: str,
        session,
        background_tasks: BackgroundTaskScheduler | None,
        public_project_id: str,
        include_perception: bool,
        workspace_id: int,
    ) -> dict | None:
        suggestion = await policy.get_next(
            project_id=project_id,
            session=session,
            public_project_id=public_project_id,
            workspace_id=workspace_id,
        )
        transition_code = {
            "what": "ENTER_HOW",
            "how": "ENTER_SCOPE",
            "scope": "ENTER_PREVIEW",
        }.get(stage)
        suggestion = await self._replace_transition_suggestion(
            suggestion,
            project_id=project_id,
            stage=stage,
            session=session,
            background_tasks=background_tasks,
            public_project_id=public_project_id,
            include_perception=include_perception,
            transition_code=transition_code,
            workspace_id=workspace_id,
        )
        if (
            suggestion.code == transition_code
            and await self._is_stage_advanced(stage, session, workspace_id=workspace_id)
        ):
            return None
        result = suggestion.to_dict()
        self._assert_public_project_id(result, project_id)
        return result

    async def get_next_suggestion(
        self,
        project_id: int,
        stage: str,
        session,
        workspace_id: int,
        background_tasks: BackgroundTaskScheduler | None = None,
        public_project_id: str | None = None,
        include_perception: bool = False,
    ) -> dict:
        stage = self._normalize_stage(stage)
        pub_id = public_project_id or str(project_id)

        if not await self._is_stage_visible(stage, session, workspace_id=workspace_id):
            return {
                "project_id": pub_id,
                "stage": stage,
                "suggestion": self._build_locked_stage_suggestion(
                    project_id=project_id,
                    stage=stage,
                    public_project_id=pub_id,
                ).to_dict(),
            }

        policy = self._policies.get(stage)

        if policy is None:
            suggestion = await self._build_preview_suggestion(
                project_id,
                pub_id,
                session,
            )
        else:
            suggestion = await self._build_policy_suggestion(
                policy,
                project_id=project_id,
                stage=stage,
                session=session,
                background_tasks=background_tasks,
                public_project_id=pub_id,
                include_perception=include_perception,
                workspace_id=workspace_id,
            )

        return {
            "project_id": pub_id,
            "stage": stage,
            "suggestion": suggestion,
        }

    async def rediagnose_next_suggestion(
        self,
        project_id: int,
        stage: str,
        session,
        workspace_id: int,
        background_tasks: BackgroundTaskScheduler | None = None,
        public_project_id: str | None = None,
    ) -> dict:
        stage = self._normalize_stage(stage)
        await self._ensure_project_exists(project_id, session)
        pub_id = public_project_id or str(project_id)
        import uuid

        session.info["perception_execution_ref"] = uuid.uuid4().hex

        if not await self._is_stage_visible(stage, session, workspace_id=workspace_id):
            return {
                "project_id": pub_id,
                "stage": stage,
                "suggestion": self._build_locked_stage_suggestion(
                    project_id=project_id,
                    stage=stage,
                    public_project_id=pub_id,
                ).to_dict(),
            }

        # A manual "rediagnose" must not reuse a previous AI perception slot.
        # Clear the current stage cache first; normal next-suggestion reads can
        # still reuse cache through get_next_suggestion().
        await mark_perception_jobs_stale(
            project_id=project_id,
            stages={stage},
            session=session,
            workspace_id=workspace_id,
        )
        await session.flush()

        return await self.get_next_suggestion(
            project_id=project_id,
            stage=stage,
            session=session,
            background_tasks=background_tasks,
            public_project_id=pub_id,
            include_perception=True,
            workspace_id=workspace_id,
        )

    async def get_rediagnose_status(
        self,
        project_id: int,
        stage: str,
        session,
        workspace_id: int,
        public_project_id: str | None = None,
        execution_ref: str | None = None,
    ) -> dict:
        """只读重诊断状态；不启动任务、不调用模型、不写 slot。"""
        stage = self._normalize_stage(stage)
        await self._ensure_project_exists(project_id, session)
        pub_id = public_project_id or str(project_id)
        if not await self._is_stage_visible(stage, session, workspace_id=workspace_id):
            return {
                "project_id": pub_id,
                "stage": stage,
                "suggestion": self._build_locked_stage_suggestion(
                    project_id=project_id,
                    stage=stage,
                    public_project_id=pub_id,
                ).to_dict(),
            }

        job = (
            await self._perception_job_service._load_execution_job(
                project_id=project_id,
                stage=stage,
                session=session,
                workspace_id=workspace_id,
                execution_ref=execution_ref,
            )
            if execution_ref
            else await self._perception_job_service._load_latest_stage_job(
                project_id=project_id,
                stage=stage,
                session=session,
                workspace_id=workspace_id,
            )
        )
        if execution_ref and await self._perception_job_service._execution_invalidated(
            project_id=project_id,
            stage=stage,
            session=session,
            workspace_id=workspace_id,
            execution_ref=execution_ref,
        ):
            suggestion = NextSuggestion(
                sourceType="perception_slot",
                code="PERCEPTION_INVALIDATED",
                title="诊断已失效",
                description="输入已更新，本次诊断执行已失效，请重新诊断。",
                status="failed",
                action={"kind": "rediagnose", "stage": stage},
            )
        elif job is None or job.status == "not_started":
            suggestion = NextSuggestion(
                sourceType="perception_slot",
                code="PERCEPTION_IDLE",
                title="尚未开始诊断",
                description="使用显式重诊断开始感知。",
                status="idle",
                action={"kind": "rediagnose", "stage": stage},
            )
        elif job.status == "stale":
            suggestion = NextSuggestion(
                sourceType="perception_slot",
                code="PERCEPTION_INVALIDATED",
                title="诊断已失效",
                description="输入已更新，本次诊断执行已失效，请重新诊断。",
                status="failed",
                action={"kind": "rediagnose", "stage": stage},
            )
        elif job.status == "failed":
            suggestion = self._perception_job_service._build_failed_suggestion(job)
        elif job.status == "done_with_slot":
            suggestion = self._perception_job_service._build_slot_suggestion(
                project_id=project_id,
                job=job,
                public_project_id=pub_id,
            )
        elif job.status == "done_empty":
            suggestion = NextSuggestion(
                sourceType="perception_slot",
                code="PERCEPTION_DONE_EMPTY",
                title="诊断已完成",
                description="当前没有需要补充的感知槽位。",
                status="ready",
                action={"kind": "rediagnose", "stage": stage},
            )
        else:
            suggestion = self._perception_job_service._build_running_suggestion(job)

        return {
            "project_id": pub_id,
            "stage": stage,
            "suggestion": suggestion.to_dict(),
        }

    @staticmethod
    def _normalize_stage(stage: str) -> str:
        normalized_stage = stage.strip().lower()

        if normalized_stage not in {
            "what",
            "how",
            "scope",
            "preview",
        }:
            raise ValueError("invalid_stage")

        return normalized_stage

    @staticmethod
    async def _ensure_project_exists(project_id: int, session) -> None:
        from backend.database.model import ProjectModel

        project_result = await session.execute(
            select(ProjectModel.id).where(ProjectModel.id == project_id)
        )

        if project_result.scalar_one_or_none() is None:
            raise ValueError("project_not_found")

    @staticmethod
    async def _is_stage_visible(
        stage: str,
        session,
        workspace_id: int,
    ) -> bool:
        from backend.database.model import BranchWorkspaceModel

        ws_res = await session.execute(
            select(BranchWorkspaceModel.unlocked_stages).where(
                BranchWorkspaceModel.id == workspace_id,
            )
        )
        unlocked_text = ws_res.scalar_one_or_none()
        if unlocked_text is None:
            raise ValueError("workspace_not_found")

        return NextSuggestionService._is_stage_unlocked_for_detection(
            stage=stage,
            unlocked_stages=unlocked_text,
        )

    @staticmethod
    def _is_stage_unlocked_for_detection(
        stage: str,
        unlocked_stages: str,
    ) -> bool:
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
        return stage == "preview"

    @staticmethod
    async def _is_stage_advanced(
        stage: str,
        session,
        workspace_id: int,
    ) -> bool:
        next_stage_map = {
            "what": "how",
            "how": "scope",
            "scope": "preview",
        }
        next_stage = next_stage_map.get(stage)
        if not next_stage:
            return False

        from backend.database.model import BranchWorkspaceModel

        ws_res = await session.execute(
            select(BranchWorkspaceModel.unlocked_stages).where(
                BranchWorkspaceModel.id == workspace_id,
            )
        )
        unlocked_text = ws_res.scalar_one_or_none()
        if unlocked_text is None:
            raise ValueError("workspace_not_found")
        unlocked = {
            item.strip() for item in unlocked_text.split(",") if item.strip()
        }
        return next_stage in unlocked

    @staticmethod
    def _build_locked_stage_suggestion(
        project_id: int,
        stage: str,
        public_project_id: str | None = None,
    ) -> NextSuggestion:
        previous_stage = {
            "how": "what",
            "scope": "how",
            "preview": "scope",
        }.get(stage, "what")

        pub_id = public_project_id or str(project_id)

        return NextSuggestion(
            sourceType="predefined",
            code="STAGE_LOCKED",
            title="阶段尚未解锁",
            description="请先完成并确认上一阶段，再进行当前阶段的感知与建议。",
            status="blocked",
            action={
                "kind": "navigate",
                "route": f"/projects/{pub_id}/{previous_stage}",
            },
        )
