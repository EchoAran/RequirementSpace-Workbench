# Zero-project build with explicit authorization

User: “建一个‘活动报名’项目，目标是把报名、审核和通知理清楚；先建项目，再把已知的参与者写入，未确认的地方标出来。”

1. `get_connection_context` — confirm the authenticated account and scopes.
2. `list_projects` — confirm the account has no matching project. If one already exists, ask whether to reuse it instead of creating another.
3. If the name or initial intent is ambiguous, ask before creating. After explicit user authorization, call:
   - `create_project` with `name`, `initial_intent`, optional `description`, and a fresh `idempotency_key`.
   - The result contains the stable project/branch references and the initial workspace revision.
4. Read the new workspace with `get_workspace_context` (and `list_branches`/`get_active_branch` if the user needs a branch choice). Use the returned `model_revision`.
5. If the user authorized saving the known requirements, use a typed write tool or one atomic batch:
   - For example `apply_changes` with `operations` containing an `actor` and a `feature` create operation and `client_ref` values for dependencies, or separate `write_actor`/`write_feature` calls using the current revision.
   - Pass a fresh `idempotency_key` and the current `expected_model_revision`.
   - Leave unconfirmed facts in their unconfirmed state; never set `confirmation_status` to `confirmed` on a create operation.
6. `get_confirmation_summary` — show open assumptions or candidates to the user.
7. `get_view_link` — return the canonical overview link if the user wants to inspect it in the Web workbench.

Do not call a model-backed generator for the blank project creation itself. Do not create a candidate, commit, or merge request unless that is a separate user-authorized action.
