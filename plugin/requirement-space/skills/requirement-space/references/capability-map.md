# Requirement Space capability map

Generated from B01 capability coverage `b01.capability-coverage.v8` and
checked against a live MCP tools/list (156 tools).
Tools are grouped by capability; use `tool-index.md` and the live connector
for exact arguments. This map is routing guidance, not a second business contract.

## ai_interaction

- **ai.generate** — AI 解释、协作添加与对象草稿生成
  - tools: `ai_explain`, `create_ai_session`, `generate_ai_draft`, `send_ai_message`
  - scopes: `generation:invoke`; inputs: WorkspaceInput, InlineInput
- **ai.read** — 读取 AI 会话与消息
  - tools: `get_ai_session`
  - scopes: `requirements:read`; inputs: —
- **ai.object_draft.confirm** — 确认 AI 对象草稿
  - tools: `confirm_ai_object_draft`
  - scopes: `requirements:write`; inputs: WorkspaceInput
- **ai.object_draft.discard** — 删除 AI 对象草稿
  - tools: `discard_ai_object_draft`
  - scopes: `requirements:write`; inputs: WorkspaceInput

## auth_account

- **identity.read** — 读取当前登录用户
  - tools: `get_connection_context`
  - scopes: —; inputs: —
- **auth.session** — 注册、登录、退出浏览器会话
  - tools: —
  - scopes: —; inputs: InlineInput
- **account.preferences** — 更新账号界面语言偏好
  - tools: `update_account_preferences`
  - scopes: —; inputs: InlineInput
- **account.llm_config** — 账号级模型凭据配置（禁止外部委托读取秘密）
  - tools: —
  - scopes: —; inputs: InlineInput

## collaboration

- **collaboration.task.read** — 读取项目协作任务与详情
  - tools: `get_task`, `list_tasks`
  - scopes: `collaboration:read`; inputs: —
- **collaboration.task.write** — 创建确认任务、取消或提交决定
  - tools: `cancel_task`, `create_confirmation_task`, `create_confirmation_tasks_batch`, `decide_task`
  - scopes: `collaboration:write`; inputs: WorkspaceInput
- **collaboration.me.tasks** — 跨项目读取我的任务
  - tools: `list_my_tasks`
  - scopes: `collaboration:read`; inputs: —
- **collaboration.notifications.read** — 读取我的通知
  - tools: `list_notifications`
  - scopes: `collaboration:read`; inputs: —
- **collaboration.notifications.write** — 标记通知已读
  - tools: `mark_notifications_read`
  - scopes: `collaboration:write`; inputs: WorkspaceInput

## decision_workflow

- **candidate.generate** — 生成候选组或候选重生成
  - tools: `create_candidate_group`, `generate_candidate_group`, `regenerate_candidate_choice`, `regenerate_candidate_group`
  - scopes: `generation:invoke`; inputs: WorkspaceInput
- **candidate.read** — 读取候选组与候选预览
  - tools: `get_candidate_group`, `list_candidates`, `preview_candidate`
  - scopes: `requirements:read`; inputs: WorkspaceInput
- **candidate.decide** — 采纳/拒绝候选或提交候选操作集
  - tools: `accept_candidate`, `discard_candidate_group`, `reject_candidate`, `submit_candidate_operations`
  - scopes: `requirements:write`; inputs: WorkspaceInput

## diagnosis_quality

- **perception.draft.generate** — 生成感知槽位草稿
  - tools: `generate_perception_draft`
  - scopes: `generation:invoke`; inputs: WorkspaceInput
- **perception.draft.confirm** — 确认感知草稿
  - tools: `confirm_perception_draft`
  - scopes: `requirements:write`; inputs: WorkspaceInput
- **perception.draft.discard** — 删除感知草稿
  - tools: `discard_perception_draft`
  - scopes: `requirements:write`; inputs: WorkspaceInput
- **diagnostics.finding.read** — 读取质量发现与指标
  - tools: `get_quality_metrics`, `list_findings`
  - scopes: `diagnostics:read`; inputs: —
- **diagnostics.finding.write** — 更新质量发现状态
  - tools: `update_finding_status`
  - scopes: `diagnostics:write`; inputs: WorkspaceInput
- **diagnostics.issue.write** — 提交修复或确认/丢弃修复草稿
  - tools: `confirm_issue_repair_draft`, `discard_issue_repair_draft`, `resolve_issue`
  - scopes: `diagnostics:write`; inputs: WorkspaceInput
- **diagnostics.issue.generate** — 重生成修复草稿
  - tools: `regenerate_issue_repair_draft`
  - scopes: `generation:invoke`; inputs: WorkspaceInput
- **diagnostics.next_suggestion.read** — 读取下一步建议与重诊断状态
  - tools: `get_next_suggestion`
  - scopes: `diagnostics:read`; inputs: —
- **diagnostics.next_suggestion.generate** — 触发重诊断
  - tools: `rediagnose_next_suggestion`
  - scopes: `generation:invoke`; inputs: WorkspaceInput

## main

- **account.llm_diagnostic** — 模型连通诊断（管理员）
  - tools: —
  - scopes: —; inputs: —
- **health.read** — 服务健康检查
  - tools: —
  - scopes: —; inputs: —

## preview_convergence

- **prototype.generate** — 生成原型预览
  - tools: `generate_prototype_preview`
  - scopes: `generation:invoke`; inputs: WorkspaceInput
- **prototype.read** — 读取最新原型预览
  - tools: `get_prototype_preview`
  - scopes: `requirements:read`; inputs: —
- **shadow.read** — 读取 Shadow 草稿
  - tools: `get_shadow_draft`
  - scopes: `requirements:read`; inputs: —
- **shadow.generate** — 创建/重生成 Shadow 草稿
  - tools: `generate_shadow_draft`, `regenerate_shadow_draft`
  - scopes: `generation:invoke`; inputs: WorkspaceInput
- **shadow.write** — 提交或删除 Shadow 草稿
  - tools: `commit_shadow_draft`, `discard_shadow_draft`
  - scopes: `requirements:write`; inputs: WorkspaceInput

## project_configuration

- **project.configuration.read** — 读取项目配置与生成策略
  - tools: `get_project_configuration`
  - scopes: `projects:read`; inputs: —
- **project.configuration.manage** — 更新项目配置、策略与知识开关
  - tools: `delete_generation_strategies`, `update_generation_strategies`, `update_project_configuration`, `update_project_knowledge_config`
  - scopes: `projects:manage`; inputs: WorkspaceInput

## project_knowledge

- **knowledge.account.read** — 读取知识总开关与账号知识工作区文档
  - tools: `get_knowledge_config`, `list_account_knowledge_documents`
  - scopes: `knowledge:read`; inputs: —
- **knowledge.account.write** — 创建账号知识工作区并上传/删除/重试工作区文档
  - tools: `create_knowledge_workspace`, `delete_knowledge_document`, `retry_knowledge_document`, `upload_knowledge_document`
  - scopes: `knowledge:write`; inputs: InlineInput
- **knowledge.project.read** — 读取项目知识文档
  - tools: `list_project_knowledge_documents`
  - scopes: `knowledge:read`; inputs: —
- **knowledge.project.write** — 上传/更新/删除/重试项目知识文档
  - tools: `delete_project_knowledge_document`, `retry_project_knowledge_document`, `set_project_knowledge_ai_enabled`, `upload_project_knowledge_document`
  - scopes: `knowledge:write`; inputs: WorkspaceInput, InlineInput

## project_lifecycle

- **project.create** — 原子零模型建项
  - tools: `create_project`
  - scopes: `project.create`; inputs: InlineInput
- **project.creation_draft.generate** — 生成创建前草稿/候选（不建项目）
  - tools: `generate_project_creation_draft`
  - scopes: `generation:invoke`, `project.create`; inputs: InlineInput
- **project.creation_draft.confirm** — 确认创建草稿并建项
  - tools: `confirm_project_creation_draft`
  - scopes: `project.create`; inputs: InlineInput
- **project.creation_draft.discard** — 丢弃创建草稿
  - tools: `discard_project_creation_draft`
  - scopes: `project.create`; inputs: InlineInput
- **project.creation_choice.generate** — 生成建项候选组
  - tools: `generate_project_creation_choice`
  - scopes: `generation:invoke`, `project.create`; inputs: InlineInput
- **project.creation_choice.read** — 读取建项候选组
  - tools: `list_project_creation_choices`
  - scopes: `project.create`; inputs: —
- **project.creation_choice.decide** — 采纳/暂缓/丢弃建项候选
  - tools: `accept_project_creation_choice`, `defer_project_creation_choice`, `discard_project_creation_choice`
  - scopes: `project.create`; inputs: InlineInput
- **project.interview** — 建项访谈对话与完成
  - tools: `complete_project_interview`, `interview_project_chat`
  - scopes: `generation:invoke`, `project.create`; inputs: InlineInput
- **project.read** — 项目列表
  - tools: `list_projects`
  - scopes: `projects:read`; inputs: —
- **project.detail.read** — 项目详情
  - tools: `get_project`
  - scopes: `projects:read`; inputs: —
- **project.audit.read** — 读取项目审计日志
  - tools: `list_project_audit_logs`
  - scopes: `projects:read`; inputs: —
- **project.manage** — 更新或删除项目
  - tools: `delete_project`, `update_project`
  - scopes: `projects:manage`; inputs: WorkspaceInput
- **project.members.read** — 读取项目成员
  - tools: `list_project_members`
  - scopes: `projects:read`; inputs: —
- **project.members.manage** — 添加/更新/移除项目成员
  - tools: `add_project_member`, `remove_project_member`, `update_project_member`
  - scopes: `projects:manage`; inputs: WorkspaceInput
- **project.llm_config** — 项目模型凭据配置（禁止外部委托读取秘密）
  - tools: —
  - scopes: —; inputs: WorkspaceInput
- **project.requirements_text.write** — 更新项目初始需求文本
  - tools: `update_requirements_text`
  - scopes: `requirements:write`; inputs: WorkspaceInput
- **project.requirements_text.refine** — 模型细化初始需求文本
  - tools: `refine_requirements_text`
  - scopes: `generation:invoke`; inputs: WorkspaceInput
- **project.stage.read** — 读取阶段进度
  - tools: `get_project_stage`
  - scopes: `projects:read`; inputs: —
- **project.stage.transition** — 显式推进阶段
  - tools: `transition_project_stage`
  - scopes: `projects:manage`; inputs: WorkspaceInput
- **project.perception_slot.delete** — 删除感知槽位
  - tools: `delete_perception_slot`
  - scopes: `requirements:write`; inputs: WorkspaceInput
- **project.model.read** — 读取工作区水合、投影、活动、任务状态与确认依据
  - tools: `get_activity`, `get_confirmation_basis`, `get_confirmation_summary`, `get_job`, `get_object_context`, `get_projection`, `get_view_link`, `get_workspace_context`, `list_jobs`, `query_objects`
  - scopes: `requirements:read`; inputs: WorkspaceInput, CommitInput
- **export.read** — 按工作区或 commit 导出 JSON/Markdown/SPL 语法
  - tools: `export_project`
  - scopes: `exports:read`; inputs: WorkspaceInput, CommitInput
- **export.spl_semantic** — 模型/技能辅助的 SPL 语义导出
  - tools: `export_spl_semantic`
  - scopes: `exports:read`, `generation:invoke`; inputs: WorkspaceInput, CommitInput
- **export.inline** — 直接导出调用方提供的结构化数据
  - tools: `inline_export_json`
  - scopes: `exports:read`; inputs: InlineInput

## requirements_core

- **requirement.actor.read** — 读取参与者
  - tools: `list_actors`
  - scopes: `requirements:read`; inputs: —
- **requirement.actor.write** — 创建/更新/删除参与者
  - tools: `apply_changes`, `write_actor`
  - scopes: `requirements:write`; inputs: WorkspaceInput
- **requirement.feature.read** — 读取功能
  - tools: `list_features`
  - scopes: `requirements:read`; inputs: —
- **requirement.feature.write** — 创建/更新/删除/设置功能范围
  - tools: `apply_changes`, `update_feature_scope`, `write_feature`
  - scopes: `requirements:write`; inputs: WorkspaceInput
- **requirement.scenario.write** — 创建/更新/删除场景与验收标准
  - tools: `apply_changes`, `write_acceptance_criterion`, `write_scenario`
  - scopes: `requirements:write`; inputs: WorkspaceInput
- **requirement.business_object.write** — 创建/更新/删除业务对象与属性
  - tools: `apply_changes`, `manage_business_object_attributes`, `write_business_object`
  - scopes: `requirements:write`; inputs: WorkspaceInput
- **requirement.flow.read** — 读取流程路径、对象使用与迁移
  - tools: `get_flow`
  - scopes: `requirements:read`; inputs: —
- **requirement.flow.write** — 创建/更新/删除流程、步骤与迁移
  - tools: `apply_changes`, `manage_flow_steps`, `manage_flow_transitions`, `write_flow`
  - scopes: `requirements:write`; inputs: WorkspaceInput
- **requirement.flow.refine** — 模型细化流程
  - tools: `refine_flow`
  - scopes: `generation:invoke`; inputs: WorkspaceInput
- **requirement.rule.read** — 读取规则与规则链接
  - tools: `list_rules`
  - scopes: `requirements:read`; inputs: —
- **requirement.rule.write** — 创建/更新/删除规则、链接与关联
  - tools: `apply_changes`, `manage_rule_links`, `write_domain_rule`
  - scopes: `requirements:write`; inputs: WorkspaceInput
- **requirement.scope.kano** — 重置或跳过 Scope Kano 评估
  - tools: `set_scope_kano`
  - scopes: `requirements:write`; inputs: WorkspaceInput
- **requirement.node_status.write** — 直接确认/更新节点状态
  - tools: `batch_update_node_status`, `update_node_status`
  - scopes: `requirements:write`; inputs: WorkspaceInput
- **generation.draft.generate** — 生成或重生成 What/How/Scope 草稿
  - tools: `generate_requirement_draft`
  - scopes: `generation:invoke`; inputs: InlineInput, WorkspaceInput
- **generation.draft.confirm** — 确认生成草稿写入需求事实
  - tools: `confirm_generation_draft`
  - scopes: `requirements:write`; inputs: WorkspaceInput
- **generation.draft.discard** — 删除生成草稿
  - tools: `discard_generation_draft`
  - scopes: `requirements:write`; inputs: WorkspaceInput
- **generation.acceptance_criteria.inline** — 结构化场景直接生成验收建议
  - tools: `generate_acceptance_criteria_inline`
  - scopes: `generation:invoke`; inputs: InlineInput

## version_control

- **version.branch.read** — 读取分支、活动分支与偏好
  - tools: `get_active_branch`, `get_branch`, `list_branches`
  - scopes: `versions:read`; inputs: —
- **version.branch.write** — 创建/改名/删除/转交分支与活动分支偏好
  - tools: `create_branch`, `delete_branch`, `rename_branch`, `set_active_branch`, `transfer_branch_responsibility`
  - scopes: `versions:write`; inputs: WorkspaceInput, InlineInput, CommitInput
- **version.commit.read** — 读取提交、差异与影响预览
  - tools: `get_changes`, `get_diff`, `get_entity_diff`, `list_history`, `preview_scope_impact`
  - scopes: `versions:read`; inputs: WorkspaceInput, CommitInput
- **version.commit.write** — 提交、应用候选操作集并恢复历史
  - tools: `apply_and_commit`, `create_commit`, `revert_commit`
  - scopes: `versions:write`; inputs: WorkspaceInput, InlineInput, CommitInput
- **version.mr.read** — 读取合并请求与合并预览
  - tools: `get_merge_request`, `list_merge_requests`, `preview_merge_request`
  - scopes: `versions:read`; inputs: WorkspaceInput, CommitInput
- **version.mr.write** — 创建/关闭/评论/审核/合入合并请求
  - tools: `add_merge_request_comment`, `close_merge_request`, `create_merge_request`, `merge_merge_request`, `reopen_merge_request_comment`, `resolve_merge_request_comment`, `review_merge_request`
  - scopes: `versions:write`; inputs: WorkspaceInput
- **version.policy.read** — 读取合入策略与策略版本
  - tools: `get_merge_policy`
  - scopes: `versions:read`; inputs: —
- **version.policy.write** — 配置合入策略
  - tools: `update_merge_policy`
  - scopes: `versions:write`; inputs: WorkspaceInput
- **compare.inline** — 直接比较两份规范化需求状态
  - tools: `inline_semantic_compare`
  - scopes: `capabilities:invoke`; inputs: InlineInput
