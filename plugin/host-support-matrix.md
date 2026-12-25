# 宿主与运行边界

[接入与安装](README.md) · [Codex 分离配置示例](config-examples/codex-split/README.md) · [工具完整性验收记录](verification/tool_completeness/REPORT.md) · [部署配置](../docs/implementation_plan/workbench_agent_integration/operations.md)

| 使用方式 | 已有依据 | 仍需在目标环境验证 |
| --- | --- | --- |
| Web 独立工作台 | 本机 Chromium 自动化测试覆盖建模、实时刷新、冲突保护、分支和历史 | 用户实际操作体验、移动端、多浏览器兼容性 |
| **Codex Desktop 26.1215.5372.0 / 内置 CLI 0.179.0-alpha.5.1：插件（Skill）+ 原生 `mcp_servers.requirement-space` 分离** | 隔离配置下保留插件/Skill、禁用插件自带 MCP、原生注册同一服务；真实客户端会话级工具集合与 OAuth/业务调用见 [工具完整性验收记录](verification/tool_completeness/REPORT.md) | 正式用户配置/正式账号对话、其他版本与其他部署拓扑 |
| Codex Desktop 26.1215.5372.0 / 内置 CLI 0.179.0-alpha.5.1：传统插件内置 MCP | **已知限制**：MCP 服务发现/app-server 可见 156 个工具，实际聊天会话仅暴露 91 个，缺少 65 个（含 `list_projects`、`write_actor`、`write_feature`）。保留为可选旧方式，当前桌面完整能力请用上一行分离方式 | 宿主修复后重新做当前会话可调用集合复验；未复验前不能宣称完整 |
| Codex CLI 0.149.1 本地插件 | 隔离配置下的本地 marketplace 安装、Skill 发现、OAuth、工具发现、调用、重连及卸载；传统插件内置 MCP 路径在该宿主已验证 | 同一安装态会话中由真实模型完成从建项到合入的完整流程 |
| Codex CLI 独立 Skill 与 MCP | 真实模型使用合成需求，完成澄清、写入和按授权执行确认、提交及合入 | 跨主机、长时间令牌轮换、两个并行真实聊天的分支隔离 |
| 直接使用 MCP SDK | 真实 Streamable HTTP、授权码和 PKCE、读写、冲突、撤销、断线恢复 | 其他客户端各自的 OAuth、工具 Schema 和错误展示行为 |
| 独立部署 | 本机 HTTP、回环 TLS 代理和配置检查 | 实际公网证书、反向代理、目标数据库并发和多进程部署 |
| IDE、移动端与公共目录 | 未在这些宿主完成独立安装验收 | 按目标宿主单独验证，不能由桌面/CLI 结果推断 |

## 如何理解这些结果

实测的本机组合包括 Windows、单进程 Uvicorn、SQLite 文件库、Codex CLI 0.149.1 与 Codex Desktop 26.1215.5372.0（内置 CLI 0.179.0-alpha.5.1）。插件安装、分离原生 MCP、Skill、OAuth、当前会话工具集合、业务调用和 Web 自动化分别留证。

**工具完整性以当前聊天会话实际可调用名称为准。** MCP 服务发现集合、`mcpServerStatus/list`、工具总数都不是充分证据。插件内置 MCP 在当前桌面版本会把 156 个发现工具裁剪为当前会话的 91 个；保留插件和 Skill、改由宿主原生 `mcp_servers.requirement-space` 注册同一服务后可恢复完整集合。详细差集、OAuth 和隔离库调用证据见 [工具完整性验收记录](verification/tool_completeness/REPORT.md)。

连接异常时先检查服务可达性、连接 URL 是否使用 `/mcp/`、资源元数据与授权服务器是否一致，以及当前会话是否真的暴露所需工具。遇到 401 重新核对登录和委托，遇到 403 检查最小 scope、项目范围和实际角色；工具缺失时按 [接入说明](README.md#工具缺失时的规则) 处理，不转向本地数据库、凭据、Cookie、日志或绕过授权的入口。

## 分发检查

1. 比较构建目录、ZIP 与 marketplace 中的插件内容，记录清单和校验值；保留旧版本包。
2. 在全新客户端配置下安装，确认插件/Skill 可见；分离模式确认只有一个同名 MCP 且插件内 MCP 注册已禁用。
3. 同时在 MCP 服务发现与当前客户端会话中逐项核对 156 个工具名称，不仅比较数量或 app-server 状态。
4. 使用合成账号和隔离库验证账号/项目/分页、项目范围、撤权、读取及写入、确认、提交、合入；确认拒绝路径没有额外业务写入。
5. 故意隐藏 `list_projects`，确认当前会话明确报告该工具缺失且未访问本地数据库/凭据/未授权接口。
6. 重启客户端并重新连接，确认工具集合仍完整且没有重复同名服务。
7. 真实目标环境检查代理长连接、资源地址、取消任务后的连接回收与数据恢复。只声明实测通过的组合。
