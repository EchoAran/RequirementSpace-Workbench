# Task playbooks and detailed operation guidance

Read this reference when the task involves concrete requirement work: reading/recovering a workspace, analysis or clarification, editing requirements, comparing candidates, confirmations/review tasks, versioning/merging, or conflict recovery. The concise core rules in `SKILL.md` and the live MCP schemas remain authoritative; examples are patterns, not mandatory pipelines.

## Read and recover context

- Start with `get_connection_context` when the authenticated account, connection, scopes, or audience matters.
- Use `list_projects`, then `list_branches` or `get_active_branch` as needed. A branch name/public ID is part of the request context; do not silently treat an old chat's branch as the current target.
- Call `get_workspace_context` or `get_projection` for the selected project and branch. Use the returned `read_ref` and `model_revision` as the current basis. `get_workspace_context` gives compact context and a ReadRef; `get_projection` gives a fuller view with stable references and pagination.
- Read specific objects with `get_object_context` or `query_objects`; use `list_actors`, `list_features`, `list_rules`, and the other list tools when a focused read is cheaper than a full projection.
- Use `get_diff`, `get_entity_diff`, `get_changes` (or `list_history`), `get_activity`, `get_confirmation_summary`, `get_confirmation_basis`, `get_quality_metrics`, `list_tasks`, `get_task`, `list_jobs`, and `get_job` for focused inspection.
- In a new chat or after switching branches, recover from these backend reads. Do not rely on prior chat history, generated files, or local copies as the source of truth.

## Analysis and clarification only

- If the user provides raw requirements and asks for analysis, structure the response around goals, actors, capabilities, scenarios, acceptance criteria, business rules, open questions, and risks. Separate facts stated by the user from open questions and proposals.
- If a project exists, read its current state first and cite stable object references in your summary when useful. If no project exists, work in the conversation only and say that nothing was written to a workspace.
- Inline tools avoid creating a project:
  - `inline_semantic_compare` compares two caller-supplied requirement states.
  - `inline_export_json` exports caller-supplied structured data.
  - `generate_acceptance_criteria_inline` generates acceptance-criteria suggestions from a structured scenario; it needs the account/server model configuration and does not touch a project.
  - `ai_explain` can analyze supplied `requirements` with `question` without a project; with a project, pass `project_ref`, `branch_ref`, and the real scope object expected by the connector (inspect its schema or a `get_object_context`/project read; do not invent a view name as the scope).
  - `generate_requirement_draft` with `kind="actor"` accepts caller `user_requirements` without a project. Other draft kinds require a real project context; do not pretend they are inline.
- Generation tools that accept `project_ref` may create an account-owned draft. Use them only when a draft is useful for the user's goal; do not confirm a draft without explicit user approval.
- If the user asks only to inspect or discuss, do not call write, confirm, commit, or merge tools.

## Write requirements only on explicit authorization

- Before writing, read the workspace/branch and use the returned `model_revision` as `expected_model_revision`. ReadRef is navigation, not the write precondition; pass the revision explicitly.
- Use the narrowest tool for the job:
  - Typed single object: `write_actor`, `write_feature`, `write_scenario`, `write_acceptance_criterion`, `write_business_object`, `write_domain_rule`, `write_flow`; nested tools `manage_business_object_attributes`, `manage_flow_steps`, `manage_flow_transitions`, `manage_rule_links`; and `update_feature_scope`.
  - Multiple related changes: `apply_changes` with typed operations and `client_ref` for dependencies inside the same request. Use one batch only when the changes are one logical operation and order matters.
  - Change plus commit: `apply_and_commit` applies operations and creates the commit in one shared transaction.
- For updates and deletes, pass the stable object reference returned by a read or create tool, e.g. an `object_ref` of `"actor:<logical_uuid>"`, `"feature:<logical_uuid>"`, or the record's returned stable reference. Do not locate an object by name.
- Use a fresh idempotency key for each new business attempt. Never reuse an old key with changed fields, a changed target, or a changed expected revision. After a disconnected request where the outcome is unknown, retry the same request with the original key to recover the original result.
- Ordinary create/update tools must not write `confirmation_status = "confirmed"`. New objects default to unconfirmed. Confirm a node only after the user explicitly confirms it, using `update_node_status` or `batch_update_node_status`, and only with the current revision and authorization.
- Multiple sequential writes advance the model revision. Re-read the workspace (or use one atomic batch) before the next write; do not keep using a revision from before the first write.
- Examples: [existing project](../examples/existing-project-clarify.md), [zero-project build](../examples/zero-project-build.md), [analysis only](../examples/analysis-only.md), [unconfirmed assumptions](../examples/unconfirmed-assumptions.md).

## Candidates and comparisons

- If the user asks to compare requirement states, use `inline_semantic_compare` for two supplied states or `get_diff`/`get_entity_diff` for real references. Do not create candidates merely to compare text.
- If the user asks for alternatives that will be decided later, you may:
  - create explicit candidates with `submit_candidate_operations` (typed operations, no model call), or
  - generate a candidate group with `generate_candidate_group` (model-assisted).
- Inspect candidates with `get_candidate_group`, `list_candidates`, and `preview_candidate`. Preview before accepting when the candidate changes references, relationships, or other material state.
- Present the actual differences and tradeoffs; ask the user which candidate to accept. Use `accept_candidate` only for the user's chosen candidate, `reject_candidate` to reject, and `discard_candidate_group` when the user wants to abandon the group. Do not accept, reject, or discard silently.
- Examples: [candidate comparison](../examples/candidate-compare.md).

## Confirmations, tasks, and review authority

- `get_confirmation_summary` and `get_confirmation_basis` show what is confirmed, assumed, or waiting. Treat `needs_confirmation` and AI assumptions as open, not as user facts.
- To ask a real project member to confirm a node, resolve the member with `list_project_members` and use `create_confirmation_task` or `create_confirmation_tasks_batch` with that member's numeric user ID. Use `list_my_tasks`/`get_task` to see assigned work and `decide_task` only as the authenticated assignee/reviewer.
- For team review, keep the author/reviewer distinction real: a second chat from the same account is not a second reviewer. Independent review requires another valid owner/admin/reviewer as defined by the project policy. A reviewer's task decision or MR review does not grant editor write access.
- Respect protected `main` and project merge policy. Read policy with `get_merge_policy`; read an MR with `get_merge_request` (include the preview view when preparing a merge). Use `review_merge_request` only when the authenticated user is an eligible reviewer; do not bypass a required approval or fabricate a head/base reference.
- Examples: [personal merge](../examples/personal-merge.md), [team review](../examples/team-review.md).

## Versioning, merging, and links

- Use `create_commit` for an existing branch workspace only when the branch has changes the user wants to persist. Use `apply_and_commit` when applying a new change set and committing it atomically. Never claim a commit or merge happened until the tool returns a stable commit/MR reference.
- To merge, inspect the preview's actual `merge_base_public_id`, `source_head_public_id`, `target_head_public_id`, `target_model_revision`, and `policy_revision`; pass those values to `merge_merge_request`. Do not guess merge bases or silently override conflicts. If the head changed, read the new state and ask.
- Use `get_view_link` for Web navigation. Its `view` values correspond to the workbench pages: `overview`, `what`, `flow`, `scope`, `preview`, `repo`, `configuration`; pass `object_ref` for a specific stable object when useful. Return the tool's `links.web` value; do not construct or hardcode a Web host.
- For prototypes and long-running work, use the job/preview tools (`generate_prototype_preview`, `get_prototype_preview`, `generate_shadow_draft`, `get_shadow_draft`, `get_job`, `list_jobs`) and report their real status. Do not claim a generation finished while it is still running or failed.
- Examples: [revision conflict](../examples/revision-conflict.md), [long task reopen](../examples/long-task-reopen.md), [generate, compare, export](../examples/generate-compare-export.md).

## Conflicts, permissions, and recovery

- `401`/auth-required: explain that the Requirement Space connection is not authorized or expired; direct the user to the Codex plugin/MCP OAuth login and retry after authorization. Never ask for a secret to paste into chat.
- `403`: the current account lacks the role, scope, branch responsibility, or review authority. Read the current role/branch state, explain the actual limit, and suggest asking an authorized member; do not work around protected branches or reviewer rules.
- `409 revision_conflict` (or head/workspace revision conflict): another write advanced the basis. Read the current workspace and/or HEAD, report what changed, and ask what the user wants. Do not automatically refresh and force the write; if the user asks to proceed, use a new idempotency key and the newly read revision/head. If a previous request's outcome is unknown, first retry that exact request with its original key to recover its result.
- `409 idempotency_conflict`: the same key was previously used for a different request. Explain the conflict; do not reuse the key for the new intent. Start a new operation with a new key only after confirming the user's intended change.
- `404` or deleted target: read current state and explain. Never find a replacement by matching a name or content. A legitimate retry of the original delete/update with the original key and stable target may recover the original receipt; a new target needs its own operation.
- After any write, report the actual affected object refs, returned revision (if any), and any unresolved questions. Do not invent revisions, receipts, links, or business results.

## Response style

- Be concise and concrete. Distinguish: user-stated facts, user decisions, AI suggestions/assumptions, saved workspace state, and proposed next actions.
- Surface open questions and missing inputs instead of filling them silently. When the user only asked for a subset (analysis, generation, comparison, export), stop at that scope.
- Refer to objects by readable names and stable references when they came from a tool; do not expose internal database primary keys unless the user needs them for a tool call. Web links must come from the connector.
