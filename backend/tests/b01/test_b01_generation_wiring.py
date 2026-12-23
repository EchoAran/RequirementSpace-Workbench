"""B01-07: 模型生成类能力的适配器接线与共享服务调用（共享服务以桩验证，模型调用另行受控验证）。"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from backend.database.model import (
    BranchWorkspaceModel,
    GenerativeDraftModel,
    PreviewShadowDraftModel,
    ProjectModel,
    RequirementBranchModel,
)
from backend.tests.b01.test_b01_capability_surface import (
    ALL_SCOPES,
    _call,
    _new_project,
    _write,
)
from backend.tests.b01.conftest import build_context


async def _seed_draft(mcp_env, project_id: str, draft_id: str, draft_type: str, owner_id: int):
    async with mcp_env.factory() as session:
        project = await session.scalar(
            select(ProjectModel).where(ProjectModel.public_id == project_id)
        )
        session.add(
            GenerativeDraftModel(
                project_id=project.id,
                draft_id=draft_id,
                draft_type=draft_type,
                payload={},
                owner_user_id=owner_id,
            )
        )
        await session.commit()


async def _seed_shadow_draft(mcp_env, project_id: str, branch_ref: str, draft_id: str):
    async with mcp_env.factory() as session:
        project = await session.scalar(
            select(ProjectModel).where(ProjectModel.public_id == project_id)
        )
        branch = await session.scalar(
            select(RequirementBranchModel).where(
                RequirementBranchModel.public_id == branch_ref
            )
        )
        workspace = await session.scalar(
            select(BranchWorkspaceModel).where(
                BranchWorkspaceModel.branch_id == branch.id
            )
        )
        session.add(
            PreviewShadowDraftModel(
                project_id=project.id,
                workspace_id=workspace.id,
                draft_id=draft_id,
                status="ready",
                source="shadow_project",
                base_snapshot_hash="hash",
                base_snapshot_json={},
                patch_json={},
            )
        )
        await session.commit()


@pytest.mark.asyncio
async def test_b01_generation_tools_call_shared_services_with_stubs(mcp_env):
    client, user_id, project_id, branch_id, _main_id, revision = await _new_project(
        mcp_env
    )
    configured = await client.put(
        "/api/account/llm-config",
        json={
            "api_url": "http://127.0.0.1:9",
            "api_key": "stub-key",
            "model_name": "stub-model",
        },
    )
    assert configured.status_code == 200, configured.text
    flow = await _write(
        client,
        "post",
        f"/api/projects/{project_id}/flows",
        branch_id,
        revision,
        {"name": "Wiring flow", "description": "", "feature_ids": []},
    )
    detail = await _call(
        "get_project",
        {"project_ref": project_id, "branch_ref": branch_id},
        build_context(user_id, scopes=ALL_SCOPES),
    )
    flow_uuid = detail["project"]["flows"][0]["logical_uuid"]
    context = build_context(user_id, scopes=ALL_SCOPES)

    from backend.api.modules.ai_interaction.public import (
        AIAddSessionService,
        AIExplainService,
    )
    from backend.api.modules.decision_workflow.public import (
        ChoiceService,
        GenerationChoiceService,
    )
    from backend.api.modules.diagnosis_quality.public import (
        IssueRepairDraftService,
        IssueRepairService,
        NextSuggestionService,
        PerceptionSlotFillingService,
    )
    from backend.api.modules.preview_convergence.public import (
        PrototypeGenerationService,
        ShadowPreviewService,
    )
    from backend.api.modules.project_lifecycle.public import (
        ProjectCreationChoiceGroupService,
        ProjectCreationService,
        ProjectInterviewService,
        ProjectRequirementsService,
        ProjectService,
    )
    from backend.api.modules.requirements_core.public import (
        AcceptanceCriteriaGenerationService,
        FeatureGenerationService,
        FlowGenerationService,
        ScenarioGenerationService,
        ScopeGenerationService,
    )

    # Creation and interview generation.
    with patch.object(
        ProjectCreationService,
        "create_draft",
        AsyncMock(return_value={"draft_id": "draft-creation", "actors": [], "features": []}),
    ):
        result = await _call(
            "generate_project_creation_draft",
            {"user_requirements": "Build a workbench"},
            context,
        )
        assert result["result"]["draft_id"] == "draft-creation"
        interview = await _call(
            "complete_project_interview",
            {"name": "Workbench", "user_requirements": "Build a workbench"},
            context,
        )
        assert interview["result"]["draft_id"] == "draft-creation"
    with patch.object(
        ProjectCreationChoiceGroupService,
        "create_choice_group",
        AsyncMock(return_value={"group_id": "group-1", "choices": []}),
    ):
        result = await _call(
            "generate_project_creation_choice",
            {"user_requirements": "Build a workbench"},
            context,
        )
        assert result["result"]["group_id"] == "group-1"
    with patch.object(
        ProjectInterviewService,
        "chat",
        AsyncMock(return_value={"reply": "next question", "is_ready": False}),
    ):
        result = await _call(
            "interview_project_chat",
            {"messages": [{"role": "user", "content": "hi"}]},
            context,
        )
        assert result["result"]["reply"] == "next question"

    # AI explain and add-session flow.
    with patch.object(
        AIExplainService,
        "explain_inline",
        AsyncMock(return_value={"answer": "explained", "context_summary": {}}),
    ):
        result = await _call(
            "ai_explain",
            {"question": "why?", "requirements": "inline requirements"},
            context,
        )
        assert result["result"]["answer"] == "explained"
    draft_id = "ai-session-draft"
    await _seed_draft(mcp_env, project_id, draft_id, "actor", user_id)
    with (
        patch.object(
            AIAddSessionService,
            "create_session",
            AsyncMock(return_value={"session_id": 11, "project_id": project_id}),
        ),
        patch.object(
            AIAddSessionService,
            "get_session",
            AsyncMock(return_value={"session_id": 11, "project_id": project_id}),
        ),
        patch.object(
            AIAddSessionService,
            "append_user_message",
            AsyncMock(return_value={"session_id": 11, "assistant_message": "reply"}),
        ),
        patch.object(
            AIAddSessionService,
            "generate_draft",
            AsyncMock(return_value={"draft_id": "draft-ai", "preview": {}}),
        ),
        patch.object(
            AIAddSessionService,
            "confirm_draft",
            AsyncMock(return_value={"draft_id": draft_id, "message": "confirmed"}),
        ),
        patch.object(
            AIAddSessionService,
            "discard_draft",
            AsyncMock(return_value={"draft_id": draft_id, "message": "draft_discarded"}),
        ),
    ):
        created = await _call(
            "create_ai_session",
            {"project_ref": project_id, "branch_ref": branch_id, "target_type": "actor", "anchor": {}},
            context,
        )
        assert created["result"]["session_id"] == 11
        sent = await _call(
            "send_ai_message",
            {"project_ref": project_id, "branch_ref": branch_id, "session_id": 11, "content": "hi"},
            context,
        )
        assert sent["result"]["assistant_message"] == "reply"
        generated = await _call(
            "generate_ai_draft",
            {"project_ref": project_id, "branch_ref": branch_id, "session_id": 11},
            context,
        )
        assert generated["result"]["draft_id"] == "draft-ai"
        confirmed = await _call(
            "confirm_ai_object_draft",
            {"project_ref": project_id, "draft_id": draft_id, "branch_ref": branch_id},
            context,
        )
        assert confirmed["message"] == "confirmed"
        discarded = await _call(
            "discard_ai_object_draft",
            {"project_ref": project_id, "draft_id": draft_id},
            context,
        )
        assert discarded["result"]["message"] == "draft_discarded"

    # Requirement drafts for each generation service.
    with (
        patch.object(
            FeatureGenerationService,
            "create_draft",
            AsyncMock(return_value={"draft_id": "draft-feature"}),
        ),
        patch.object(
            FlowGenerationService,
            "create_draft",
            AsyncMock(return_value={"draft_id": "draft-flow"}),
        ),
        patch.object(
            ScenarioGenerationService,
            "create_full_draft",
            AsyncMock(return_value={"draft_id": "draft-scenario"}),
        ),
        patch.object(
            AcceptanceCriteriaGenerationService,
            "create_full_draft",
            AsyncMock(return_value={"draft_id": "draft-ac"}),
        ),
        patch.object(
            ScopeGenerationService,
            "create_draft",
            AsyncMock(return_value={"draft_id": "draft-scope"}),
        ),
    ):
        for kind, expected in (
            ("feature", "draft-feature"),
            ("flow", "draft-flow"),
            ("scenario", "draft-scenario"),
            ("acceptance_criteria", "draft-ac"),
            ("scope", "draft-scope"),
        ):
            result = await _call(
                "generate_requirement_draft",
                {
                    "kind": kind,
                    "project_ref": project_id,
                    "branch_ref": branch_id,
                },
                context,
            )
            assert result["result"]["draft_id"] == expected
    with patch.object(
        ProjectRequirementsService,
        "refine_user_requirements",
        AsyncMock(return_value={"user_requirements": "refined"}),
    ):
        result = await _call(
            "refine_requirements_text",
            {"project_ref": project_id, "branch_ref": branch_id},
            context,
        )
        assert result["user_requirements"] == "refined"
    with patch.object(
        GenerationChoiceService,
        "create_choice_group",
        AsyncMock(return_value={"id": 21, "choices": []}),
    ), patch.object(
        GenerationChoiceService,
        "regenerate_choice_group",
        AsyncMock(return_value={"id": 21, "choices": []}),
    ), patch.object(
        ChoiceService,
        "get_choice_group",
        AsyncMock(return_value={"id": 21, "choices": []}),
    ):
        result = await _call(
            "refine_flow",
            {
                "project_ref": project_id,
                "branch_ref": branch_id,
                "target_kind": "flow",
                "target_ref": f"flow:{flow_uuid}",
            },
            context,
        )
        assert result["result"]["id"] == 21
        result = await _call(
            "generate_candidate_group",
            {
                "project_ref": project_id,
                "branch_ref": branch_id,
                "generation_type": "actor",
            },
            context,
        )
        assert result["id"] == 21
        result = await _call(
            "regenerate_candidate_group",
            {
                "project_ref": project_id,
                "branch_ref": branch_id,
                "group_id": 21,
            },
            context,
        )
        assert result["result"]["id"] == 21

    # Diagnostics: resolve/confirm/discard/regenerate and rediagnose.
    with (
        patch.object(
            IssueRepairService,
            "resolve",
            AsyncMock(return_value={"status": "draft_created", "draft": {"project_id": None}}),
        ),
        patch.object(
            IssueRepairDraftService,
            "confirm_draft",
            AsyncMock(return_value={"message": "confirmed"}),
        ),
        patch.object(
            IssueRepairDraftService,
            "discard_draft",
            AsyncMock(return_value={"message": "discarded"}),
        ),
        patch.object(
            IssueRepairDraftService,
            "regenerate_draft",
            AsyncMock(return_value={"draft_id": "issue-draft-2"}),
        ),
        patch.object(
            NextSuggestionService,
            "rediagnose_next_suggestion",
            AsyncMock(return_value={"stage": "what", "suggestion": {}}),
        ),
    ):
        issue = await _call(
            "resolve_issue",
            {
                "project_ref": project_id,
                "branch_ref": branch_id,
                "issue_code": "empty_actors",
            },
            context,
        )
        assert issue["result"]["status"] == "draft_created"
        confirmed = await _call(
            "confirm_issue_repair_draft",
            {
                "project_ref": project_id,
                "branch_ref": branch_id,
                "draft_id": "issue-draft-1",
            },
            context,
        )
        assert confirmed["message"] == "confirmed"
        discarded = await _call(
            "discard_issue_repair_draft",
            {
                "project_ref": project_id,
                "branch_ref": branch_id,
                "draft_id": "issue-draft-1",
            },
            context,
        )
        assert discarded["result"]["message"] == "discarded"
        regenerated = await _call(
            "regenerate_issue_repair_draft",
            {
                "project_ref": project_id,
                "branch_ref": branch_id,
                "draft_id": "issue-draft-1",
            },
            context,
        )
        assert regenerated["result"]["draft_id"] == "issue-draft-2"
        rediagnosed = await _call(
            "rediagnose_next_suggestion",
            {
                "project_ref": project_id,
                "branch_ref": branch_id,
                "stage": "what",
            },
            context,
        )
        assert rediagnosed["result"]["stage"] == "what"

    # Perception drafts.
    perception_draft_id = "perception-draft"
    await _seed_draft(mcp_env, project_id, perception_draft_id, "perception", user_id)
    with (
        patch.object(
            PerceptionSlotFillingService,
            "create_actor_draft",
            AsyncMock(return_value={"draft_id": "perception-created"}),
        ),
        patch.object(
            PerceptionSlotFillingService,
            "confirm_draft",
            AsyncMock(return_value={"draft_id": perception_draft_id, "message": "confirmed"}),
        ),
        patch.object(
            PerceptionSlotFillingService,
            "discard_draft",
            AsyncMock(return_value={"message": "discarded"}),
        ),
    ):
        created = await _call(
            "generate_perception_draft",
            {
                "kind": "actor",
                "project_ref": project_id,
                "branch_ref": branch_id,
                "perception_job_id": 1,
            },
            context,
        )
        assert created["result"]["draft_id"] == "perception-created"
        confirmed = await _call(
            "confirm_perception_draft",
            {
                "project_ref": project_id,
                "branch_ref": branch_id,
                "draft_id": perception_draft_id,
            },
            context,
        )
        assert confirmed["message"] == "confirmed"
        discarded = await _call(
            "discard_perception_draft",
            {"project_ref": project_id, "draft_id": perception_draft_id},
            context,
        )
        assert discarded["result"]["message"] == "discarded"

    # Shadow and prototype preview generation.
    shadow_draft_id = "shadow-draft-1"
    await _seed_shadow_draft(mcp_env, project_id, branch_id, shadow_draft_id)
    with (
        patch.object(
            ShadowPreviewService,
            "prepare",
            AsyncMock(return_value={"status": "generating", "draft_id": "shadow-new"}),
        ),
        patch.object(
            ShadowPreviewService,
            "regenerate",
            AsyncMock(return_value={"status": "generating", "draft_id": shadow_draft_id}),
        ),
        patch.object(
            ShadowPreviewService,
            "commit",
            AsyncMock(return_value=None),
        ),
        patch.object(
            ShadowPreviewService,
            "discard",
            AsyncMock(return_value=None),
        ),
        patch.object(
            PrototypeGenerationService,
            "start_generation",
            AsyncMock(return_value={"prototype_id": 1, "status": "generating"}),
        ),
        patch.object(
            ProjectService,
            "export_project_spl_semantic",
            AsyncMock(return_value="SPL SEMANTIC"),
        ),
    ):
        prepared = await _call(
            "generate_shadow_draft",
            {"project_ref": project_id, "branch_ref": branch_id},
            context,
        )
        assert prepared["result"]["draft_id"] == "shadow-new"
        regenerated = await _call(
            "regenerate_shadow_draft",
            {
                "project_ref": project_id,
                "branch_ref": branch_id,
                "draft_id": shadow_draft_id,
            },
            context,
        )
        assert regenerated["result"]["draft_id"] == shadow_draft_id
        committed = await _call(
            "commit_shadow_draft",
            {"project_ref": project_id, "draft_id": shadow_draft_id},
            context,
        )
        assert committed["message"] == "shadow_draft_committed"
        discarded = await _call(
            "discard_shadow_draft",
            {
                "project_ref": project_id,
                "branch_ref": branch_id,
                "draft_id": shadow_draft_id,
            },
            context,
        )
        assert discarded["message"] == "shadow_draft_discarded"
        prototype = await _call(
            "generate_prototype_preview",
            {"project_ref": project_id, "branch_ref": branch_id},
            context,
        )
        assert prototype["result"]["prototype_id"] == 1
        exported = await _call(
            "export_spl_semantic",
            {"project_ref": project_id, "branch_ref": branch_id},
            context,
        )
        assert exported["content"] == "SPL SEMANTIC"
