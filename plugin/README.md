# Requirement Space · Agent 接入

[项目首页](../README.md) · [宿主支持范围](host-support-matrix.md) · [Codex 分离配置示例](config-examples/codex-split/README.md) · [能力契约](../docs/implementation_plan/workbench_agent_integration/capability_suite_contract.md)

插件提供需求工作方法和工具参考（Skill），MCP 连接提供实时工具。Web 与 Agent 都连接同一个 `backend.main:app`；插件没有独立数据库、账号体系或模型密钥。先按项目首页启动后台和网页，再选择接入方式。

## 当前 Codex Desktop 的推荐方式 · 插件（Skill）与原生 MCP 分离

适用于 **Codex Desktop 26.1215.5372.0 / 内置 CLI 0.179.0-alpha.5.1**，以及需要避免插件内置 MCP 装配筛选的桌面配置。

插件仍然提供 `requirement-space:requirement-space` Skill，但它的 MCP 注册被禁用；由 Codex 原生 `mcp_servers.requirement-space` 直接连接同一个 Requirement Space 服务。实测在该桌面版本上，原生连接能让当前聊天会话暴露完整 **156** 个工具；插件内置 MCP 的已知限制见下文。

### 1. 安装插件（保留 Skill）

```powershell
$market = (Resolve-Path .\plugin\dist\marketplace).Path
codex plugin marketplace add "$market"
codex plugin add requirement-space@requirement-space-local --json
codex plugin list
```

不要卸载插件或删除 Skill 来切换连接方式。插件版本、Skill 与编译时注入的 URL 不决定原生 MCP 的部署地址。

当前交付包为 **0.1.5**；旧 0.1.4/0.1.3/0.1.2 目录与 ZIP 保留在 `plugin/dist/` 供历史对照。0.1.5 的 Skill 主文件只保留核心规则与参考资料导航，详细操作/示例/参数说明按任务读取 `references/task-playbooks.md`，并要求先读工具可用性与禁止本地兜底规则；当 `list_projects` 缺失而用户只要求查看账号与项目时，只返回成功查询的账号/连接信息，不调用任务、通知、建项候选等无关工具推断项目列表。

### 2. 合并分离配置

先退出 Codex、备份实际 `config.toml`。把 [本地示例](config-examples/codex-split/local.toml)、[内网示例](config-examples/codex-split/intranet.toml) 或 [正式服务器示例](config-examples/codex-split/production.toml) 中的两张表合并到现有配置；**不要覆盖整个文件，已有同名表时按字段合并，不要写重复 TOML 表**。保留其他插件、项目信任和用户限制。

本机示例：

```toml
[plugins."requirement-space@requirement-space-local".mcp_servers.requirement-space]
enabled = false

[mcp_servers.requirement-space]
url = "http://127.0.0.1:8000/mcp/"
```

内网和正式服务器把 `[mcp_servers.requirement-space]` 的 `url` 改为部署环境提供、客户端可达的 HTTPS 地址，例如：

```toml
[mcp_servers.requirement-space]
url = "https://requirements.example.com/mcp/"
```

地址规则：

- 本机回环可用 `http://127.0.0.1:8000/mcp/`；跨机、内网和正式服务器使用实际可达的 HTTPS 地址。
- 传输路径保留尾部 `/mcp/`；OAuth resource 仍使用服务端配置的资源标识（本机为 `http://127.0.0.1:8000/mcp`，不带传输尾斜杠）。路径或资源地址错误会表现为 OAuth/目标资源校验失败，不能通过放宽 audience 或改用普通 API 处理。
- 实际部署地址只放在宿主配置（或传统方式的可选构建参数）中；**Skill 不硬编码部署地址**。同一插件包可配合本地、内网、正式服务器配置使用。

### 3. 重启、登录与验证

启动或重启 Codex，新开会话完成 `requirement-space` 的 OAuth 登录：

```powershell
codex mcp login requirement-space
```

1. 浏览器使用工作台账号登录，确认应用、权限和项目范围；按需缩小授权。
2. 回到客户端。客户端负责 OAuth 回调和令牌管理，无需把令牌、Cookie、登录信息或模型密钥粘贴到对话或插件文件。
3. `codex mcp list` 应只有一个 `requirement-space`；插件仍提供 Skill。出现重复同名服务时先停用插件内的 `requirement-space` MCP 注册，不要同时启用两条同名连接。
4. 新会话先做只读验证：“请核对我的工作台连接，列出可访问的项目，不做任何修改。”确认当前会话工具中存在 `get_connection_context`、`list_projects`、`write_actor`、`write_feature` 等工具后再继续；不要只凭 app-server 状态或工具总数判断。

### 写入审批：桌面交互与 CLI 非交互的差异

桌面交互会话中，需要审批的写入可以由用户在客户端逐项确认；不要为了“方便”在日常配置中设置 `approvalPolicy = "never"`、自动批准所有工具或放宽用户原有的审批/沙箱限制。Skill 的“仅显式授权才写入”仍然有效：用户说“只查看/分析”时必须停在只读。

非交互 CLI（例如 `codex exec`）无法弹出或响应交互审批；默认情况下需要审批的写入会被拒绝，不会执行。只有在隔离测试库、隔离测试用户、测试进程级临时配置并且已明确授权的验证中，才可以为该测试进程显式设置逐工具临时审批覆盖；不得把该测试配置写入日常用户配置，也不得以“验证”为由放开普通用户的写入权限。故障/截断/参数不可见这类验证仍应按只读测试设计。

## 方式二 · 传统插件安装（保留可选；当前桌面有已知限制）

适合已验证的旧宿主 **Codex CLI 0.149.1**，或未来桌面版本修复内置 MCP 会话装配后重新验证。它安装插件和 Skill，同时使用插件附带的 `mcp_servers` 注册。

```powershell
$market = (Resolve-Path .\plugin\dist\marketplace).Path
codex plugin marketplace add "$market"
codex plugin add requirement-space@requirement-space-local --json
codex plugin list
codex mcp list
```

**当前 Codex Desktop 26.1215.5372.0 / 内置 CLI 0.179.0-alpha.5.1 的已知限制：** 通过插件内置 MCP 注册时，后台发现与 app-server 状态可以报告 **156** 个工具，但实际聊天会话只暴露 **91** 个；缺少 65 个业务工具，其中包含 `list_projects`、`write_actor`、`write_feature`，也包括任务、合入、规则、流程、知识库等读写工具。完整名称差集与复验证据见 [工具完整性验收记录](verification/tool_completeness/REPORT.md)。该限制不能通过删除工具字段、改工具名/顺序、放宽授权或修改业务数据解决；需要完整业务能力时使用上述分离方式。不要在未验证的桌面版本上把“服务发现 156”当作“聊天可调用 156”。

## 方式三 · 只连接 MCP（不需要 Skill）

适合已有工具调用流程或仅需要 MCP 的宿主。使用原生注册，无需安装插件；若已安装插件，跳过本节并确认没有同时启用插件内置的同名服务。

```powershell
codex mcp add requirement-space --url http://127.0.0.1:8000/mcp/
codex mcp list
```

其他支持 OAuth 和 Streamable HTTP 的宿主使用同一规则：连接路径为 `/mcp/`，部署地址由宿主配置提供。`backend.main:app`、工具目录、OAuth、Principal、数据库和业务规则不变。

## 工具缺失时的规则

工具目录、MCP 服务发现和当前聊天会话可调用集合是三个不同层次。若当前会话缺少某个工具（例如 `list_projects`、`write_actor` 或 `write_feature`）：

- 明确指出缺失的工具名和实际验证范围，只报告成功调用返回的部分，不声称已列出全部项目或已完成写入。
- 不因接口缺失而直接查询本地 SQLite/其他数据库、文件、缓存，也不读取或索取凭据、Cookie、日志、环境变量，或不经由正常授权入口调用后台 HTTP。缺失工具是客户端暴露问题，不是绕过授权的理由。
- 区分工具缺失与 `401`/`403`/`409`；按真实错误处理授权、权限或冲突，不切换未授权通道。
- 按宿主支持矩阵和上面的分离安装步骤核对配置、重启客户端/重新连接后再试；保留被拒绝操作的真实错误。

Skill 中的规则见 [SKILL.md](requirement-space/skills/requirement-space/SKILL.md) 与 [状态与安全约定](requirement-space/skills/requirement-space/references/state-and-safety.md)。Skill 是工作方法，不构成访问控制；权限由后台 Principal/项目角色/OAuth scope 执行。

## 登录和验证

```powershell
codex mcp login requirement-space
```

1. 在浏览器使用工作台账号登录。确认请求授权的应用、权限及项目范围，按需缩小授权。
2. 同意后回到客户端。客户端负责 OAuth 回调及令牌管理。无需将令牌、登录 Cookie 或模型密钥粘贴到对话或插件文件。
3. 新开会话，先做只读验证。可发送“请核对我的工作台连接，列出可访问的项目，不做任何修改”。
4. 如果选择了特定项目，按该项目读取。账号聚合能力可能要求覆盖全部项目的委托，单项目操作仍按所选资源校验。

### 三个可直接尝试的请求

| 目标 | 示例 |
| --- | --- |
| 不建项目 | “根据这个场景给出验收建议，暂不保存。读者预约成功后 24 小时仍未取书，释放馆藏。” |
| 先读再写 | “打开图书预约项目中我负责的分支，给我看超时释放规则和相关场景。先列出冲突，不要修改。” |
| 从网页继续 | “重读网页刚保存的验收标准。仅确认我明确选中的那一条，不提交，不合入。” |

工作台生成工具需要相应的模型配置。账号、项目、分支或确认内容不明确时先澄清。工具与输入以当前会话实时发现结果为准，常用路径见[工具索引](requirement-space/skills/requirement-space/references/tool-index.md)、[状态与安全约定](requirement-space/skills/requirement-space/references/state-and-safety.md)及[示例目录](requirement-space/skills/requirement-space/examples/)。

<a id="打包"></a>
## 从源码构建与检查

[插件源码](requirement-space/)包含清单、地址模板、Skill、工具参考、示例和图标。生成的 ZIP、解包目录、本地 marketplace、构建信息及哈希文件位于 `dist/`。打包脚本会重建目标包和 marketplace，已有分发目录需要保留时指定新的输出位置。

```powershell
$python = ".\.venv\Scripts\python.exe"
& $python -X utf8 plugin/scripts/build_requirement_space_plugin.py --mcp-url http://127.0.0.1:8000/mcp/ --output-dir plugin/dist
$manifest = Get-Content -LiteralPath plugin/requirement-space/plugin.json -Raw -Encoding UTF8 | ConvertFrom-Json
$built = Join-Path "plugin/dist" ("requirement-space-" + $manifest.version)
& $python -X utf8 plugin/scripts/validate_requirement_space_plugin.py --built $built
```

`--mcp-url` 只用于插件附带的传统 MCP 注册（未启用分离配置时的可选方式）。使用推荐的原生 `mcp_servers.requirement-space` 分离方式时，部署地址在宿主配置中设置，Skill 与插件源码不包含部署地址，也不因本地/内网/正式地址而修改 Skill。改变部署环境时，同步检查后台 issuer、网页地址、资源标识和允许来源；插件包本身与 Skill 不需要硬编码服务器地址。

### 工具或输入发生变化时

- 从隔离服务实际执行 `tools/list`。仓库的 `plugin/scripts/b03_r1_tool_schema_probe.py` 可以启动独立服务获取清单，运行前查看其输出目录，避免覆盖还要保留的本地证据。
- 核对[能力映射](../docs/implementation_plan/workbench_agent_integration/part_b_agent/b01_capability_coverage.json)及[后台声明](../backend/mcp/manifest.py)。用 `refresh_plugin_references.py --tools-list <实际发现的 JSON 文件>` 刷新源码参考，检查变更并重新打包。
- 用验证脚本的 `--tools-list` 参数复核发现的名称。接口字段与实际副作用还需要通过真实调用验证，尤其是写入、权限拒绝与冲突恢复。
- 工具完整性需要在真实客户端会话中核对当前会话可调用名称，不能只看服务发现数量或 app-server 状态；见 [工具完整性验收记录](verification/tool_completeness/REPORT.md)。

## 更新、卸载和撤销

更换本地包前先保存工作并退出使用该插件的会话。更新时卸载旧插件，移除旧的本地 marketplace，再从目标构建目录重新注册和安装。

```powershell
codex plugin remove requirement-space@requirement-space-local
codex plugin marketplace remove requirement-space-local
```

若采用直接 MCP 注册，可用 `codex mcp remove requirement-space` 移除本地服务。恢复传统插件内置 MCP 之前必须先完成宿主的会话级复验，并移除/停用原生同名表，避免重复注册；不要只根据 app-server 报告的工具数切换。停止委托时请在[工作台连接管理](http://localhost:3000/connections)撤销对应连接，并在移除本地服务前按需执行 `codex mcp logout requirement-space`。卸载插件不会删除项目、需求历史或服务端账号。
