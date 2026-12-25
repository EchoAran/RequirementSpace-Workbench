# Stale revision or changed HEAD

Scenario: an edit was prepared from revision 4, but the write returns a revision conflict because another session has advanced the workspace to revision 6.

1. Stop. Do not immediately retry with a newer revision and do not overwrite the other change.
2. Read the current state with `get_workspace_context` (and, for version operations, the current branch HEAD and merge preview).
3. Explain what changed since the basis you used, using object refs/names from the two reads. Distinguish the user's intended change from the concurrent change.
4. Ask the user whether to redo the edit on the new state or abandon it.
5. If the user confirms a new attempt:
   - Use the newly read `expected_model_revision` (and new HEAD/preview values for version operations).
   - Use a new `idempotency_key`; never reuse the old key with a changed revision or payload.
   - Prefer one atomic `apply_changes`/`apply_and_commit` when the user's batch must stay together.
6. If the original request had an unknown outcome after a disconnect, retry the identical old request with the original key first to recover any committed receipt; then read current state before deciding on a new attempt.
7. If `head_changed` occurs during a commit or merge, re-read the branch/MR preview. Do not merge with stale base/source/target values.

Expected result: the conflict is reported honestly and the user decides whether a new operation should be made.
