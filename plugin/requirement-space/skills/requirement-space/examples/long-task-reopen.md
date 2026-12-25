# Long task reopened in a new chat

User: “继续之前那个需求项目，刚才的生成还没跑完。”

1. Do not rely on old chat memory or local files. Start with:
   - `get_connection_context`
   - `list_projects`
   - `get_workspace_context` for the project/branch the user chooses (ask if the target is ambiguous)
2. Use `list_my_tasks` and `get_task` to find assigned collaboration work. Use `list_jobs` and `get_job` to find the real long-running generation/export job.
3. If a job is still running, report its real status and reference; do not start a duplicate generation or export. If it finished, read its result (for example `get_prototype_preview`, `get_shadow_draft`, `get_candidate_group`, or `get_projection`) and continue from that state.
4. If the user switched branches, call `get_active_branch`/`list_branches` and read the chosen branch with `get_workspace_context`. Do not assume the old branch is active.
5. Use `get_view_link` if the user needs the canonical Web page, and report the current refs/status accurately.
6. A new chat is a fresh client with the same authenticated account. It must recover business state from the backend, not from a previous conversation.

Expected result: the user sees the actual current project/branch, open tasks, and job state; no duplicate work and no invented progress.
