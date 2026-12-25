# Requirement Space MCP tool index

Generated from a live MCP tools/list response; 156 tools.
Use the live connector schema and this index only as an index of real tools;
the backend/shared application contract is authoritative for behavior.
Before naming a tool, verify it here or against the live tool list. If neither
is readable, say that you cannot verify the exact tool name; do not guess.

Zero-project tools from this catalog (no project creation or implicit write):

- `generate_acceptance_criteria_inline` — acceptance-criteria suggestions; needs model configuration
- `inline_semantic_compare` — compare two supplied requirement states
- `inline_export_json` — export supplied JSON

| Tool | Required arguments | Description |
| --- | --- | --- |
| `accept_candidate` | — | Accept a choice candidate through the same candidate decision service used by Web. |
| `accept_project_creation_choice` | — | Accept one explicit project-creation choice and provision its project. |
| `add_merge_request_comment` | — | Add a comment to a merge request. |
| `add_project_member` | — | Add an existing account to a project with an explicit role. |
| `ai_explain` | — | Explain requirements or a workspace scope with the configured model. |
| `apply_and_commit` | — | Apply typed operations, including deletes, and create the branch commit in one shared transaction. |
| `apply_changes` | — | Apply typed requirement operations through the shared apply engine. Each operations item is {"op":"create\|update\|delete","kind":"actor\|feature\|scenario\|acceptance_criterion\|business_object\|flow\|domain_rule","client_ref":"<your temporary key>","fields"… |
| `batch_update_node_status` | — | Batch update confirmation status for multiple nodes with the same status. |
| `cancel_task` | — | Cancel a confirmation task through the shared task service. |
| `close_merge_request` | — | Close an open merge request as the authenticated project member. |
| `commit_shadow_draft` | — | Commit a ready shadow draft into its workspace through the shared atomic write path. |
| `complete_project_interview` | — | Finish the project interview and create a project creation draft. |
| `confirm_ai_object_draft` | — | Confirm an AI object generation draft into the requirement model. |
| `confirm_generation_draft` | — | Confirm an explicit actor/feature/flow/scenario/acceptance-criteria/scope generation draft through its shared service. |
| `confirm_issue_repair_draft` | — | Confirm an issue-repair draft into the requirement model. |
| `confirm_perception_draft` | — | Confirm a perception slot-filling draft into requirement entities. |
| `confirm_project_creation_draft` | — | Confirm an existing project creation draft through the shared creation service. |
| `create_ai_session` | — | Create an AI add/edit session for a project target. |
| `create_branch` | — | Create a task branch from an explicit source branch or commit. |
| `create_candidate_group` | — | Create a real choice group from explicit candidate proposals; no model call is required. |
| `create_commit` | — | Create a commit for the current branch workspace using shared version-control rules. |
| `create_confirmation_task` | — | Create a real confirmation task for one node and assigned project member. |
| `create_confirmation_tasks_batch` | — | Create one confirmation task covering multiple target nodes. |
| `create_knowledge_workspace` | — | Create the account knowledge workspace through the shared knowledge service. |
| `create_merge_request` | — | Create a real merge request between a source and target branch. |
| `create_project` | — | Create a blank project from explicit name and initial intent without any model call. |
| `decide_task` | — | Decide a confirmation task using the shared task service and real project role. |
| `defer_project_creation_choice` | — | Defer an explicit project-creation choice group. |
| `delete_branch` | — | Delete a branch as an authorized project member. |
| `delete_generation_strategies` | — | Reset project generation strategies to defaults (owner/admin only). |
| `delete_knowledge_document` | — | Delete one account knowledge document. |
| `delete_perception_slot` | — | Delete the current perception slot from a branch workspace. |
| `delete_project` | — | Delete a project as its authorized owner; this is destructive. |
| `delete_project_knowledge_document` | — | Delete one project knowledge document. |
| `discard_ai_object_draft` | — | Discard an AI object generation draft. |
| `discard_candidate_group` | — | Discard a whole choice group through the shared decision service. |
| `discard_generation_draft` | — | Discard an explicit generation draft owned by the current account. |
| `discard_issue_repair_draft` | — | Discard an issue-repair draft. |
| `discard_perception_draft` | — | Discard a perception slot-filling draft. |
| `discard_project_creation_choice` | — | Discard an explicit project-creation choice group. |
| `discard_project_creation_draft` | — | Discard an existing project creation draft owned by the current account. |
| `discard_shadow_draft` | — | Discard a shadow preview draft without writing it to the workspace. |
| `export_project` | — | Export the project from its real branch state; returns content and stable refs, not a duplicate frontend database. |
| `export_spl_semantic` | — | Export a project branch as semantic SPL using the configured model. |
| `generate_acceptance_criteria_inline` | — | Generate acceptance-criteria suggestions directly from a structured scenario without creating or touching any project. Requires the account or server model configuration. |
| `generate_ai_draft` | — | Generate an AI object draft from a ready AI add/edit session. |
| `generate_candidate_group` | — | Generate a candidate choice group with the configured model. |
| `generate_perception_draft` | — | Create or regenerate a perception slot-filling draft for a branch workspace. |
| `generate_project_creation_choice` | — | Generate project creation candidates without creating a project. |
| `generate_project_creation_draft` | — | Generate a project creation draft from requirements without creating a project. |
| `generate_prototype_preview` | — | Start prototype preview generation for a branch workspace. |
| `generate_requirement_draft` | — | Generate or regenerate typed requirement drafts for actor/feature/flow/scenario/acceptance-criteria/scope. |
| `generate_shadow_draft` | — | Prepare or generate a shadow preview draft for a branch workspace. |
| `get_active_branch` | — | Read the current account's active branch preference for a project. |
| `get_activity` | — | Read workspace activity events after a cursor. |
| `get_ai_session` | — | Read an AI add session and optionally its messages within a project. |
| `get_branch` | — | Read one branch's detail with its permissions and head commit. |
| `get_candidate_group` | — | Read one candidate group with its choices in a branch workspace. |
| `get_changes` | — | Read recent commits/changes on a project branch with ReadRefs and pagination. |
| `get_confirmation_basis` | — | Read confirmation bindings for a branch workspace. |
| `get_confirmation_summary` | — | Read confirmation task and AI-assumption summary for a branch workspace. |
| `get_connection_context` | — | Return the authenticated account, connection, audience and scopes for this MCP session. |
| `get_diff` | — | Compute semantic differences between refs for a project. |
| `get_entity_diff` | — | Read one entity's semantic diff between refs. |
| `get_flow` | — | Read flow paths, object usage, transitions, or one flow transition. |
| `get_job` | — | Read the same A07 job projection returned to Web by stable job ref. |
| `get_knowledge_config` | — | Read whether the knowledge base is enabled. |
| `get_merge_policy` | — | Read the project merge policy and its revision. |
| `get_merge_request` | — | Read merge request detail or its three-way merge preview. |
| `get_next_suggestion` | — | Read the next suggestion or the rediagnose status for a branch stage. |
| `get_object_context` | — | Read a stable object ref and its directly related object refs. |
| `get_project` | — | Read project detail and workspace context through the shared project service. |
| `get_project_configuration` | — | Read project configuration and generation strategy settings. |
| `get_project_stage` | — | Read What/How/Scope stage progress for a branch workspace. |
| `get_projection` | — | Read the shared workspace projection in the requested scope with ReadRef and cursor. |
| `get_prototype_preview` | — | Read the latest prototype preview for a branch workspace. |
| `get_quality_metrics` | — | Read aggregated issue-repair and choice quality metrics for a project. |
| `get_shadow_draft` | — | Read the active shadow preview draft or one draft by draft id. |
| `get_task` | — | Read one collaboration task by its stable task ref within a project. |
| `get_view_link` | — | Build the canonical Web link for a project/branch view or stable object ref. |
| `get_workspace_context` | — | Read a workspace ReadRef and compact project context; set include_objects to include object summaries. |
| `inline_export_json` | — | Export caller-provided structured JSON without a project, commit or candidate. |
| `inline_semantic_compare` | — | Compare two caller-provided requirement states without creating a project. |
| `interview_project_chat` | — | Send the interview conversation history to the project interview model. |
| `list_account_knowledge_documents` | — | List documents in one account knowledge workspace. |
| `list_actors` | — | List actors in a branch workspace with stable logical refs. |
| `list_branches` | — | List branches in a project with stable branch refs. |
| `list_candidates` | — | List open choice groups and their stable candidate refs. |
| `list_features` | — | List features with scenarios and scope in a branch workspace. |
| `list_findings` | — | List findings for a workspace without mutating finding status. |
| `list_history` | — | Alias for get_changes; reads commit history. |
| `list_jobs` | — | List job projections for a project with stable job refs. |
| `list_merge_requests` | — | List merge requests for one project with stable MR refs and status. |
| `list_my_tasks` | — | List tasks assigned to or created by the current account; project ref is optional. |
| `list_notifications` | — | List notifications for the current account. |
| `list_project_audit_logs` | — | Read project audit logs with optional filters. |
| `list_project_creation_choices` | — | List open project creation choice groups, or read one by group id. |
| `list_project_knowledge_documents` | — | List project knowledge documents. |
| `list_project_members` | — | List project members with their roles and status. |
| `list_projects` | — | List projects visible to the current delegated account. |
| `list_rules` | — | List domain rules and links, or read one rule by stable rule ref. |
| `list_tasks` | — | List tasks for one project, optionally at a branch workspace. |
| `manage_business_object_attributes` | — | Create, update or delete business-object attributes through the shared apply engine. |
| `manage_flow_steps` | — | Create, update, delete or reorder flow steps through the shared apply engine. |
| `manage_flow_transitions` | — | Create, update or delete flow transitions through the shared apply engine. |
| `manage_rule_links` | — | Create, update, delete or replace rule links through the shared apply engine. |
| `mark_notifications_read` | — | Mark explicit account notifications as read. |
| `merge_merge_request` | — | Merge a reviewed merge request using explicit base/source/target heads and resolutions. |
| `preview_candidate` | — | Dry-run a typed-operations candidate without changing the model. |
| `preview_merge_request` | — | Precompute an MR change summary between two branch heads without creating an MR. |
| `preview_scope_impact` | — | Preview the impact of changing a feature scope status. |
| `query_objects` | — | Query stable objects in a workspace, optionally filtered by kind or text. |
| `rediagnose_next_suggestion` | — | Trigger next-suggestion rediagnosis for a branch stage. |
| `refine_flow` | — | Run bounded flow refinement and create a candidate choice group. |
| `refine_requirements_text` | — | Refine the project requirements document with the configured model. |
| `regenerate_candidate_choice` | — | Regenerate one candidate choice with the configured model. |
| `regenerate_candidate_group` | — | Regenerate a candidate choice group with the configured model. |
| `regenerate_issue_repair_draft` | — | Regenerate an issue-repair draft with the configured model. |
| `regenerate_shadow_draft` | — | Regenerate an existing shadow preview draft with optional feedback. |
| `reject_candidate` | — | Reject one choice candidate through the shared decision service. |
| `remove_project_member` | — | Remove a project member as an authorized owner. |
| `rename_branch` | — | Rename a branch or update its description through the shared version service. |
| `reopen_merge_request_comment` | — | Reopen a resolved merge request comment. |
| `resolve_issue` | — | Resolve a project issue through the shared issue-repair service. |
| `resolve_merge_request_comment` | — | Resolve an active merge request comment. |
| `retry_knowledge_document` | — | Retry ingestion of one account knowledge document. |
| `retry_project_knowledge_document` | — | Retry ingestion of one project knowledge document. |
| `revert_commit` | — | Revert a commit onto the current branch as a new commit. |
| `review_merge_request` | — | Record the authenticated reviewer decision on a merge request; reviewer rights never become edit rights. |
| `send_ai_message` | — | Send a message in an AI add/edit session and return the assistant reply. |
| `set_active_branch` | — | Set the current account's active branch preference for a project. |
| `set_project_knowledge_ai_enabled` | — | Enable or disable AI use of one project knowledge document. |
| `set_scope_kano` | — | Skip or reset scope Kano analysis for the explicit branch workspace. |
| `submit_candidate_operations` | — | Submit a typed-operations candidate group without changing the model. |
| `transfer_branch_responsibility` | — | Transfer branch responsibility to an explicit user. |
| `transition_project_stage` | — | Advance the project stage through the shared stage transition service. |
| `update_account_preferences` | — | Update the authenticated account preferred locale. |
| `update_feature_scope` | — | Create or update a feature scope record through the shared apply engine. |
| `update_finding_status` | — | Update a finding override status through the shared diagnostics service. |
| `update_generation_strategies` | — | Update project generation strategy configuration. |
| `update_merge_policy` | — | Update the project merge policy with an explicit policy revision precondition. |
| `update_node_status` | — | Update a node confirmation status through the shared node-status command. |
| `update_project` | — | Update explicit project name and description through the shared project service. |
| `update_project_configuration` | — | Update project content-locale configuration through the shared configuration service. |
| `update_project_knowledge_config` | — | Enable or disable project knowledge base use (owner/admin only). |
| `update_project_member` | — | Change a project member role or status. |
| `update_requirements_text` | — | Update the explicit project requirements document with an expected workspace revision. |
| `upload_knowledge_document` | — | Upload a base64-encoded account knowledge document. |
| `upload_project_knowledge_document` | — | Upload a base64-encoded project knowledge document. |
| `write_acceptance_criterion` | — | Create/update/delete an acceptance criterion. Create fields: content (full Given/When/Then text), optional position, scenario={kind:'scenario', logical_uuid:'<uuid>'}. Update fields: content; delete needs no fields. Update/delete require object_ref 'acceptanc… |
| `write_actor` | — | Create/update/delete an actor. Create/update fields: name, description. Update/delete require object_ref 'actor:<logical_uuid>'. Example create: {operation:'create', fields:{name:'Student', description:'...'}}. |
| `write_business_object` | — | Typed business_object create/update/delete through the shared requirement apply engine. Create uses fields; update/delete require object_ref '<kind>:<logical_uuid>'. |
| `write_domain_rule` | — | Typed domain_rule create/update/delete through the shared requirement apply engine. Create uses fields; update/delete require object_ref '<kind>:<logical_uuid>'. |
| `write_feature` | — | Create/update/delete a feature. Create fields: name, description, optional actors=[{'kind':'actor','logical_uuid':'<uuid>'}], and optional parent={'kind':'feature','logical_uuid':'<uuid>'}; omit parent for a top-level business feature. Update/delete require o… |
| `write_flow` | — | Typed flow create/update/delete through the shared requirement apply engine. Create uses fields; update/delete require object_ref '<kind>:<logical_uuid>'. |
| `write_scenario` | — | Create/update/delete a scenario. Create fields: name, content, feature={'kind':'feature','logical_uuid':'<uuid>'}, actor={'kind':'actor','logical_uuid':'<uuid>'}. Update fields: name and/or content; delete needs no fields. Update/delete require object_ref 'sc… |
