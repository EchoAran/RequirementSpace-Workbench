# Compare candidates without accepting one

User: “给出两个拆分方案并比较，先不要采纳，等我选。”

Read `get_workspace_context` first to get the project, branch, and `model_revision`. For a real candidate workflow:

1. If the user only supplied two requirement states as text, use `inline_semantic_compare(left, right)` and do not create candidates.
2. For alternatives to save in the workspace, create explicit candidates with `submit_candidate_operations`:
   - Use a distinct typed `operations` list and a clear `title`/`rationale` for each alternative.
   - Pass `base_revision`, `branch_ref`, and a fresh `idempotency_key` for each submission.
   - Alternatively use `generate_candidate_group` with `generation_type`, `target`, and `candidate_count` when the user wants model-generated alternatives.
3. Read the results with `list_candidates` and `get_candidate_group`; preview each meaningful candidate with `preview_candidate` using the returned `choice_ref`.
4. Compare their actual operations, affected objects, assumptions, and risks. Ask the user which `choice_id` to accept. Do not choose for the user.
5. Only after the user selects one, call `accept_candidate` with `project_ref`, `branch_ref`, `choice_id`, the newly read `expected_model_revision`, and a fresh `idempotency_key`. Use `reject_candidate` for rejected choices and `discard_candidate_group` only if the user wants to abandon the group.
6. If a preview or acceptance returns a revision conflict, follow the revision-conflict example; do not force acceptance.

Expected result: candidates are created and compared, but no candidate is accepted until the user chooses one.
