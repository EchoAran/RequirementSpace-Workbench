from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import uuid4

from sqlalchemy import select

from backend.core.generators.scopes_generator import (
    ScopesGenerator,
    ScopesGeneratorInput,
)
from backend.core.notifier import get_notifier
from backend.schemas import FeatureNode

from backend.api.modules.requirements_core.generation_context import (
    load_generation_project_public_id,
)

from .scope_generation_context import load_scope_generation_context


@dataclass(frozen=True)
class ScopeGenerationInput:
    """进入外部生成前物化完成的输入，不再持有数据库连接。"""

    project_id: int
    user_requirements: str
    feature_nodes: list[FeatureNode]
    leaf_feature_nodes: list[FeatureNode]


class ScopeGenerationRunInvalidated(ValueError):
    """A discarded/adopted/superseded draft run cannot publish its result."""

    def __init__(self) -> None:
        super().__init__("generation_run_invalidated")


class ScopeGenerationService:
    _valid_scope_statuses = {
        "CURRENT",
        "POSTPONED",
        "EXCLUDE",
        "current",
        "postponed",
        "exclude",
    }

    def __init__(self):
        self._scopes_generator = ScopesGenerator()

    async def _start_kano_generation(
        self,
        session,
        workspace_id: int,
        draft_id: str,
        *,
        owner_user_id: int | None = None,
        project_id: int | None = None,
        bind_existing_draft: bool = False,
    ) -> str:
        from backend.database.model import BranchWorkspaceModel

        ws = (
            await session.execute(
                select(BranchWorkspaceModel)
                .where(BranchWorkspaceModel.id == workspace_id)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if ws is None:
            raise ValueError("project_not_found")
        run_id = uuid4().hex
        if bind_existing_draft:
            from backend.api.modules.decision_workflow.public import GenerativeDraftStore

            if project_id is None or owner_user_id is None or not await GenerativeDraftStore.bind_generation_run(
                draft_id=draft_id,
                owner_user_id=owner_user_id,
                project_id=project_id,
                run_id=run_id,
                session=session,
            ):
                raise ValueError("draft_not_found")
        ws.kano_generation_status = "generating"
        ws.kano_generation_run_id = run_id
        ws.kano_generation_draft_id = draft_id
        return run_id

    @staticmethod
    async def _finish_kano_generation(
        session, workspace_id: int, draft_id: str, run_id: str,
    ) -> bool:
        """Mark this run ready only if it still owns the workspace run.

        Formal ``kano_status`` is never read or restored here: a user may have
        skipped, reset, or adopted a scope result while generation was running.
        """
        from backend.database.model import BranchWorkspaceModel

        ws = (
            await session.execute(
                select(BranchWorkspaceModel)
                .where(BranchWorkspaceModel.id == workspace_id)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if (
            ws is None
            or ws.kano_generation_run_id != run_id
            or ws.kano_generation_draft_id != draft_id
        ):
            return False
        ws.kano_generation_status = "draft_ready"
        ws.kano_generation_run_id = None
        return True

    @staticmethod
    async def _fail_kano_generation(
        session, workspace_id: int, draft_id: str, run_id: str,
        *, clear_draft_run: bool = False,
    ) -> None:
        from backend.database.model import BranchWorkspaceModel

        ws = (
            await session.execute(
                select(BranchWorkspaceModel)
                .where(BranchWorkspaceModel.id == workspace_id)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if (
            ws is not None
            and ws.kano_generation_run_id == run_id
            and ws.kano_generation_draft_id == draft_id
        ):
            ws.kano_generation_status = "failed"
            ws.kano_generation_run_id = None
        if clear_draft_run:
            from backend.api.modules.decision_workflow.public import GenerativeDraftStore

            await GenerativeDraftStore.clear_generation_run_if_owned(
                draft_id=draft_id,
                run_id=run_id,
                session=session,
            )

    async def create_draft(
        self,
        project_id: int,
        owner_user_id: int,
        session,
        branch_name: str | None = None,
        head_commit_id: str | None = None,
        *,
        workspace_id: int,
        commit_stage: Callable[[], Awaitable[None]],
        authorize_publish: Callable[[], Awaitable[None]] | None = None,
    ) -> dict:
        from backend.database.model import BranchWorkspaceModel

        # 阶段 1：只写生成运行状态，正式 kano_status 保持不变；物化输入后释放连接。
        draft_id = uuid4().hex
        run_id = await self._start_kano_generation(session, workspace_id, draft_id)
        generation_input = await self._load_generation_input(
            project_id=project_id,
            session=session,
            workspace_id=workspace_id,
        )
        await session.flush()
        await commit_stage()

        try:
            # 阶段 2：不持有数据库连接执行外部生成。
            draft_payload, response_payload = await self._generate_preview(
                generation_input=generation_input,
                user_feedback=None,
            )
            if authorize_publish is not None:
                await authorize_publish()

            draft_payload["draft_id"] = draft_id
            draft_payload["workspace_id"] = workspace_id
            draft_payload["branch_name"] = branch_name
            draft_payload["head_commit_id"] = head_commit_id
            response_payload["draft_id"] = draft_id
            response_payload["branch_name"] = branch_name
            response_payload["head_commit_id"] = head_commit_id

            from backend.api.modules.decision_workflow.public import GenerativeDraftStore
            ws_res = await session.execute(
                select(BranchWorkspaceModel)
                .where(BranchWorkspaceModel.id == workspace_id)
                .execution_options(populate_existing=True)
            )
            ws = ws_res.scalar_one_or_none()
            owned_run = (
                ws is not None
                and ws.kano_generation_draft_id == draft_id
                and ws.kano_generation_run_id == run_id
            )
            same_draft_superseded = (
                ws is not None
                and ws.kano_generation_draft_id == draft_id
                and ws.kano_generation_run_id != run_id
            )
            if not same_draft_superseded:
                await GenerativeDraftStore.save_draft(
                    project_id=project_id,
                    draft_id=draft_id,
                    draft_type="scope",
                    payload=draft_payload,
                    owner_user_id=owner_user_id,
                    session=session,
                )
            if owned_run:
                await self._finish_kano_generation(session, workspace_id, draft_id, run_id)
            elif same_draft_superseded:
                raise ValueError("stale_kano_generation")

            await session.flush()

            response_payload["project_id"] = await load_generation_project_public_id(
                session, project_id
            )
            return response_payload
        except Exception:
            # 失败状态由独立的短事务保存，不提交生成结果或任何部分写入。
            await session.rollback()
            await self._fail_kano_generation(session, workspace_id, draft_id, run_id)
            await session.flush()
            await commit_stage()
            raise

    async def regenerate_draft(
        self,
        draft_id: str,
        owner_user_id: int,
        user_feedback: str | None,
        session,
        *,
        commit_stage: Callable[[], Awaitable[None]],
        authorize_publish: Callable[[], Awaitable[None]] | None = None,
    ) -> dict:
        draft = await self._get_draft(draft_id, owner_user_id, session)
        project_id = draft["project_id"]
        workspace_id = draft.get("workspace_id")
        if workspace_id is None:
            raise ValueError("project_not_found")

        # 阶段 1：只写生成运行状态，正式 kano_status 保持不变。
        run_id = await self._start_kano_generation(
            session,
            workspace_id,
            draft_id,
            owner_user_id=owner_user_id,
            project_id=project_id,
            bind_existing_draft=True,
        )
        generation_input = await self._load_generation_input(
            project_id=project_id,
            session=session,
            workspace_id=workspace_id,
        )
        await session.flush()
        await commit_stage()

        try:
            # 阶段 2：不持有数据库连接执行外部生成。
            draft_payload, response_payload = await self._generate_preview(
                generation_input=generation_input,
                user_feedback=user_feedback,
            )
            if authorize_publish is not None:
                await authorize_publish()

            draft_payload["draft_id"] = draft_id
            draft_payload["workspace_id"] = workspace_id
            draft_payload["branch_name"] = draft.get("branch_name")
            draft_payload["head_commit_id"] = draft.get("head_commit_id")
            response_payload["draft_id"] = draft_id
            response_payload["branch_name"] = draft.get("branch_name")
            response_payload["head_commit_id"] = draft.get("head_commit_id")

            from backend.api.modules.decision_workflow.public import GenerativeDraftStore
            from backend.database.model import BranchWorkspaceModel
            ws = (
                await session.execute(
                    select(BranchWorkspaceModel)
                    .where(BranchWorkspaceModel.id == workspace_id)
                    .execution_options(populate_existing=True)
                )
            ).scalar_one_or_none()
            owned_run = (
                ws is not None
                and ws.kano_generation_draft_id == draft_id
                and ws.kano_generation_run_id == run_id
            )
            updated = await GenerativeDraftStore.update_draft(
                project_id=project_id,
                draft_id=draft_id,
                draft_type="scope",
                payload=draft_payload,
                owner_user_id=owner_user_id,
                session=session,
                expected_run_id=run_id,
            )
            if not updated:
                raise ScopeGenerationRunInvalidated()
            if owned_run:
                await self._finish_kano_generation(session, workspace_id, draft_id, run_id)
            await session.flush()

            response_payload["project_id"] = await load_generation_project_public_id(
                session, project_id
            )
            return response_payload
        except ScopeGenerationRunInvalidated:
            # The draft was discarded/adopted/superseded while the model ran;
            # do not save anything or mutate the newer run/formal decision.
            await session.rollback()
            raise
        except Exception:
            # 失败状态由独立的短事务保存，不提交生成结果或任何部分写入。
            await session.rollback()
            await self._fail_kano_generation(
                session, workspace_id, draft_id, run_id, clear_draft_run=True,
            )
            await session.flush()
            await commit_stage()
            raise

    async def confirm_draft(
        self,
        draft_id: str,
        owner_user_id: int,
        session,
        branch_name: str | None = None,
        head_commit_id: str | None = None,
        *,
        workspace_id: int,
    ) -> dict:
        draft = await self._get_draft(draft_id, owner_user_id, session)
        project_id = draft["project_id"]

        draft_branch = draft.get("branch_name")
        if draft_branch and branch_name and draft_branch != branch_name:
            raise ValueError(f"draft_branch_mismatch: Draft created on branch '{draft_branch}' cannot be confirmed on '{branch_name}'")

        draft_commit = draft.get("head_commit_id")
        if draft_commit and head_commit_id and draft_commit != head_commit_id:
            raise ValueError("branch_drift_detected: Branch head commit has advanced since draft creation")

        result = await self._persist_scope_generation_draft(
            draft=draft,
            session=session,
            workspace_id=workspace_id,
        )
        await get_notifier().mark_stale(
            project_id=project_id,
            stages={"scope"},
            session=session,
            workspace_id=workspace_id,
        )

        from backend.database.model import BranchWorkspaceModel


        # 正式采纳写入 formal Kano 状态；若正在使用同一草稿，则使旧回调失效。
        ws_res = await session.execute(select(BranchWorkspaceModel).where(BranchWorkspaceModel.id == workspace_id))
        ws = ws_res.scalar_one_or_none()
        if ws:
            ws.kano_status = "generated"
            if ws.kano_generation_draft_id == draft_id:
                ws.kano_generation_status = None
                ws.kano_generation_run_id = None

        await session.flush()

        from backend.api.modules.decision_workflow.public import GenerativeDraftStore
        await GenerativeDraftStore.delete_draft(draft_id, owner_user_id, session)

        return result

    async def discard_draft(
        self,
        draft_id: str,
        owner_user_id: int,
        session,
    ) -> dict:
        from backend.database.model import BranchWorkspaceModel
        draft = None
        try:
            draft = await self._get_draft(draft_id, owner_user_id, session)
        except ValueError:
            pass

        if draft is not None and draft.get("workspace_id") is not None:
            workspace = await session.get(BranchWorkspaceModel, draft["workspace_id"])
            if workspace and workspace.kano_generation_draft_id == draft_id:
                # 只清理该草稿的临时运行状态，绝不改 formal kano_status。
                workspace.kano_generation_status = None
                workspace.kano_generation_run_id = None

        from backend.api.modules.decision_workflow.public import GenerativeDraftStore
        await GenerativeDraftStore.delete_draft(draft_id, owner_user_id, session)

        return {
            "draft_id": draft_id,
            "message": "draft_discarded",
        }

    async def _get_draft(
        self,
        draft_id: str,
        owner_user_id: int,
        session,
    ) -> dict:
        from backend.api.modules.decision_workflow.public import GenerativeDraftStore
        return await GenerativeDraftStore.get_draft(draft_id, owner_user_id, session)

    async def _load_generation_input(
        self,
        project_id: int,
        session,
        workspace_id: int,
    ) -> ScopeGenerationInput:
        (
            user_requirements,
            feature_nodes,
            leaf_feature_nodes,
        ) = await self._load_project_context(
            project_id=project_id,
            session=session,
            workspace_id=workspace_id,
        )
        return ScopeGenerationInput(
            project_id=project_id,
            user_requirements=user_requirements,
            feature_nodes=feature_nodes,
            leaf_feature_nodes=leaf_feature_nodes,
        )

    async def _generate_preview(
        self,
        generation_input: ScopeGenerationInput,
        user_feedback: str | None,
    ) -> tuple[dict, dict]:
        """纯生成核心：只产生结果，不访问数据库、不保存草稿。"""
        raw = await self._scopes_generator.generate(
            ScopesGeneratorInput(
                user_requirements=generation_input.user_requirements,
                features=generation_input.feature_nodes,
                user_feedback=user_feedback,
            )
        )

        scopes = self._normalize_generated_scopes(
            raw=raw,
            leaf_feature_nodes=generation_input.leaf_feature_nodes,
        )

        draft_payload = {
            "project_id": generation_input.project_id,
            "scopes": scopes,
        }

        response_payload = self._build_response_payload(
            project_id=generation_input.project_id,
            draft_payload=draft_payload,
            feature_nodes=generation_input.leaf_feature_nodes,
        )

        return draft_payload, response_payload

    @staticmethod
    async def _load_project_context(
        project_id: int,
        session,
        workspace_id: int,
    ) -> tuple[str, list[FeatureNode], list[FeatureNode]]:
        return await load_scope_generation_context(project_id, session, workspace_id=workspace_id)

    def _normalize_generated_scopes(
        self,
        raw: dict,
        leaf_feature_nodes: list[FeatureNode],
    ) -> list[dict]:
        raw_scopes = raw.get("scopes", [])

        if not raw_scopes:
            raise ValueError("empty_scopes")

        leaf_feature_map = {
            feature.featureId: feature
            for feature in leaf_feature_nodes
        }
        leaf_feature_ids = set(leaf_feature_map.keys())

        scopes_by_feature_id: dict[int, dict] = {}

        for item in raw_scopes:
            if not isinstance(item, dict):
                continue

            raw_fid = item.get("feature_id", item.get("featureId"))
            fid = None
            if raw_fid is not None:
                try:
                    fid = int(raw_fid)
                except (ValueError, TypeError):
                    fid = None

            if fid not in leaf_feature_ids:
                fname = str(item.get("feature_name", item.get("feature", ""))).strip().lower()
                for lf in leaf_feature_nodes:
                    if lf.featureName.strip().lower() == fname:
                        fid = lf.featureId
                        break

            if fid not in leaf_feature_ids:
                continue

            if fid in scopes_by_feature_id:
                continue

            scope_status = item.get(
                "scope_status",
                item.get("scopeStatus", item.get("scope")),
            )
            if not scope_status or str(scope_status).lower() not in self._valid_scope_statuses:
                scope_status = "current"

            reason = str(item.get("reason", item.get("reasons", "")) or "").strip()
            if not reason:
                reason = f"根据需求分析纳入规划范围：{leaf_feature_map[fid].featureName}"

            positive_summary = item.get(
                "positive_summary",
                item.get("positiveSummary"),
            )
            negative_summary = item.get(
                "negative_summary",
                item.get("negativeSummary"),
            )
            positive_picture_base64 = item.get(
                "positive_picture_base64",
                item.get("positivePictureBase64"),
            )
            negative_picture_base64 = item.get(
                "negative_picture_base64",
                item.get("negativePictureBase64"),
            )

            scopes_by_feature_id[fid] = {
                "feature_id": fid,
                "scope_status": str(scope_status).lower(),
                "reason": reason,
                "positive_summary": positive_summary,
                "negative_summary": negative_summary,
                "positive_picture_base64": positive_picture_base64,
                "negative_picture_base64": negative_picture_base64,
                "kano_category": item.get("kano_category", item.get("kanoCategory")),
                "kano_category_name": item.get("kano_category_name", item.get("kanoCategoryName")),
            }

        # Auto-fill any missing leaf features so LLM omissions never cause scope_feature_mismatch
        for lf in leaf_feature_nodes:
            if lf.featureId not in scopes_by_feature_id:
                scopes_by_feature_id[lf.featureId] = {
                    "feature_id": lf.featureId,
                    "scope_status": "current",
                    "reason": f"默认纳入当前规划范围：{lf.featureName}",
                    "positive_summary": None,
                    "negative_summary": None,
                    "positive_picture_base64": None,
                    "negative_picture_base64": None,
                    "kano_category": "O",
                    "kano_category_name": "一维属性",
                }

        # Preserve order of leaf_feature_nodes
        return [scopes_by_feature_id[lf.featureId] for lf in leaf_feature_nodes]

    @staticmethod
    def _build_response_payload(
        project_id: int,
        draft_payload: dict,
        feature_nodes: list[FeatureNode],
    ) -> dict:
        feature_name_map = {
            feature.featureId: feature.featureName
            for feature in feature_nodes
        }

        return {
            "project_id": project_id,
            "scopes": [
                {
                    "feature_id": item["feature_id"],
                    "feature_name": feature_name_map[item["feature_id"]],
                    "scope_status": item["scope_status"],
                    "reason": item["reason"],
                    "positive_summary": item.get("positive_summary"),
                    "negative_summary": item.get("negative_summary"),
                    "positive_picture_base64": item.get(
                        "positive_picture_base64"
                    ),
                    "negative_picture_base64": item.get(
                        "negative_picture_base64"
                    ),
                    "kano_category": item.get("kano_category"),
                    "kano_category_name": item.get("kano_category_name"),
                }
                for item in draft_payload["scopes"]
            ],
        }

    @staticmethod
    async def _persist_scope_generation_draft(
        draft: dict,
        session,
        workspace_id: int,
    ) -> dict:
        from backend.api.modules.requirements_core.application.operations import (
            apply_requirement_operations,
        )
        from backend.database.model import FeatureModel, ScopeModel

        project_id = draft["project_id"]
        scopes = draft["scopes"]
        feature_ids = {item["feature_id"] for item in scopes}

        feature_uuids = dict(
            (
                await session.execute(
                    select(FeatureModel.id, FeatureModel.logical_uuid).where(
                        FeatureModel.id.in_(feature_ids),
                        FeatureModel.workspace_id == workspace_id,
                    )
                )
            ).all()
        )
        missing = feature_ids - set(feature_uuids)
        if missing:
            raise ValueError("feature_not_found")

        existing = set(
            (
                await session.execute(
                    select(ScopeModel.feature_id)
                    .join(FeatureModel, ScopeModel.feature_id == FeatureModel.id)
                    .where(
                        ScopeModel.feature_id.in_(feature_ids),
                        FeatureModel.workspace_id == workspace_id,
                    )
                )
            ).scalars().all()
        )

        feature_ref = {
            feature_id: {"kind": "feature", "logical_uuid": logical_uuid}
            for feature_id, logical_uuid in feature_uuids.items()
        }
        operations: list[dict] = []
        for item in scopes:
            fields = {
                "status": item["scope_status"],
                "reason": item["reason"],
                "positive_summary": item.get("positive_summary") or "",
                "negative_summary": item.get("negative_summary") or "",
                # 空串表示清空既有图片，与草稿确认的覆盖语义一致。
                "positive_picture_base64": item.get("positive_picture_base64") or "",
                "negative_picture_base64": item.get("negative_picture_base64") or "",
                "kano_category": item.get("kano_category") or "",
                "kano_category_name": item.get("kano_category_name") or "",
            }
            if item["feature_id"] in existing:
                operations.append(
                    {
                        "op": "update",
                        "kind": "scope",
                        "ref": feature_ref[item["feature_id"]],
                        "fields": fields,
                    }
                )
                continue
            operations.append(
                {
                    "op": "create",
                    "kind": "scope",
                    "fields": {**fields, "feature": feature_ref[item["feature_id"]]},
                }
            )

        await apply_requirement_operations(
            session,
            project_id=project_id,
            workspace_id=workspace_id,
            operations=operations,
            confirmation_status="ai_assumption",
        )

        from backend.database.model import ProjectModel

        project_public_id = await session.scalar(
            select(ProjectModel.public_id).where(ProjectModel.id == project_id)
        )
        if project_public_id is None:
            raise ValueError("project_not_found")

        return {
            # 对外结果使用项目 public_id：草稿载荷保存的是写库用的主键。
            "project_id": str(project_public_id),
            "scope_count": len(scopes),
            "message": "scopes_created",
        }
