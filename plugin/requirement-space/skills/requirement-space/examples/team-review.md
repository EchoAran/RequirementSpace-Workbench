# Team review with independent approval

User: “这个项目开了 independent_review。把需求分支提 MR，安排另一位同事审核。”

1. Read the branch/workspace and call `get_merge_policy`; confirm that the project really uses independent review.
2. Commit the ready branch with `create_commit` (or `apply_and_commit`) using the real revision/HEAD and a fresh key.
3. `list_project_members` — find another active owner/admin/reviewer who is eligible and is not the MR author. Do not use the author's second session or invent a member.
4. `create_merge_request` with the source and target branches. The MR records the real author.
5. To ask for a specific node decision, use `create_confirmation_task`/`create_confirmation_tasks_batch` with `assigned_to_user_id` set to that member's numeric user ID and the real node kind/id. Report the stable task ref to the user; the assigned reviewer uses `list_my_tasks`, `get_task`, and `decide_task` in their own authenticated session.
6. The reviewer reviews the MR with `review_merge_request` using their own identity. The author/another eligible approver then reads `get_merge_request` with `view="preview"` and merges with the exact preview fields via `merge_merge_request` when policy allows.
7. Never call `review_merge_request` as the author to satisfy independent review, and never treat a task approval as editor permission. A reviewer's decision does not let them write requirements if they are not an editor.

Expected result: two distinct real users, a recorded review, and a merge only after the policy's approval exists. If only one account is available, stop and explain the missing reviewer instead of bypassing the policy.
