# Codex：插件（Skill）与 MCP 连接分离

这组示例用于 Codex Desktop 26.1215.5372.0 / 内置 CLI 0.179.0-alpha.5.1。
插件继续提供 `requirement-space:requirement-space` Skill，但停用插件自带的
`requirement-space` MCP 注册，改由宿主原生 `mcp_servers.requirement-space` 连接同一个
Requirement Space 服务。

## 使用方式

先安装插件（只需安装一次）：

```powershell
$market = (Resolve-Path .\plugin\dist\marketplace).Path
codex plugin marketplace add "$market"
codex plugin add requirement-space@requirement-space-local --json
```

再把对应环境的一份示例 TOML 表合并到 Codex 的实际配置中；不要直接覆盖整个
`config.toml`。合并前退出 Codex 并备份配置，已有同名表时按字段合并，不要重复写
同一个 TOML 表。保留其他插件、项目信任和用户限制。

只选择下列一份环境示例：

- [local.toml](local.toml)：仅本机回环开发，`http://127.0.0.1:8000/mcp/`。
- [intranet.toml](intranet.toml)：内网部署示例，HTTPS 地址由环境替换。
- [production.toml](production.toml)：正式服务器部署示例，HTTPS 地址由环境替换。

启动或重启 Codex 后，新开会话完成 `requirement-space` 的 OAuth 登录。`codex mcp list`
应只有一个 `requirement-space`；插件仍应提供 Skill。原生 MCP 地址来自这份宿主配置，
Skill 不包含部署地址，因此同一插件包可以用于本地、内网和正式服务器。

`/mcp/` 尾斜杠属于连接路径；OAuth resource 仍使用服务端配置的资源标识（本机为
`http://127.0.0.1:8000/mcp`，不是带尾斜杠的 transport 路径）。非回环环境使用 HTTPS。

## 已知限制与保留方式

不合并这两处分离配置时，旧的“插件内置 MCP”安装方式仍保留为可选方式；它已在
Codex CLI 0.149.1 上验证。但在 Codex Desktop 26.1215.5372.0 / CLI 0.179.0-alpha.5.1 上，
内置 MCP 虽在 MCP 服务发现/app-server 状态中报告 156 个工具，当前聊天会话只暴露
其中 91 个，可能缺少 `list_projects`、`write_actor`、`write_feature` 等 65 个工具。
核对工具时必须看当前会话实际暴露的集合，不能只看数量或 app-server 状态。

恢复旧方式时，删除这两张表或按字段恢复备份即可；不要同时保留启用状态的插件 MCP
和同名原生 MCP，否则会出现重复服务。
