# Generate, compare, and export independently

Use the exact tool names below. Before answering a question about which tools apply, read `references/tool-index.md` or check the live `tools/list`; if neither is available, say that you cannot verify the exact names instead of guessing.

User: “不要建项目。根据我给的这个场景生成几条验收标准建议，比较两版需求，并把第二版导出为 JSON。”

1. Generate suggestions without a project:
   - `generate_acceptance_criteria_inline` with `scenario_name`, `scenario_content`, optional actor/feature context, and `user_requirements`.
   - If the account/server has no model configuration, say so and provide analytical acceptance-criteria suggestions in the conversation instead of claiming generation succeeded.
   - Do not call `create_project` or a draft tool; present the returned suggestions as proposals, not confirmed requirements.
2. Compare the two supplied requirement states:
   - `inline_semantic_compare` with `left` and `right`; report the real `entries`, `changed`, and `equal` result.
   - If the two states are real workspace references, use `get_diff`/`get_entity_diff` instead.
3. Export the second caller-supplied state:
   - `inline_export_json` with `payload`; report the returned `input_hash` and media type.
   - If the user really means an existing workspace/commit, use `export_project` with the exact `project_ref`, branch or (`read_ref` for JSON export only), and supported format (`markdown`, `json`, or `spl_syntax`); `export_spl_semantic` is the model/skill-assisted SPL semantic export.
4. State clearly that no project, candidate, task, commit, or merge request was created. Return the actual generated suggestions, comparison result, and export content/hash.
