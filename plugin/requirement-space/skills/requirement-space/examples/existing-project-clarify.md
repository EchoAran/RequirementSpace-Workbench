# Clarify an existing project

User: “在‘活动报名’项目里帮我补充未识别的参与者，并把报名流程说清楚。”

1. `list_projects` — find the project; if several match, ask which `project_ref`.
2. `get_workspace_context` for the chosen project and branch. Keep the returned `read_ref` and `model_revision` as the read basis.
3. `query_objects`/`get_object_context`, `get_confirmation_summary`, `get_quality_metrics`, `get_next_suggestion` — inspect gaps, existing actors/features, and open assumptions before proposing changes.
4. Clarify only what changes the requirements. For example, ask whether an administrator approves registrations or only checks after the fact.
5. After the user explicitly authorizes the update, write with the current branch and revision:
   - `apply_changes` for a related set, e.g. create the missing actor and update the related feature, with `expected_model_revision` and a fresh `idempotency_key`.
   - Or use `write_actor` with `operation="create"`, `fields`, `project_ref`, `branch_ref`, `expected_model_revision`, and a fresh key.
6. Read back with `get_workspace_context` or `get_object_context`. Report the new object refs and current revision.
7. If the user only asked for clarification, stop after presenting findings and questions — do not call any write tool.

Do not mark an AI-proposed actor or flow as confirmed. Use confirmation tools only after the user actually confirms the content.
