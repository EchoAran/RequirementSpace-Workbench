"""
Draft handler for managing AI-powered generative drafts.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import select

from backend.api.modules.requirements_core.public import (
    ActorUpdateRequest,
    BOUpdateRequest,
    FeatureUpdateRequest,
    FlowUpdateRequest,
)
from backend.core.logging import get_logger, log_event, sanitize_message
from backend.core.logging.events import (
    AI_ADD_DRAFT_CREATED,
    AI_ADD_DRAFT_DISCARDED,
    AI_ADD_LLM_PARSE_FAILED,
)

logger = get_logger(__name__)

BEIJING_TZ = ZoneInfo("Asia/Shanghai")


def _beijing_now() -> datetime:
    return datetime.now(BEIJING_TZ)


class AIAddDraftHandler:
    """Handles the lifecycle of generative drafts generated during AI sessions."""

    def __init__(self, service):
        self._service = service

    async def generate_draft(self, session_id: int, db_session, owner_user_id: int, branch_name: str | None = None) -> dict:
        """Generate a draft — dispatches to add or edit path based on target_type."""
        from backend.database.model import ProjectModel

        ai_session = await self._get_session_or_raise(session_id, db_session)

        if ai_session.status not in ("ready", "active"):
            raise ValueError(f"session_invalid_status: {ai_session.status}")
        if not ai_session.ready_to_generate:
            raise ValueError("session_not_ready")
        if not ai_session.summary_payload:
            raise ValueError("empty_summary_payload")

        from backend.api.modules.version_control.public import resolve_branch_context
        _, workspace, _ = await db_session.run_sync(
            lambda s: resolve_branch_context(s, ai_session.project_id, branch_name, owner_user_id)
        )
        await self._validate_anchor_references(
            ai_session.project_id, ai_session.target_type,
            ai_session.anchor_payload, db_session, workspace.id,
        )

        project_result = await db_session.execute(
            select(ProjectModel).where(ProjectModel.id == ai_session.project_id)
        )
        project = project_result.scalar_one_or_none()
        if project is None:
            raise ValueError("project_not_found")

        if ai_session.target_type.startswith("edit_"):
            return await self._generate_edit_draft(
                ai_session, project, owner_user_id, db_session, branch_name, workspace,
            )
        return await self._generate_add_draft(
            ai_session, project, owner_user_id, db_session, branch_name, workspace,
        )

    async def _generate_add_draft(self, ai_session, project, owner_user_id: int, db_session, branch_name: str | None, workspace) -> dict:
        """Generate an add-mode draft (original Phase 2 logic)."""
        generator_ctx_keys = self._generator_ctx_keys(ai_session.target_type)
        project_context = await self._service._load_context(
            ai_session.project_id, generator_ctx_keys, db_session, branch_name=branch_name,
        )
        knowledge_context = await self._build_knowledge_context(ai_session, db_session)

        from backend.core.generators.single_object import SingleObjectGeneratorInput
        gen_input = SingleObjectGeneratorInput(
            user_requirements=workspace.user_requirements,
            project_context=project_context,
            conversation_summary=ai_session.summary_payload or {},
            knowledge_context=knowledge_context,
        )

        generator = self._service._get_generator(ai_session.target_type)
        raw_result = await self._generate_or_raise(ai_session, generator, gen_input)

        from backend.core.issue_resolution.fingerprint import compute_context_hash
        context_hash = compute_context_hash(project_context)

        validated = self._validate_generated_object(ai_session.target_type, raw_result, project_context)
        preview = self._build_preview(ai_session.target_type, validated)

        return await self._save_generated_draft(
            ai_session,
            project.public_id,
            owner_user_id,
            {
                "project_id": ai_session.project_id,
                "workspace_id": workspace.id,
                "session_id": ai_session.id,
                "target_type": ai_session.target_type,
                "summary": ai_session.summary_payload or {},
                "generated_object": validated,
                "preview": preview,
                "rationale": raw_result.get("rationale", ""),
                "context_hash": context_hash,
            },
            preview,
            f"AI 生成了建议: 创建 {ai_session.target_type}",
            context_hash,
            db_session,
        )

    async def _generate_edit_draft(self, ai_session, project, owner_user_id: int, db_session, branch_name: str | None, workspace) -> dict:
        """Generate an edit-mode draft: load original object, call EditGenerator, validate diff."""
        from backend.core.generators.single_object.base_edit_generator import EditGeneratorInput
        from backend.core.rules import EDITABLE_FIELDS

        # Extract base target_type (strip "edit_" prefix)
        base_type = ai_session.target_type.replace("edit_", "", 1)

        # Load the original object from DB
        original_obj = await self._load_original_object(
            base_type, ai_session.anchor_payload, ai_session.project_id, db_session, workspace.id,
        )

        generator_ctx_keys = self._generator_ctx_keys(ai_session.target_type)
        project_context = await self._service._load_context(
            ai_session.project_id, generator_ctx_keys, db_session, branch_name=branch_name,
        )

        editable = EDITABLE_FIELDS.get(base_type, [])
        knowledge_context = await self._build_knowledge_context(ai_session, db_session)

        gen_input = EditGeneratorInput(
            user_requirements=workspace.user_requirements,
            project_context=project_context,
            conversation_summary=ai_session.summary_payload or {},
            target_type=base_type,
            original_object=original_obj,
            editable_fields=editable,
            knowledge_context=knowledge_context,
        )

        generator = self._service._get_generator(ai_session.target_type)
        raw_result = await self._generate_or_raise(ai_session, generator, gen_input)

        # Validate edit diff
        self._validate_edit_diff(base_type, raw_result.get("diff", {}))

        diff = raw_result.get("diff", {})
        rationale = raw_result.get("rationale", "")

        # Build preview showing old → new
        preview = {}
        for field, change in diff.items():
            preview[field] = {"old": change.get("old", ""), "new": change.get("new", "")}

        from backend.core.issue_resolution.fingerprint import compute_context_hash
        context_hash = compute_context_hash(project_context)

        return await self._save_generated_draft(
            ai_session,
            project.public_id,
            owner_user_id,
            {
                "project_id": ai_session.project_id,
                "workspace_id": workspace.id,
                "session_id": ai_session.id,
                "target_type": ai_session.target_type,
                "summary": ai_session.summary_payload or {},
                "original_object": original_obj,
                "diff": diff,
                "preview": preview,
                "rationale": rationale,
                "context_hash": context_hash,
            },
            preview,
            f"AI 生成了建议: 修改 {base_type}",
            context_hash,
            db_session,
        )

    @staticmethod
    async def _build_knowledge_context(ai_session, db_session):
        query_parts = [ai_session.target_type]
        if ai_session.summary_payload and isinstance(ai_session.summary_payload, dict):
            known_facts = ai_session.summary_payload.get("known_facts")
            if known_facts:
                query_parts.append(str(known_facts))
        if ai_session.anchor_payload:
            query_parts.append(str(ai_session.anchor_payload))
        if ai_session.summary_payload and isinstance(ai_session.summary_payload, dict):
            chat_history = ai_session.summary_payload.get("chat_history", [])
            for msg in reversed(chat_history):
                if msg.get("role") == "user":
                    query_parts.append(msg.get("content"))
                    break

        from backend.services.knowledge.context_builder import KnowledgeContextBuilder
        return await KnowledgeContextBuilder.build(
            project_id=ai_session.project_id,
            purpose="ai_add_generation",
            query=" ".join(query_parts),
            token_budget=5000,
            session=db_session,
        )

    @staticmethod
    async def _generate_or_raise(ai_session, generator, gen_input):
        try:
            return await generator.generate(gen_input)
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            log_event(
                logger,
                logging.WARNING,
                "domain",
                AI_ADD_LLM_PARSE_FAILED,
                "AI add LLM parse failed",
                project_id=ai_session.project_id,
                session_id=ai_session.id,
                target_type=ai_session.target_type,
                error_type=type(exc).__name__,
                error_message=sanitize_message(str(exc)),
            )
            raise ValueError("generator_output_parse_failed") from exc

    @staticmethod
    async def _save_generated_draft(
        ai_session,
        project_public_id,
        owner_user_id,
        payload,
        preview,
        audit_summary,
        context_hash,
        db_session,
    ) -> dict:
        from backend.api.modules.decision_workflow.public import GenerativeDraftStore
        from backend.services.audit_service import AuditService

        draft_id = uuid4().hex
        await GenerativeDraftStore.save_draft(
            project_id=ai_session.project_id,
            draft_id=draft_id,
            draft_type=f"single_{ai_session.target_type}",
            payload=payload,
            owner_user_id=owner_user_id,
            session=db_session,
        )
        await AuditService().record(
            session=db_session,
            project_id=ai_session.project_id,
            action_type="ai_draft_generated",
            summary=audit_summary,
            target_type="draft",
            target_id=draft_id,
            payload={
                "target_type": ai_session.target_type,
                "context_hash": context_hash,
            },
        )
        ai_session.status = "draft_created"
        await db_session.flush()
        log_event(
            logger,
            logging.INFO,
            "domain",
            AI_ADD_DRAFT_CREATED,
            "AI add draft created",
            project_id=ai_session.project_id,
            session_id=ai_session.id,
            draft_id=draft_id,
            target_type=ai_session.target_type,
        )
        return {
            "draft_id": draft_id,
            "project_id": project_public_id,
            "target_type": ai_session.target_type,
            "preview": preview,
            "message": "draft_created",
        }

    async def confirm_draft(self, draft_id: str, db_session, owner_user_id: int, workspace_id: int) -> dict:
        """Confirm a draft — dispatches to add or edit path based on target_type."""
        from backend.api.modules.decision_workflow.public import GenerativeDraftStore

        draft = await GenerativeDraftStore.get_draft(draft_id, owner_user_id, db_session)
        target_type = draft.get("target_type", "")
        project_id = draft.get("project_id")
        session_id = draft.get("session_id")

        if not project_id:
            raise ValueError("invalid_draft_payload")

        if draft.get("workspace_id") != workspace_id:
            raise ValueError("draft_workspace_mismatch")

        await self._raise_if_draft_context_conflicts(
            draft_id,
            draft,
            owner_user_id,
            db_session,
            workspace_id=workspace_id,
        )
        created_id = await self._apply_confirmed_draft(draft, db_session, workspace_id=workspace_id)
        await self._record_draft_application(
            draft_id,
            target_type,
            project_id,
            created_id,
            db_session,
        )
        await self._close_confirmed_session(session_id, db_session)

        await GenerativeDraftStore.delete_draft(draft_id, owner_user_id, db_session)

        logger.info(
            "AI draft confirmed  draft_id=%s  target_type=%s  project_id=%s  created_id=%s",
            draft_id, target_type, project_id, created_id,
        )

        return {
            "draft_id": draft_id,
            "message": "confirmed",
            "created_object_id": created_id,
        }

    async def _raise_if_draft_context_conflicts(
        self,
        draft_id,
        draft,
        owner_user_id,
        db_session,
        workspace_id: int,
    ) -> None:
        stored_hash = draft.get("context_hash")
        if not stored_hash:
            return
        target_type = draft.get("target_type", "")
        from backend.database.model import BranchWorkspaceModel

        workspace = await db_session.get(BranchWorkspaceModel, workspace_id)
        project_context = await self._service._load_context(
            draft.get("project_id"),
            self._generator_ctx_keys(target_type),
            db_session,
            branch_name=str(workspace.branch_id),
        )
        from backend.core.issue_resolution.fingerprint import compute_context_hash

        current_hash = compute_context_hash(project_context)
        if current_hash != stored_hash:
            await self._handle_draft_context_conflict(
                draft_id,
                draft,
                project_context,
                stored_hash,
                current_hash,
                owner_user_id,
                db_session,
                workspace_id=workspace_id,
            )

    async def _handle_draft_context_conflict(
        self,
        draft_id,
        draft,
        project_context,
        stored_hash,
        current_hash,
        owner_user_id,
        db_session,
        workspace_id: int,
    ) -> None:
        from backend.application.errors import ApplicationError

        from backend.api.modules.decision_workflow.public import GenerativeDraftStore
        from backend.database.model import CollaborationTaskModel, NotificationModel
        from backend.services.audit_service import AuditService

        project_id = draft.get("project_id")
        target_type = draft.get("target_type", "")
        session_id = draft.get("session_id")
        if session_id:
            ai_session = await self._get_session_or_raise(session_id, db_session)
            ai_session.status = "conflict"
            ai_session.closed_at = _beijing_now()
            await db_session.flush()

        task = CollaborationTaskModel(
            project_id=project_id,
            task_type="resolve_conflict",
            title="collaboration.taskTitles.resolveConflict",
            description="collaboration.taskDescriptions.resolveConflict",
            status="open",
            priority="normal",
            created_by_user_id=owner_user_id,
            assigned_to_user_id=owner_user_id,
            payload={
                "stale_ai_result": draft.get("generated_object") or draft.get("diff") or {},
                "current_snapshot": project_context,
                "original_context_hash": stored_hash,
                "current_context_hash": current_hash,
                "target_type": target_type,
                "draft_id": draft_id,
                "workspace_id": workspace_id,
            },
        )
        db_session.add(task)
        await AuditService().record(
            session=db_session,
            project_id=project_id,
            action_type="ai_draft_conflict_detected",
            summary=f"检测到 AI 回写冲突: {target_type}",
            target_type="draft",
            target_id=draft_id,
            payload={
                "target_type": target_type,
                "original_context_hash": stored_hash,
                "current_context_hash": current_hash,
            },
        )
        db_session.add(NotificationModel(
            recipient_user_id=owner_user_id,
            project_id=project_id,
            task_id=None,
            event_type="conflict_detected",
            title="collaboration.notifications.conflictDetected.title",
            body="collaboration.notifications.conflictDetected.body",
        ))
        await db_session.flush()
        await GenerativeDraftStore.delete_draft(draft_id, owner_user_id, db_session)
        # 冲突任务与草稿删除必须先持久化，随后以 409 响应告知客户端。
        await db_session.commit()
        raise ApplicationError(
            "ai_draft_conflict_detected",
            409,
            detail={
                "message": "ai_draft_conflict_detected",
                "task_id": task.id,
            },
        )

    async def _apply_confirmed_draft(self, draft, db_session, workspace_id: int):
        target_type = draft.get("target_type", "")
        project_id = draft.get("project_id")
        if target_type.startswith("edit_"):
            return await self._confirm_edit_draft(draft, db_session, workspace_id=workspace_id)
        generated = draft.get("generated_object", {})
        await self._pre_confirm_validation(
            target_type,
            generated,
            project_id,
            db_session,
            workspace_id,
        )
        return await self._persist_generated_object(
            target_type,
            generated,
            project_id,
            db_session,
            workspace_id=workspace_id,
        )

    @staticmethod
    async def _record_draft_application(
        draft_id,
        target_type,
        project_id,
        created_id,
        db_session,
    ) -> None:
        from backend.services.audit_service import AuditService

        await AuditService().record(
            session=db_session,
            project_id=project_id,
            action_type="ai_draft_applied_by_user",
            summary=f"采纳 AI 建议: {target_type}",
            target_type=target_type.replace("edit_", "", 1),
            target_id=created_id,
            payload={
                "draft_id": draft_id,
                "target_type": target_type,
            },
        )

    async def _close_confirmed_session(self, session_id, db_session) -> None:
        if not session_id:
            return
        ai_session = await self._get_session_or_raise(session_id, db_session)
        ai_session.status = "confirmed"
        ai_session.closed_at = _beijing_now()
        await db_session.flush()

    async def discard_draft(self, draft_id: str, db_session, owner_user_id: int) -> dict:
        """Discard a draft without persisting."""
        from backend.api.modules.decision_workflow.public import GenerativeDraftStore

        try:
            draft = await GenerativeDraftStore.get_draft(draft_id, owner_user_id, db_session)
            session_id = draft.get("session_id")
            if session_id:
                ai_session = await self._get_session_or_raise(session_id, db_session)
                if ai_session.status == "draft_created":
                    ai_session.status = "discarded"
                    ai_session.closed_at = _beijing_now()
                await db_session.flush()
        except ValueError:
            pass

        await GenerativeDraftStore.delete_draft(draft_id, owner_user_id, db_session)

        log_event(
            logger,
            logging.INFO,
            "domain",
            AI_ADD_DRAFT_DISCARDED,
            "AI add draft discarded",
            draft_id=draft_id,
        )

        return {
            "draft_id": draft_id,
            "message": "draft_discarded",
        }

    @staticmethod
    def _generator_ctx_keys(target_type: str) -> list[str]:
        """Return the project context keys needed by the generator for a target_type."""
        lookup = target_type.replace("edit_", "", 1)
        _map = {
            "actor": ["actors"],
            "feature_leaf": ["features", "actors"],
            "feature_branch": ["features", "actors"],
            "feature": ["features", "actors"],
            "flow": ["features", "flows"],
            "business_object": ["business_objects", "flows"],
            "rule": ["rules"],
        }
        return _map.get(lookup, [])

    @staticmethod
    def _validate_generated_object(
        target_type: str, raw: dict, project_context: dict,
    ) -> dict:
        """Validate the generator output and return a cleaned/normalized dict."""
        if target_type == "actor":
            return AIAddDraftHandler._validate_generated_actor(
                raw,
                project_context,
            )
        if target_type in ("feature_leaf", "feature_branch"):
            return AIAddDraftHandler._validate_generated_feature(
                raw,
                project_context,
            )
        if target_type == "flow":
            return AIAddDraftHandler._validate_generated_flow(
                raw,
                project_context,
            )
        if target_type == "business_object":
            return AIAddDraftHandler._validate_generated_business_object(
                raw,
                project_context,
            )
        raise ValueError(f"unsupported_target_type: {target_type}")

    @staticmethod
    def _validate_generated_actor(raw: dict, project_context: dict) -> dict:
        actor = raw.get("actor", {})
        name = (actor.get("name") or "").strip()
        if not name:
            raise ValueError("empty_actor_name")
        existing = {
            item.get("name", "").strip()
            for item in project_context.get("actors", [])
        }
        if name in existing:
            raise ValueError("duplicate_actor_name")
        return {
            "name": name,
            "description": (actor.get("description") or "").strip(),
        }

    @staticmethod
    def _validate_generated_feature(raw: dict, project_context: dict) -> dict:
        feature = raw.get("feature", {})
        name = (feature.get("name") or "").strip()
        if not name:
            raise ValueError("empty_feature_name")
        feature_kind = (feature.get("feature_kind") or "").strip()
        if feature_kind not in ("leaf", "branch"):
            raise ValueError("invalid_feature_kind")
        actor_ids = feature.get("actor_ids", []) or []
        valid_ids = {
            actor.get("id")
            for actor in project_context.get("actors", [])
        }
        for actor_id in actor_ids:
            if actor_id not in valid_ids:
                raise ValueError(f"invalid_actor_reference: {actor_id}")
        return {
            "name": name,
            "description": (feature.get("description") or "").strip(),
            "parent_id": feature.get("parent_id"),
            "actor_ids": actor_ids,
            "feature_kind": feature_kind,
        }

    @staticmethod
    def _validate_generated_flow(raw: dict, project_context: dict) -> dict:
        flow = raw.get("flow", {})
        name = (flow.get("name") or "").strip()
        if not name:
            raise ValueError("empty_flow_name")
        feature_ids = flow.get("feature_ids", []) or []
        if not feature_ids:
            raise ValueError("empty_flow_feature_ids")
        valid_ids = {
            feature.get("id")
            for feature in project_context.get("features", [])
        }
        for feature_id in feature_ids:
            if feature_id not in valid_ids:
                raise ValueError(f"invalid_feature_reference: {feature_id}")
        return {
            "name": name,
            "description": (flow.get("description") or "").strip(),
            "feature_ids": feature_ids,
        }

    @staticmethod
    def _validate_generated_business_object(
        raw: dict,
        project_context: dict,
    ) -> dict:
        business_object = raw.get("business_object", {})
        name = (business_object.get("name") or "").strip()
        if not name:
            raise ValueError("empty_business_object_name")
        existing = {
            item.get("name", "").strip()
            for item in project_context.get("business_objects", [])
        }
        if name in existing:
            raise ValueError("duplicate_business_object_name")
        attributes = []
        seen_names = set()
        for attribute in business_object.get("attributes", []) or []:
            attribute_name = (attribute.get("name") or "").strip()
            if not attribute_name or attribute_name in seen_names:
                continue
            seen_names.add(attribute_name)
            attributes.append({
                "name": attribute_name,
                "description": (attribute.get("description") or "").strip(),
                "data_type": (attribute.get("data_type") or "").strip(),
                "example": (attribute.get("example") or "").strip(),
            })
        return {
            "name": name,
            "description": (business_object.get("description") or "").strip(),
            "attributes": attributes,
        }

    @staticmethod
    def _build_preview(target_type: str, validated: dict) -> dict:
        """Build a human-readable preview dict (no raw LLM JSON)."""
        if target_type == "actor":
            return {
                "name": validated["name"],
                "description": validated["description"],
            }
        elif target_type in ("feature_leaf", "feature_branch"):
            return {
                "name": validated["name"],
                "description": validated["description"],
                "parent_id": validated.get("parent_id"),
                "actor_ids": validated.get("actor_ids", []),
                "feature_kind": validated["feature_kind"],
            }
        elif target_type == "flow":
            return {
                "name": validated["name"],
                "description": validated["description"],
                "feature_ids": validated.get("feature_ids", []),
            }
        elif target_type == "business_object":
            return {
                "name": validated["name"],
                "description": validated["description"],
                "attribute_count": len(validated.get("attributes", [])),
            }
        return validated

    @staticmethod
    async def _pre_confirm_validation(
        target_type: str, generated: dict, project_id: int, db_session, workspace_id: int,
    ) -> None:
        """Re-validate that the generated object can still be persisted."""
        from backend.database.model import (
            ActorModel,
            BusinessObjectModel,
            FeatureModel,
            FlowModel,
        )

        if target_type == "actor":
            name = generated.get("name", "").strip()
            if not name:
                raise ValueError("empty_actor_name")
            result = await db_session.execute(
                select(ActorModel).where(
                    ActorModel.project_id == project_id,
                    ActorModel.workspace_id == workspace_id,
                    ActorModel.name == name,
                )
            )
            if result.scalar_one_or_none() is not None:
                raise ValueError("duplicate_actor_name")

        elif target_type in ("feature_leaf", "feature_branch"):
            name = generated.get("name", "").strip()
            if not name:
                raise ValueError("empty_feature_name")
            parent_id = generated.get("parent_id")
            feature_result = await db_session.execute(
                select(FeatureModel).where(
                    FeatureModel.project_id == project_id,
                    FeatureModel.workspace_id == workspace_id,
                    FeatureModel.name == name,
                )
            )
            for existing in feature_result.scalars().all():
                from backend.database.model import FeatureRelationModel
                rel_result = await db_session.execute(
                    select(FeatureRelationModel).where(
                        FeatureRelationModel.child_feature_id == existing.id,
                    )
                )
                rel = rel_result.scalar_one_or_none()
                existing_parent_id = rel.parent_feature_id if rel else None
                if existing_parent_id == parent_id:
                    raise ValueError("duplicate_feature_name_under_same_parent")

        elif target_type == "flow":
            name = generated.get("name", "").strip()
            if not name:
                raise ValueError("empty_flow_name")
            result = await db_session.execute(
                select(FlowModel).where(
                    FlowModel.project_id == project_id,
                    FlowModel.workspace_id == workspace_id,
                    FlowModel.name == name,
                )
            )
            if result.scalar_one_or_none() is not None:
                raise ValueError("duplicate_flow_name")

        elif target_type == "business_object":
            name = generated.get("name", "").strip()
            if not name:
                raise ValueError("empty_business_object_name")
            result = await db_session.execute(
                select(BusinessObjectModel).where(
                    BusinessObjectModel.project_id == project_id,
                    BusinessObjectModel.workspace_id == workspace_id,
                    BusinessObjectModel.name == name,
                )
            )
            if result.scalar_one_or_none() is not None:
                raise ValueError("duplicate_business_object_name")

    @staticmethod
    async def _load_original_object(
        base_type: str, anchor: dict, project_id: int, db_session, workspace_id: int,
    ) -> dict:
        """Load the current state of the object being edited from the database."""
        target_id = anchor.get("target_id")
        if not target_id:
            raise ValueError("invalid_edit_anchor")

        from backend.database.model import (
            ActorModel,
            BusinessObjectModel,
            DomainRuleModel,
            FeatureModel,
            FlowModel,
        )

        model = {
            "actor": ActorModel, "feature": FeatureModel, "flow": FlowModel,
            "business_object": BusinessObjectModel, "rule": DomainRuleModel,
        }.get(base_type)
        if model is None:
            raise ValueError(f"unsupported_target_type: {base_type}")
        obj = (await db_session.execute(select(model).where(
            model.id == target_id, model.project_id == project_id, model.workspace_id == workspace_id,
        ))).scalar_one_or_none()
        if obj is None:
            raise ValueError("target_not_found")

        if base_type == "actor":
            return {"id": obj.id, "logical_uuid": obj.logical_uuid, "name": obj.name, "description": obj.description}

        elif base_type == "feature":
            from backend.database.model import feature_actor_table
            actor_result = await db_session.execute(
                select(feature_actor_table.c.actor_id).where(
                    feature_actor_table.c.feature_id == target_id
                )
            )
            actor_ids = [row[0] for row in actor_result.all()]
            return {
                "id": obj.id, "logical_uuid": obj.logical_uuid, "name": obj.name, "description": obj.description,
                "actor_ids": actor_ids,
            }

        elif base_type == "flow":
            from backend.database.model import flow_feature_table
            feat_result = await db_session.execute(
                select(flow_feature_table.c.feature_id).where(
                    flow_feature_table.c.flow_id == target_id
                )
            )
            feature_ids = [row[0] for row in feat_result.all()]
            return {
                "id": obj.id, "logical_uuid": obj.logical_uuid, "name": obj.name, "description": obj.description,
                "feature_ids": feature_ids,
            }

        elif base_type == "business_object":
            return {"id": obj.id, "logical_uuid": obj.logical_uuid, "name": obj.name, "description": obj.description}

        elif base_type == "rule":
            return {"id": obj.id, "logical_uuid": obj.logical_uuid, "title": obj.title, "statement": obj.statement}

        raise ValueError(f"unsupported_target_type: {base_type}")

    @staticmethod
    def _validate_edit_diff(base_type: str, diff: dict) -> None:
        """Validate that all diff fields are within EDITABLE_FIELDS."""
        from backend.core.rules import EDITABLE_FIELDS

        if not diff:
            raise ValueError("edit_diff_empty")

        editable = set(EDITABLE_FIELDS.get(base_type, []))
        for field in diff:
            if field not in editable:
                raise ValueError(f"field_not_editable: {field}")
            change = diff[field]
            if "old" not in change or "new" not in change:
                raise ValueError(f"edit_diff_validation_failed: {field} missing old/new")

    async def _confirm_edit_draft(self, draft: dict, db_session, workspace_id: int) -> int | None:
        """Confirm an edit draft: re-validate, apply diff via the shared executor."""
        target_type = draft.get("target_type", "")
        base_type = target_type.replace("edit_", "", 1)
        diff = draft.get("diff", {})
        project_id = draft.get("project_id")

        if not diff:
            raise ValueError("edit_diff_empty")

        self._validate_edit_diff(base_type, diff)
        await self._validate_edit_references(base_type, diff, project_id, db_session)

        anchor = {"target_id": draft.get("original_object", {}).get("id")}
        if not anchor["target_id"]:
            session_id = draft.get("session_id")
            if session_id:
                ai_session = await self._get_session_or_raise(session_id, db_session)
                anchor = ai_session.anchor_payload

        original = await self._load_original_object(base_type, anchor, project_id, db_session, workspace_id)

        update_payload = {}
        for field, change in diff.items():
            update_payload[field] = change["new"]

        created_id = original.get("id")

        from backend.api.modules.requirements_core.public import (
            apply_requirement_operations,
        )

        kind = "domain_rule" if base_type == "rule" else base_type
        fields: dict = {}
        if base_type == "actor":
            for key in ("name", "description"):
                if key in update_payload:
                    fields[key] = update_payload[key]
        elif base_type == "feature":
            for key in ("name", "description"):
                if key in update_payload:
                    fields[key] = update_payload[key]
            if "actor_ids" in update_payload:
                actor_uuids = await self._reference_uuids(
                    db_session,
                    "actor",
                    update_payload["actor_ids"],
                    project_id,
                    workspace_id,
                )
                fields["actors"] = [
                    {"kind": "actor", "logical_uuid": actor_uuids[actor_id]}
                    for actor_id in update_payload["actor_ids"]
                ]
        elif base_type == "flow":
            for key in ("name", "description"):
                if key in update_payload:
                    fields[key] = update_payload[key]
            if "feature_ids" in update_payload:
                feature_uuids = await self._reference_uuids(
                    db_session,
                    "feature",
                    update_payload["feature_ids"],
                    project_id,
                    workspace_id,
                )
                fields["features"] = [
                    {"kind": "feature", "logical_uuid": feature_uuids[feature_id]}
                    for feature_id in update_payload["feature_ids"]
                ]
        elif base_type == "business_object":
            for key in ("name", "description"):
                if key in update_payload:
                    fields[key] = update_payload[key]
        elif base_type == "rule":
            for key in ("title", "statement"):
                if key in update_payload:
                    fields[key] = update_payload[key]

        await apply_requirement_operations(
            db_session,
            project_id=project_id,
            workspace_id=workspace_id,
            operations=[
                {
                    "op": "update",
                    "kind": kind,
                    "ref": {
                        "kind": kind,
                        "logical_uuid": original["logical_uuid"],
                    },
                    "fields": fields,
                }
            ],
        )

        return created_id

    @staticmethod
    async def _reference_uuids(
        db_session,
        kind: str,
        ids: list[int],
        project_id: int,
        workspace_id: int,
    ) -> dict[int, str]:
        from backend.database.model import (
            ActorModel,
            BusinessObjectModel,
            DomainRuleModel,
            FeatureModel,
            FlowModel,
        )

        model = {
            "actor": ActorModel,
            "feature": FeatureModel,
            "flow": FlowModel,
            "business_object": BusinessObjectModel,
            "domain_rule": DomainRuleModel,
        }[kind]
        rows = await db_session.execute(
            select(model.id, model.logical_uuid).where(
                model.id.in_(ids),
                model.project_id == project_id,
                model.workspace_id == workspace_id,
            )
        )
        mapping = {int(row_id): str(logical_uuid) for row_id, logical_uuid in rows.all()}
        missing = set(int(item) for item in ids) - set(mapping)
        if missing:
            raise ValueError(f"invalid_{kind}_reference: {sorted(missing)}")
        return mapping

    @staticmethod
    async def _validate_edit_references(
        base_type: str, diff: dict, project_id: int, db_session,
    ) -> None:
        """Validate that reference IDs in edit diff still exist."""
        from backend.database.model import ActorModel, FeatureModel

        if base_type == "feature" and "actor_ids" in diff:
            new_ids = diff["actor_ids"].get("new", [])
            if new_ids:
                result = await db_session.execute(
                    select(ActorModel.id).where(
                        ActorModel.project_id == project_id,
                        ActorModel.id.in_(new_ids),
                    )
                )
                existing = {row[0] for row in result.all()}
                missing = [aid for aid in new_ids if aid not in existing]
                if missing:
                    raise ValueError(f"invalid_actor_reference: {missing}")

        if base_type == "flow" and "feature_ids" in diff:
            new_ids = diff["feature_ids"].get("new", [])
            if new_ids:
                result = await db_session.execute(
                    select(FeatureModel.id).where(
                        FeatureModel.project_id == project_id,
                        FeatureModel.id.in_(new_ids),
                    )
                )
                existing = {row[0] for row in result.all()}
                missing = [fid for fid in new_ids if fid not in existing]
                if missing:
                    raise ValueError(f"invalid_feature_reference: {missing}")

    async def _persist_generated_object(
        self, target_type: str, generated: dict, project_id: int, db_session, workspace_id: int,
    ) -> int | None:
        """Persist the generated object through the shared typed-operation executor."""
        from backend.api.modules.requirements_core.public import (
            apply_requirement_operations,
        )

        operations: list[dict] = []
        result_ref: str | None = None
        if target_type == "actor":
            result_ref = "ai_add:actor"
            operations = [
                {
                    "op": "create",
                    "kind": "actor",
                    "client_ref": result_ref,
                    "fields": {
                        "name": generated["name"],
                        "description": generated.get("description", ""),
                    },
                }
            ]
        elif target_type in ("feature_leaf", "feature_branch"):
            result_ref = "ai_add:feature"
            fields: dict = {
                "name": generated["name"],
                "description": generated.get("description", ""),
            }
            parent_id = generated.get("parent_id")
            if parent_id is not None:
                parent_uuids = await self._reference_uuids(
                    db_session, "feature", [int(parent_id)], project_id, workspace_id
                )
                fields["parent"] = {
                    "kind": "feature",
                    "logical_uuid": parent_uuids[int(parent_id)],
                }
            actor_ids = [int(item) for item in generated.get("actor_ids", [])]
            if actor_ids:
                actor_uuids = await self._reference_uuids(
                    db_session, "actor", actor_ids, project_id, workspace_id
                )
                fields["actors"] = [
                    {"kind": "actor", "logical_uuid": actor_uuids[actor_id]}
                    for actor_id in actor_ids
                ]
            operations = [
                {
                    "op": "create",
                    "kind": "feature",
                    "client_ref": result_ref,
                    "fields": fields,
                }
            ]
        elif target_type == "flow":
            result_ref = "ai_add:flow"
            feature_ids = [int(item) for item in generated.get("feature_ids", [])]
            feature_uuids = await self._reference_uuids(
                db_session, "feature", feature_ids, project_id, workspace_id
            )
            operations = [
                {
                    "op": "create",
                    "kind": "flow",
                    "client_ref": result_ref,
                    "fields": {
                        "name": generated["name"],
                        "description": generated.get("description", ""),
                        "features": [
                            {"kind": "feature", "logical_uuid": feature_uuids[item]}
                            for item in feature_ids
                        ],
                    },
                }
            ]
        elif target_type == "business_object":
            result_ref = "ai_add:business_object"
            operations = [
                {
                    "op": "create",
                    "kind": "business_object",
                    "client_ref": result_ref,
                    "fields": {
                        "name": generated["name"],
                        "description": generated.get("description", ""),
                    },
                }
            ]
            for attribute in generated.get("attributes", []):
                operations.append(
                    {
                        "op": "create",
                        "kind": "business_object_attribute",
                        "fields": {
                            "name": attribute["name"],
                            "description": attribute.get("description", ""),
                            "data_type": attribute.get("data_type", "string"),
                            "example": attribute.get("example", ""),
                            "business_object": {
                                "kind": "business_object",
                                "client_ref": result_ref,
                            },
                        },
                    }
                )
        else:
            return None

        outcome = await apply_requirement_operations(
            db_session,
            project_id=project_id,
            workspace_id=workspace_id,
            operations=operations,
            confirmation_status="ai_assumption",
        )
        return int(outcome.refs[result_ref]["id"])

    @staticmethod
    async def _get_session_or_raise(session_id: int, session):
        """Load AIAddSessionModel by id, raise ValueError if not found."""
        from backend.database.model import AIAddSessionModel
        result = await session.execute(
            select(AIAddSessionModel).where(AIAddSessionModel.id == session_id)
        )
        db_session = result.scalar_one_or_none()
        if db_session is None:
            raise ValueError("session_not_found")
        return db_session

    @staticmethod
    async def _validate_anchor_references(project_id, target_type, anchor, session, workspace_id) -> None:
        from .session_creator import AIAddSessionCreator
        await AIAddSessionCreator._validate_anchor_references(
            project_id, target_type, anchor, session, workspace_id,
        )
