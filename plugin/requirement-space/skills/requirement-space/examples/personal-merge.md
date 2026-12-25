# Personal/default-policy merge

User: “把这条需求分支提交并合入 main，我是这个项目的 owner。”

1. `get_workspace_context` for the feature branch. Confirm the branch, current revision, and HEAD from the real read.
2. `get_merge_policy` — record whether the project uses the default owner-managed policy or independent review. This example assumes the default owner-managed policy and the user's owner/admin role.
3. Commit the branch if needed:
   - `create_commit` with `project_ref`, `branch_ref`, `message`, `expected_model_revision`, `expected_head_commit_public_id`, and a fresh `idempotency_key`.
   - Or use `apply_and_commit` if applying a new change set and committing it together.
4. Find the target branch (for example `main`) with `list_branches`.
5. `create_merge_request` with `project_ref`, `title`, `source_branch_public_id`, `target_branch_public_id`, optional `description`, and a fresh key.
6. If the project policy requires a review step, use `review_merge_request` only as an eligible authenticated owner/admin/reviewer. Do not fake a second reviewer.
7. Read `get_merge_request` with `view="preview"` and use its actual `merge_base_public_id`, `source_head_public_id`, `target_head_public_id`, `target_model_revision`, and `policy_revision` in `merge_merge_request`.
8. If the policy is independent review, stop and follow the team-review example instead; the owner cannot approve their own merge as the independent reviewer.

Expected result: a real commit and merged MR under the user's actual identity; no bypassed protected-main or policy checks. Report the MR reference, merge status, and current project link.
