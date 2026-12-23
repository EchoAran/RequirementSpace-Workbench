"""B00 tool-to-A08-capability contract used by discovery tests and docs."""

from __future__ import annotations

TOOL_CAPABILITIES: dict[str, dict] = {
    "get_connection_context": {
        "capability_id": "identity.read",
        "scopes": [],
    },
    "list_projects": {"capability_id": "project.read", "scopes": ["projects:read"]},
    "list_branches": {
        "capability_id": "version.branch.read",
        "scopes": ["versions:read"],
    },
    "get_workspace_context": {
        "capability_id": "project.model.read",
        "scopes": ["requirements:read"],
    },
    "query_objects": {
        "capability_id": "project.model.read",
        "scopes": ["requirements:read"],
    },
    "get_object_context": {
        "capability_id": "project.model.read",
        "scopes": ["requirements:read"],
    },
    "list_findings": {
        "capability_id": "diagnostics.finding.read",
        "scopes": ["diagnostics:read"],
    },
    "list_candidates": {
        "capability_id": "candidate.read",
        "scopes": ["requirements:read"],
    },
    "list_my_tasks": {
        "capability_id": "collaboration.me.tasks",
        "scopes": ["collaboration:read"],
    },
    "get_changes": {
        "capability_id": "version.commit.read",
        "scopes": ["versions:read"],
    },
    "get_view_link": {
        "capability_id": "project.model.read",
        "scopes": ["requirements:read"],
    },
    "list_history": {
        "capability_id": "version.commit.read",
        "scopes": ["versions:read"],
    },
    "list_merge_requests": {"capability_id": "version.mr.read", "scopes": ["versions:read"]},
    "list_tasks": {
        "capability_id": "collaboration.task.read",
        "scopes": ["collaboration:read"],
    },
    "get_task": {"capability_id": "collaboration.task.read", "scopes": ["collaboration:read"]},
    "get_project": {"capability_id": "project.detail.read", "scopes": ["projects:read"]},
    "list_project_members": {
        "capability_id": "project.members.read",
        "scopes": ["projects:read"],
    },
    "get_project_configuration": {
        "capability_id": "project.configuration.read",
        "scopes": ["projects:read"],
    },
    "get_project_stage": {"capability_id": "project.stage.read", "scopes": ["projects:read"]},
    "list_project_audit_logs": {
        "capability_id": "project.audit.read",
        "scopes": ["projects:read"],
    },
    "list_actors": {"capability_id": "requirement.actor.read", "scopes": ["requirements:read"]},
    "list_features": {
        "capability_id": "requirement.feature.read",
        "scopes": ["requirements:read"],
    },
    "list_rules": {"capability_id": "requirement.rule.read", "scopes": ["requirements:read"]},
    "get_flow": {"capability_id": "requirement.flow.read", "scopes": ["requirements:read"]},
    "list_notifications": {
        "capability_id": "collaboration.notifications.read",
        "scopes": ["collaboration:read"],
    },
    "get_merge_policy": {"capability_id": "version.policy.read", "scopes": ["versions:read"]},
    "get_activity": {"capability_id": "project.model.read", "scopes": ["requirements:read"]},
    "get_projection": {"capability_id": "project.model.read", "scopes": ["requirements:read"]},
    "list_jobs": {"capability_id": "project.model.read", "scopes": ["requirements:read"]},
    "get_confirmation_basis": {
        "capability_id": "project.model.read",
        "scopes": ["requirements:read"],
    },
    "get_confirmation_summary": {
        "capability_id": "project.model.read",
        "scopes": ["requirements:read"],
    },
    "get_candidate_group": {
        "capability_id": "candidate.read",
        "scopes": ["requirements:read"],
    },
    "preview_candidate": {"capability_id": "candidate.read", "scopes": ["requirements:read"]},
    "get_merge_request": {"capability_id": "version.mr.read", "scopes": ["versions:read"]},
    "preview_merge_request": {
        "capability_id": "version.mr.read",
        "scopes": ["versions:read"],
    },
    "get_diff": {"capability_id": "version.commit.read", "scopes": ["versions:read"]},
    "get_entity_diff": {"capability_id": "version.commit.read", "scopes": ["versions:read"]},
    "preview_scope_impact": {
        "capability_id": "version.commit.read",
        "scopes": ["versions:read"],
    },
    "get_branch": {"capability_id": "version.branch.read", "scopes": ["versions:read"]},
    "get_active_branch": {
        "capability_id": "version.branch.read",
        "scopes": ["versions:read"],
    },
    "get_quality_metrics": {
        "capability_id": "diagnostics.finding.read",
        "scopes": ["diagnostics:read"],
    },
    "get_next_suggestion": {
        "capability_id": "diagnostics.next_suggestion.read",
        "scopes": ["diagnostics:read"],
    },
    "get_prototype_preview": {
        "capability_id": "prototype.read",
        "scopes": ["requirements:read"],
    },
    "get_ai_session": {"capability_id": "ai.read", "scopes": ["requirements:read"]},
    "get_knowledge_config": {
        "capability_id": "knowledge.account.read",
        "scopes": ["knowledge:read"],
    },
    "list_account_knowledge_documents": {
        "capability_id": "knowledge.account.read",
        "scopes": ["knowledge:read"],
    },
    "list_project_knowledge_documents": {
        "capability_id": "knowledge.project.read",
        "scopes": ["knowledge:read"],
    },
    "list_project_creation_choices": {
        "capability_id": "project.creation_choice.read",
        "scopes": ["project.create"],
    },
    "get_shadow_draft": {"capability_id": "shadow.read", "scopes": ["requirements:read"]},
    "ai_explain": {"capability_id": "ai.generate", "scopes": ["generation:invoke"]},
    "interview_project_chat": {
        "capability_id": "project.interview",
        "scopes": ["generation:invoke", "project.create"],
    },
    "export_spl_semantic": {
        "capability_id": "export.spl_semantic",
        "scopes": ["exports:read", "generation:invoke"],
    },
    "export_project": {"capability_id": "export.read", "scopes": ["exports:read"]},
    "inline_export_json": {"capability_id": "export.inline", "scopes": ["exports:read"]},
    "inline_semantic_compare": {"capability_id": "compare.inline", "scopes": ["capabilities:invoke"]},
    "generate_acceptance_criteria_inline": {
        "capability_id": "generation.acceptance_criteria.inline",
        "scopes": ["generation:invoke"],
    },
    "get_job": {"capability_id": "project.model.read", "scopes": ["requirements:read"]},
}

READ_TOOLS = tuple(TOOL_CAPABILITIES)

WRITE_TOOL_CAPABILITIES: dict[str, dict] = {
    "create_project": {"capability_id": "project.create", "scopes": ["project.create"]},
    "update_project": {"capability_id": "project.manage", "scopes": ["projects:manage"]},
    "delete_project": {"capability_id": "project.manage", "scopes": ["projects:manage"]},
    "update_project_configuration": {"capability_id": "project.configuration.manage", "scopes": ["projects:manage"]},
    "update_generation_strategies": {"capability_id": "project.configuration.manage", "scopes": ["projects:manage"]},
    "transition_project_stage": {"capability_id": "project.stage.transition", "scopes": ["projects:manage"]},
    "delete_perception_slot": {"capability_id": "project.perception_slot.delete", "scopes": ["requirements:write"]},
    "update_finding_status": {"capability_id": "diagnostics.finding.write", "scopes": ["diagnostics:write"]},
    "write_actor": {"capability_id": "requirement.actor.write", "scopes": ["requirements:write"]},
    "write_feature": {"capability_id": "requirement.feature.write", "scopes": ["requirements:write"]},
    "write_scenario": {"capability_id": "requirement.scenario.write", "scopes": ["requirements:write"]},
    "write_business_object": {"capability_id": "requirement.business_object.write", "scopes": ["requirements:write"]},
    "write_flow": {"capability_id": "requirement.flow.write", "scopes": ["requirements:write"]},
    "write_domain_rule": {"capability_id": "requirement.rule.write", "scopes": ["requirements:write"]},
    "write_acceptance_criterion": {"capability_id": "requirement.scenario.write", "scopes": ["requirements:write"]},
    "set_scope_kano": {"capability_id": "requirement.scope.kano", "scopes": ["requirements:write"]},
    "update_node_status": {"capability_id": "requirement.node_status.write", "scopes": ["requirements:write"]},
    "mark_notifications_read": {"capability_id": "collaboration.notifications.write", "scopes": ["collaboration:write"]},
    "create_knowledge_workspace": {"capability_id": "knowledge.account.write", "scopes": ["knowledge:write"]},
    "upload_knowledge_document": {"capability_id": "knowledge.account.write", "scopes": ["knowledge:write"]},
    "delete_knowledge_document": {"capability_id": "knowledge.account.write", "scopes": ["knowledge:write"]},
    "retry_knowledge_document": {"capability_id": "knowledge.account.write", "scopes": ["knowledge:write"]},
    "upload_project_knowledge_document": {"capability_id": "knowledge.project.write", "scopes": ["knowledge:write"]},
    "set_project_knowledge_ai_enabled": {"capability_id": "knowledge.project.write", "scopes": ["knowledge:write"]},
    "delete_project_knowledge_document": {"capability_id": "knowledge.project.write", "scopes": ["knowledge:write"]},
    "retry_project_knowledge_document": {"capability_id": "knowledge.project.write", "scopes": ["knowledge:write"]},
    "add_project_member": {"capability_id": "project.members.manage", "scopes": ["projects:manage"]},
    "update_project_member": {"capability_id": "project.members.manage", "scopes": ["projects:manage"]},
    "remove_project_member": {"capability_id": "project.members.manage", "scopes": ["projects:manage"]},
    "create_branch": {"capability_id": "version.branch.write", "scopes": ["versions:write"]},
    "rename_branch": {"capability_id": "version.branch.write", "scopes": ["versions:write"]},
    "delete_branch": {"capability_id": "version.branch.write", "scopes": ["versions:write"]},
    "transfer_branch_responsibility": {"capability_id": "version.branch.write", "scopes": ["versions:write"]},
    "revert_commit": {"capability_id": "version.commit.write", "scopes": ["versions:write"]},
    "update_merge_policy": {"capability_id": "version.policy.write", "scopes": ["versions:write"]},
    "update_account_preferences": {"capability_id": "account.preferences", "scopes": []},
    "apply_changes": {
        "capability_ids": [
            "requirement.actor.write",
            "requirement.feature.write",
            "requirement.scenario.write",
            "requirement.business_object.write",
            "requirement.flow.write",
            "requirement.rule.write",
        ],
        "action_id": "requirement.operations.apply",
        "scopes": ["requirements:write"],
    },
    "apply_and_commit": {"capability_id": "version.commit.write", "scopes": ["requirements:write", "versions:write"]},
    "create_commit": {"capability_id": "version.commit.write", "scopes": ["versions:write"]},
    "create_merge_request": {"capability_id": "version.mr.write", "scopes": ["versions:write"]},
    "review_merge_request": {"capability_id": "version.mr.write", "scopes": ["versions:write"]},
    "close_merge_request": {"capability_id": "version.mr.write", "scopes": ["versions:write"]},
    "merge_merge_request": {"capability_id": "version.mr.write", "scopes": ["versions:write"]},
    "accept_candidate": {"capability_id": "candidate.decide", "scopes": ["requirements:write"]},
    "create_candidate_group": {"capability_id": "candidate.generate", "scopes": ["generation:invoke"]},
    "decide_task": {"capability_id": "collaboration.task.write", "scopes": ["collaboration:write"]},
    "update_requirements_text": {"capability_id": "project.requirements_text.write", "scopes": ["requirements:write"]},
    "confirm_generation_draft": {"capability_id": "generation.draft.confirm", "scopes": ["requirements:write"]},
    "discard_generation_draft": {"capability_id": "generation.draft.discard", "scopes": ["requirements:write"]},
    "confirm_project_creation_draft": {"capability_id": "project.creation_draft.confirm", "scopes": ["project.create"]},
    "accept_project_creation_choice": {"capability_id": "project.creation_choice.decide", "scopes": ["project.create"]},
    "defer_project_creation_choice": {"capability_id": "project.creation_choice.decide", "scopes": ["project.create"]},
    "discard_project_creation_choice": {"capability_id": "project.creation_choice.decide", "scopes": ["project.create"]},
    "discard_project_creation_draft": {"capability_id": "project.creation_draft.discard", "scopes": ["project.create"]},
    "reject_candidate": {"capability_id": "candidate.decide", "scopes": ["requirements:write"]},
    "discard_candidate_group": {"capability_id": "candidate.decide", "scopes": ["requirements:write"]},
    "create_confirmation_task": {"capability_id": "collaboration.task.write", "scopes": ["collaboration:write"]},
    "cancel_task": {"capability_id": "collaboration.task.write", "scopes": ["collaboration:write"]},
    "generate_shadow_draft": {
        "capability_id": "shadow.generate",
        "scopes": ["generation:invoke"],
    },
    "regenerate_shadow_draft": {
        "capability_id": "shadow.generate",
        "scopes": ["generation:invoke"],
    },
    "commit_shadow_draft": {
        "capability_id": "shadow.write",
        "scopes": ["requirements:write"],
    },
    "discard_shadow_draft": {
        "capability_id": "shadow.write",
        "scopes": ["requirements:write"],
    },
    "generate_perception_draft": {
        "capability_id": "perception.draft.generate",
        "scopes": ["generation:invoke"],
    },
    "confirm_perception_draft": {
        "capability_id": "perception.draft.confirm",
        "scopes": ["requirements:write"],
    },
    "discard_perception_draft": {
        "capability_id": "perception.draft.discard",
        "scopes": ["requirements:write"],
    },
    "create_ai_session": {
        "capability_id": "ai.generate",
        "scopes": ["generation:invoke"],
    },
    "send_ai_message": {
        "capability_id": "ai.generate",
        "scopes": ["generation:invoke"],
    },
    "generate_ai_draft": {
        "capability_id": "ai.generate",
        "scopes": ["generation:invoke"],
    },
    "confirm_ai_object_draft": {
        "capability_id": "ai.object_draft.confirm",
        "scopes": ["requirements:write"],
    },
    "discard_ai_object_draft": {
        "capability_id": "ai.object_draft.discard",
        "scopes": ["requirements:write"],
    },
    "resolve_issue": {
        "capability_id": "diagnostics.issue.write",
        "scopes": ["diagnostics:write"],
    },
    "confirm_issue_repair_draft": {
        "capability_id": "diagnostics.issue.write",
        "scopes": ["diagnostics:write"],
    },
    "discard_issue_repair_draft": {
        "capability_id": "diagnostics.issue.write",
        "scopes": ["diagnostics:write"],
    },
    "regenerate_issue_repair_draft": {
        "capability_id": "diagnostics.issue.generate",
        "scopes": ["generation:invoke"],
    },
    "rediagnose_next_suggestion": {
        "capability_id": "diagnostics.next_suggestion.generate",
        "scopes": ["generation:invoke"],
    },
    "generate_prototype_preview": {
        "capability_id": "prototype.generate",
        "scopes": ["generation:invoke"],
    },
    "generate_project_creation_draft": {
        "capability_id": "project.creation_draft.generate",
        "scopes": ["generation:invoke", "project.create"],
    },
    "generate_project_creation_choice": {
        "capability_id": "project.creation_choice.generate",
        "scopes": ["generation:invoke", "project.create"],
    },
    "complete_project_interview": {
        "capability_id": "project.interview",
        "scopes": ["generation:invoke", "project.create"],
    },
    "refine_requirements_text": {
        "capability_id": "project.requirements_text.refine",
        "scopes": ["generation:invoke"],
    },
    "refine_flow": {
        "capability_id": "requirement.flow.refine",
        "scopes": ["generation:invoke"],
    },
    "generate_requirement_draft": {
        "capability_id": "generation.draft.generate",
        "scopes": ["generation:invoke"],
    },
    "generate_candidate_group": {
        "capability_id": "candidate.generate",
        "scopes": ["generation:invoke"],
    },
    "regenerate_candidate_group": {
        "capability_id": "candidate.generate",
        "scopes": ["generation:invoke"],
    },
    "regenerate_candidate_choice": {
        "capability_id": "candidate.generate",
        "scopes": ["generation:invoke"],
    },
    "submit_candidate_operations": {
        "capability_id": "candidate.decide",
        "scopes": ["requirements:write"],
    },
    "add_merge_request_comment": {
        "capability_id": "version.mr.write",
        "scopes": ["versions:write"],
    },
    "resolve_merge_request_comment": {
        "capability_id": "version.mr.write",
        "scopes": ["versions:write"],
    },
    "reopen_merge_request_comment": {
        "capability_id": "version.mr.write",
        "scopes": ["versions:write"],
    },
    "set_active_branch": {
        "capability_id": "version.branch.write",
        "scopes": ["versions:write"],
    },
    "delete_generation_strategies": {
        "capability_id": "project.configuration.manage",
        "scopes": ["projects:manage"],
    },
    "update_project_knowledge_config": {
        "capability_id": "project.configuration.manage",
        "scopes": ["projects:manage"],
    },
    "batch_update_node_status": {
        "capability_id": "requirement.node_status.write",
        "scopes": ["requirements:write"],
    },
    "create_confirmation_tasks_batch": {
        "capability_id": "collaboration.task.write",
        "scopes": ["collaboration:write"],
    },
    "manage_flow_steps": {
        "capability_id": "requirement.flow.write",
        "scopes": ["requirements:write"],
    },
    "manage_flow_transitions": {
        "capability_id": "requirement.flow.write",
        "scopes": ["requirements:write"],
    },
    "manage_business_object_attributes": {
        "capability_id": "requirement.business_object.write",
        "scopes": ["requirements:write"],
    },
    "manage_rule_links": {
        "capability_id": "requirement.rule.write",
        "scopes": ["requirements:write"],
    },
    "update_feature_scope": {
        "capability_id": "requirement.feature.write",
        "scopes": ["requirements:write"],
    },
}
TOOL_CAPABILITIES.update(WRITE_TOOL_CAPABILITIES)
WRITE_TOOLS = tuple(WRITE_TOOL_CAPABILITIES)
