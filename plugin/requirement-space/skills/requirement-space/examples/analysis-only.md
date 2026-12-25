# Analysis only, without creating anything

User: “分析这段需求，列出角色、关键场景、验收标准和歧义，不要创建项目，也不要写进任何工作区。”

1. If the user supplied text and no project is identified, do not call project or write tools.
2. If a project is identified, call `get_workspace_context` (and focused read tools) first; otherwise use the supplied text only.
3. Respond with:
   - user-stated goals and facts,
   - proposed actors/features/scenarios/acceptance criteria clearly labelled as suggestions,
   - open questions and ambiguities,
   - risks or conflicting statements.
4. Optional inline tools that do not mutate a project:
   - `ai_explain` with `question` and `requirements` (requires the configured model).
   - `inline_semantic_compare` when the user supplied two requirement states to compare.
   - `inline_export_json` when the user supplied structured data to export.
5. Do not call `create_project`, `generate_*_draft`, `write_*`, `apply_changes`, `create_commit`, `create_candidate_group`, `create_confirmation_task`, `create_merge_request`, or `merge_merge_request`.

Result: a useful analysis in the conversation; zero new projects, drafts, candidates, tasks, commits, or merge requests.
