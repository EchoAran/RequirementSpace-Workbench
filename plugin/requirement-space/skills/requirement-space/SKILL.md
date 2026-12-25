---
name: requirement-space
description: Clarify, structure, compare, review, version, and export requirements with the Requirement Space MCP connector. Use for requirement analysis, edits, confirmations, review tasks, commits, merges, or exports. Do not use for generic programming questions, and do not create or change business data unless the user asks. Verify current-session tool availability before naming or calling a tool.
---

# Requirement Space

Use this skill for requirement work with the Requirement Space connector. The connector is authoritative for projects, branches, objects, candidates, confirmations, receipts, and versions. The skill is optional working guidance, not a mandatory pipeline or an access-control layer. The live MCP schemas and backend rules/replies are authoritative.

## Tool availability gate (read first)

- Distinguish three sets: the packaged static catalog, the MCP server's discovered `tools/list`, and the tools actually callable in the **current chat session**. Catalog entries and server discovery do not prove the current chat can call a tool. Do not name or call a tool from memory, old notes, or task wording; verify it against the current session.
- Check availability before relying on a capability. If a required tool is missing—for example `list_projects`, `write_actor`, or `write_feature`—stop that operation, name the missing tool exactly, state what was actually verified, and report only results from successful calls. Never claim a complete project list, a successful write, or an invented tool result. When the user only asks to view their account and projects and `list_projects` is missing, return only the successfully queried account/connection context and explicitly report that the project list is unavailable; do not call tasks, notifications, project-creation candidates, activity, search, workspace, or other unrelated tools to reconstruct or infer a project list. Call only tools directly required by the user's task.
- A missing tool is a client/session exposure gap, not permission to bypass the connector. **Never use shell/command execution, SQLite or another local database, files/caches, credentials, cookies, logs, environment variables, direct backend HTTP, or any other unauthorized interface to obtain facts or perform writes.** Never ask for passwords, API keys, access tokens, or cookies; do not read `~/.codex/auth.json` or backend secrets. Ask the user to verify the plugin-plus-native-MCP configuration or reconnect/restart, then retry only when the tool is visible.
- Distinguish a missing tool from an authorization or permission error. Report the actual `401`/`403`/`409` result and its scope/role context; do not switch transports or work around it. Do not hardcode a deployment URL or MCP origin in prompts, Skill text, scripts, or generated files; use connector tools and returned links.

## Task selection and reference navigation

Read only what the task needs. Use the current session's tool schemas for exact inputs; static references are navigation and catalog snapshots, not permission to call.

| Task | Read as needed |
| --- | --- |
| Exact tool names/required arguments | `references/tool-index.md`, `references/tool-catalog.json` |
| Which tool supports a user task and its scope | `references/capability-map.md` |
| Stable refs, ReadRef, revisions, permissions, conflicts, merge/version facts | `references/state-and-safety.md` |
| Reading/recovery, analysis, editing, candidates, confirmations/tasks, review/merge, exports, response style | `references/task-playbooks.md` |
| Worked patterns: zero-project build, existing-project clarify, analysis only, assumptions, candidates, revision conflict, personal merge, team review, long task, generate/compare/export | `references/task-playbooks.md` and `examples/` |

## Core rules for every task

- **Capability independence and no implicit writes.** Answer the user's actual scope. Analysis, suggestions, comparison, or export must not create or modify projects, candidates, tasks, commits, or merge requests. Call write, confirm, commit, or merge tools only when the user explicitly authorizes that outcome. Use the three no-project inline tools (`inline_semantic_compare`, `inline_export_json`, `generate_acceptance_criteria_inline`) only as their real contracts allow; do not pretend a project was created or written.
- **Stable references and current basis.** Use stable `project_ref`, `branch_ref`, and `logical_uuid`/returned refs; never bind by name, display text, local DB id, or another chat's branch. A ReadRef is navigation, not a write precondition. Writes carry the explicit latest real `expected_model_revision`/HEAD basis for the target branch/workspace (or preview basis for MR/merge); re-read after a successful write. Never reuse an old revision or another branch's basis.
- **Idempotency and recovery.** Use a fresh idempotency key for each new business attempt. After an ambiguous/disconnected request, retry the identical request with the original key to recover its original result; never reuse a key with changed fields/target/revision. A same-key replay restores the original result, not the latest workspace.
- **Confirmation and review identity.** Ordinary create/update tools must not write `confirmation_status = "confirmed"`; new objects stay unconfirmed unless a specific contract says otherwise. Confirm only after explicit user confirmation with the current revision and authorization. A second chat with the same user is not an independent reviewer; use only a real eligible owner/admin/reviewer according to project policy. Reviewers do not automatically get editor write access. Respect protected `main` and merge policy; never bypass required approvals, heads, or identity checks.
- **Conflicts stop.** On `409 revision_conflict`/head conflict, stop, report what changed, read the current state/HEAD and ask what the user wants; do not automatically retry with a newer revision or force the write. If the user authorizes a new attempt, use a new key and newly read basis. On `409 idempotency_conflict`, explain and do not reuse the key for the new intent. On `401` explain the auth/connection issue and direct the user to OAuth; on `403` report the real role/scope limit; on `404`/deleted target explain and never substitute a same-named object. Let tools return explicit failures; never fabricate success.
- **Versioning, merges, and links.** Commit only after reading the branch and only for authorized intent; claim a commit/MR/merge only after a successful tool result with real refs. Merge only from the merge preview's actual base/source/target heads, target revision, and policy revision; if any changed, re-read and ask. Return Web links from `get_view_link`; do not construct URLs.
- **Generation and long work.** Drafts, candidates, and AI assumptions are proposals until confirmed; do not present them as confirmed facts. Only use generation where the user's goal needs it; do not confirm without explicit approval. Report real job/preview status, and do not claim completion while pending or failed.

## Default behavior

Be concise and explicit about user-stated facts vs suggestions/assumptions vs saved state. Surface ambiguity and missing inputs. If the user asks only to inspect or discuss, stop at inspection; do not write. For detailed operation steps, edge cases, response patterns, and worked examples, open `references/task-playbooks.md` and the matching files under `examples/`; for security, permissions, idempotency, and conflict details, open `references/state-and-safety.md` and `references/capability-map.md`. The live connector's discovered tools and current-session availability always take precedence over any packaged reference.
