# Unconfirmed assumptions and AI proposals

User: “先把你推断的支付重试规则放进去，但还没确认。”

1. Read the branch with `get_workspace_context`; identify the target feature/flow and current `model_revision`.
2. If the user only wants a proposal and does not want the workspace changed, keep it in the conversation, or use a candidate (`submit_candidate_operations` with typed operations) instead of a direct write.
3. If the user explicitly asks to save the assumption in the workspace:
   - Use `apply_changes`/`write_*` with the assumption content, branch, current `expected_model_revision`, and a fresh `idempotency_key`.
   - Do not include a `confirmation_status` of `confirmed`; ordinary writes leave the object unconfirmed.
   - Label the response as “已写入为待确认假设”, not as a confirmed business rule.
4. Call `get_confirmation_summary` and/or `get_confirmation_basis` to show the open assumption.
5. When the user later explicitly says “确认这条规则”, use `update_node_status` (or `batch_update_node_status` for multiple nodes) with the real `node_kind`, `node_id`, current revision, and a fresh key. For an assigned reviewer, use `create_confirmation_task` with the member's numeric user ID and let that reviewer use `decide_task`.
6. Never treat silence, a previous chat, or an AI summary as confirmation. Never call `decide_task` or `update_node_status` as another user.
