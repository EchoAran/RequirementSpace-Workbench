# State, references, permissions, and recovery

This reference explains the shared Requirement Space rules the skill relies on. The live MCP tool schemas and the backend's shared application contracts remain authoritative.

## Tool availability: catalog, discovery, and current session

The packaged static tool catalog, the connected MCP server's `tools/list`, and the tools exposed to the current chat are three different sets. A tool can be listed statically and discovered by the server yet be absent from the current chat's callable tools. Before claiming a capability, check the current session's tool availability.

If a needed tool such as `list_projects`, `write_actor`, or `write_feature` is missing, report the exact missing name and stop the dependent operation. Return only parts successfully retrieved through real tool calls; do not claim a complete project list or a completed write. When only account and project viewing is requested and `list_projects` is missing, return only the successful account/connection context and say the project list is unavailable; do not call tasks, notifications, project-creation candidates, activity, search, workspace, or other unrelated tools to reconstruct or infer a project list. Do not turn to shell commands, SQLite or another local database, local files or caches, credentials, cookies, logs, environment variables, or unauthorized direct HTTP as a fallback. Ask the user to verify the Requirement Space connection (plugin with native MCP registration on current desktop builds) and retry after the tool appears. Missing tools are separate from `401`/`403`: report the actual authorization or permission result without bypassing it. Deployment origins are supplied by host configuration or the optional plugin build; never hardcode them in the Skill or a prompt.

## Stable references

- Project: `project_ref` is the project public ID (the same value used as `project_id` in Web paths).
- Branch: `branch_ref` is a branch public ID or branch name. A write must name its branch explicitly unless the tool contract says otherwise; never treat a previous chat's branch as the target.
- Workspace: the pair `(project_ref, branch_ref)`. Do not use a database workspace ID as an external reference.
- Requirement object: use the stable `logical_uuid` returned by read/create tools. Typed tools accept `object_ref` values such as `"actor:<logical_uuid>"`, `"feature:<logical_uuid>"`, `"scenario:<logical_uuid>"`, or the explicit reference object returned by the tool.
- Commit: the immutable commit public ID. HEAD is separate and is carried by the branch.
- Merge request: the MR public reference returned by `create_merge_request`/list tools.
- Task: the collaboration task's stable `task_ref`.
- Connection: the user's OAuth connection reference when shown by connection/context tools.

Never bind an object by name, display text, or a numeric primary key from another response. If an object was deleted, a new object with the same name is not the old object.

## ReadRef is navigation, not a write precondition

A ReadRef returned by workspace/projection/commit reads identifies the basis that was read. It may be workspace, branch-head, or commit shaped. Use it to read more state or build a link; it is not a replacement for an explicit write precondition.

Typed writes carry an explicit `expected_model_revision` (branch workspace revision). Version commits and merges carry explicit HEAD/revision bases according to their tool contracts. Always take these values from the latest real read for the target branch/workspace or from the preview returned for that specific operation. Do not derive them from a different branch or a previous chat.

After each successful write the model revision can advance. If you need another write, read again (or use a single atomic `apply_changes`/`apply_and_commit` when the operations belong together). Never carry an old revision forward automatically.

## Idempotency and receipts

- A new business attempt gets a new key. Reusing a key with different fields, target, or expected revision is an idempotency conflict, not a retry.
- After a network interruption or ambiguous timeout, retry the same request with the original key and original payload. This is how the backend recovers an already-committed result without repeating side effects.
- A same-key replay restores the original successful result, including the original revision/ReadRef from that operation. It does not apply the latest workspace state.
- On `revision_conflict`, read the new state and explain the change. Do not automatically retry with a newer revision. If the user wants the new operation, start a new attempt with a new key and the newly read revision.
- Do not merge two different user intents under one key just because the text looks similar.

## Permissions and identities

- OAuth scopes gate which capability families are available; the authenticated account's real project membership and branch responsibility decide write/review/merge permission. A valid token does not override project roles or protected branches.
- The backend uses the same identity for Cookie HTTP and OAuth MCP. Reviews, task decisions, confirmations, commits, and merges record the real authenticated user.
- A second session, browser window, or chat using the same account is still the same user. Independent review requires another real eligible reviewer/owner/admin according to the project's merge policy.
- Reviewers can perform assigned review/decision actions; they do not automatically become editors. Do not attempt to perform another member's task or approval.
- Protected `main` evolves through the project's merge-request policy. Never bypass a protection, approval, or required head check.

## Confirmation and source distinctions

- Manual typed writes create objects in an unconfirmed/needs-confirmation state unless a specific tool contract says otherwise. `confirmed` must not be written through ordinary create/update fields.
- AI-generated drafts, candidates, and assumptions are proposals until a real confirmation/decision step saves them. Do not present an AI suggestion as a user-confirmed fact.
- Direct confirmation tools are explicit decisions with their own authorization and revision requirements. `get_confirmation_summary` and `get_confirmation_basis` distinguish confirmed objects, open assumptions, and assigned tasks.
- When a node or candidate changes, previously recorded confirmation may become stale. Read the current confirmation state rather than assuming an old confirmation still applies.

## Conflict and failure handling

| Situation | What to do |
| --- | --- |
| Authorization missing/expired (`401`/auth-required) | Ask the user to complete or retry the Requirement Space OAuth login in Codex; do not request secrets in chat. |
| Forbidden (`403`) | Read actual role/branch state; explain the limit; do not bypass or impersonate. |
| Revision or HEAD conflict (`409` with revision/head conflict) | Read current state/HEAD/preview; explain what changed; ask before retrying. Use a new key for a new user-authorized attempt. |
| Idempotency conflict (`409`) | The key was used for a different request; report it and create a new attempt only for the new authorized intent. |
| Target not found (`404`/deleted) | Read current state, explain, and ask. Never match by name/content. An exact original retry may recover the old receipt. |
| Network interruption | Retry the identical request/key first; read back the result. Do not issue a second new-key write blindly. |
| Ambiguous business wording | Ask a focused clarifying question and mark any unconfirmed proposal as an assumption. |

## Merge and version facts

- `create_commit` persists a branch workspace as an immutable commit. `apply_and_commit` applies the operations and creates the commit in the same shared transaction.
- A merge is based on the merge preview's actual base/source-head/target-head/target-revision/policy values. Do not invent or reuse these from another branch/MR.
- Personal/default policies and independent-review policies differ. Read the policy and the MR's current state; only the eligible authenticated user can perform the allowed review/merge action.
- Export tools read a workspace, branch head, or commit according to their contract. Use the exact reference the user asked for and report the format/media type actually returned.
