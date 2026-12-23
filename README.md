# RequirementSpace Workbench · 需求空间工作台

把一句模糊的产品意图变成团队可以讨论、验证和修改的需求模型。你可以在浏览器里编辑，也可以授权 Codex 等 Agent 通过 MCP 使用同一份数据。**Web 可以独立工作，Agent 可以只调用一个能力。**

[设计理念](#理念) · [建模示例](#示例) · [系统架构](#架构) · [本地运行](#运行) · [连接 Agent](#连接) · [调用 API](#接口) · [开发与维护](#维护)

<a id="理念"></a>
## 为什么要建模需求空间

“预约成功后，给读者留书一天。”这句话可以生成一条需求，却还不能直接验收。一天从预约成功开始，还是从次日零点开始？图书馆闭馆期间是否计时？其他读者何时能再预约？

工作台把这些问题放回参与者、功能、场景、规则和对象之间的关系中。你可以同时保留多个解释，比较它们对流程和验收的影响，再由有权限的人作出决定。导出的文档只是某个时点的结果，团队可以回到产生它的分支或提交继续追溯。

- **逐步提高精度。** 先记录确定的事实，把推断留作假设。等业务方给出答案，再写成可以验证的条件。
- **将建议、写入和承诺分开。** AI 可以提出候选。采纳会改变工作区，确认绑定具体内容，提交保存快照，合入才改变目标分支。每个动作都有独立的授权和结果。
- **按任务选能力。** 可以直接建流程、比较两份已有数据，或者只确认一条标准。What、How、Scope 提供不同视角。具体动作取决于真实输入、引用和权限，页面顺序不构成统一准入条件。

<a id="示例"></a>
## 用一个例子认识工作台

假设图书馆希望“读者可以预约到馆自提，逾期自动释放”。先追问一个会改变实现的问题。

> **分析者**　周一 15:00 预约成功，周二几点释放？
>
> **业务方**　从预约成功起计满 24 小时，闭馆也计时。取书成功后不能再释放。

这段答复可以落到同一份需求模型中。

| 视角 | 在工作台中表达 | 示例 |
| --- | --- | --- |
| What | 参与者、功能、场景、验收标准 | 读者 → 预约自提 → 到期未取书 |
| How | 业务对象、规则、流程步骤和转移 | 预约单记录成功时间、到期时间及状态。到期时检查是否仍为待取书 |
| Scope | 范围决定及取舍依据 | 本期支持自动释放。短信提醒尚未确认，单独讨论 |
| 预览与诊断 | 检查缺口、比较候选、验证界面 | 取书和超时同时发生时，哪一个状态变更可以生效？ |
| 仓库与协作 | 工作分支、任务、提交、审核和合入 | 先提交已确认的逾期规则，提醒方案留在候选中 |

```mermaid
flowchart LR
    A["预约成功"] --> B["预约单 · 待取书"]
    B --> C{"状态变化"}
    C -->|"到期前取书成功"| D["已取书"]
    C -->|"计满 24 小时"| E{"仍为待取书？"}
    E -->|"是"| F["标记逾期，释放馆藏"]
    E -->|"否"| G["保留当前状态"]
```

一条可以直接放进场景的验收标准如下。

```gherkin
Given 读者在周一 15:00 预约成功，预约单处于待取书状态
When 到达周二 15:00，读者仍未取书
Then 预约单变为已逾期，该馆藏恢复可预约
```

再补一个反例。周二 14:59 已取书的预约单，在 15:00 执行到期检查时应保持已取书。至于毫秒级并发的裁决规则，业务方还没有回答，应作为待澄清问题保留。

### 选择适合自己的入口

| 你手上有什么 | 可以直接做什么 | 是否需要工作台模型配置 |
| --- | --- | --- |
| 一段场景描述 | 让工作台生成验收建议，仅返回结果 | 需要 |
| 两份结构化需求状态 | 直接做语义比较或对输入导出 JSON | 不需要 |
| 一个空账号 | 创建空白项目，手工添加参与者和功能 | 不需要 |
| 一个项目和可写分支 | 编辑、保存候选、确认、提交或发起合入请求 | 手工操作不需要 |
| 一份可读的历史提交 | 按固定引用查看、比较或导出 | 不需要 |

<a id="架构"></a>
## 系统如何协作

```mermaid
flowchart TB
    Web["浏览器 · React + Zustand"] -->|"Cookie · HTTP"| API["FastAPI /api"]
    Agent["Codex 等 MCP 客户端"] -->|"OAuth · Streamable HTTP"| MCP["MCP /mcp/"]
    Skill["可选 Skill · 澄清方法和工具说明"] -.-> Agent
    subgraph App["同一个 backend.main:app 进程"]
        API --> Identity["身份与授权 · Principal"]
        MCP --> Identity
        Identity --> Services["共享应用服务 · 领域规则"]
        Services --> Writes["写入协议 · 修订校验、事务与回执"]
        Services --> Reads["查询、比较与导出"]
        Services --> Jobs["生成、诊断与原型任务"]
    end
    Writes --> DB[("共享数据库")]
    Reads --> DB
    Jobs --> DB
    Jobs --> Model["模型服务与项目知识"]
    DB --> Events["活动记录"]
    Events -->|"SSE · 通知后重新读取"| Web
```

**身份和权限。** 浏览器使用登录会话，Agent 使用用户同意的 OAuth 委托。两端都解析到工作台账号。项目角色、资源归属、分支负责人和动作规则共同决定能做什么。委托还受项目范围、scope 和目标资源限制。模型 API Key 只用于调用模型。

**内容和历史。** 空白建项一次创建所有者、受保护的 `main`、初始提交和可编辑任务分支。普通编辑者在自己负责的分支工作。个人管理和独立审核策略共用合入请求，独立审核要求实际审核人不同于作者且权限仍有效。需求提交和 Git 代码提交分别管理。

**双端同步。** 读取时记录项目、分支和 `ReadRef`。工作区修订标识需求内容，分支 HEAD 标识提交位置，活动游标标识事件进度。保存候选可能只推进游标。网页接收活动后刷新已保存数据，未保存输入仍绑定打开时的依据。

```mermaid
sequenceDiagram
    participant W as Web
    participant S as 共享后台
    participant A as Agent
    W->>S: 打开验收标准，读取修订 9
    A->>S: 在同一分支基于 9 写入
    S-->>A: 成功，返回修订 10
    S-->>W: 活动通知，保留网页草稿
    W->>S: 用草稿原修订 9 保存
    S-->>W: 409 冲突，拒绝覆盖
    Note over W,S: 对照新内容后，由用户决定保留哪些修改
```

若网络在写入后中断，支持幂等的操作可用**原键、原目标和原载荷**恢复结果。若服务器明确返回修订冲突，应先重读并检查差异，避免把旧草稿直接套到新修订上。

<a id="运行"></a>
## 在本机运行

以下命令使用 Windows PowerShell，两个终端都从仓库根目录开始。建议使用 Python 3.12、Node.js 22 或 24 和 npm。默认后端监听 `127.0.0.1:8000`，网页使用 `http://localhost:3000`。

### 终端一 · 启动共享后台

首次使用时创建虚拟环境并安装依赖。如果已有项目虚拟环境，可以直接使用其中的 Python。

```powershell
py -3.12 -m venv .venv
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install -r requirements-dev.txt
```

首次配置需要一个用于加密用户模型凭据的密钥。以下命令只在根目录没有 `.env` 时创建文件，并在本地写入随机密钥。不要把密钥发送给 Agent 或放入前端配置。

```powershell
if (-not (Test-Path -LiteralPath .env)) {
    Copy-Item -LiteralPath .env.example -Destination .env
    & $python -c "from cryptography.fernet import Fernet; from dotenv import set_key; set_key('.env', 'LLM_CONFIG_ENCRYPTION_KEY', Fernet.generate_key().decode())"
}
```

已有 `.env` 时请检查 [配置模板](.env.example) 中的必填项。已有数据的环境须保留原加密密钥。默认 SQLite 库为根目录下的 `requirement_space.db`。如果进程环境已经指定 `DATABASE_URL`，启动前先确认它指向预期的开发库。

**已有数据库时先检查结构。** 后台会初始化空库，但不会自动升级非空库。遇到 `SchemaMismatchError` 或 `Database initialization rejected a non-current schema` 时，先停止使用该库的服务并做一致性备份。不要删除数据库、手工补表或直接执行 `stamp head`。

若使用根目录默认 SQLite 库，可在仓库根目录执行以下只读检查。使用自定义库时，先在当前终端显式设置正确的 `DATABASE_URL`，避免 Alembic 使用默认地址。

```powershell
.\.venv\Scripts\python.exe -m alembic current
.\.venv\Scripts\python.exe -m alembic heads
```

如果 `current` 是迁移链中早于 `head` 的节点，先在备份副本上执行 `.\.venv\Scripts\python.exe -m alembic upgrade head` 并核对数据、启动和重启。验证通过后再对原库执行同一迁移命令。若没有迁移标记、节点无法识别，或两者一致却仍报结构错误，请先核对实际库路径及表结构。

完成检查后启动后台。

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

首次启动可初始化空库。访问 [健康检查](http://127.0.0.1:8000/api/health) 应看到 `status` 为 `ok`，在 [OpenAPI](http://127.0.0.1:8000/docs) 查看接口。已有数据库的迁移与备份见下文。

### 终端二 · 启动网页

```powershell
Set-Location frontend
npm ci
npm run dev -- --host localhost
```

打开 [工作台](http://localhost:3000)，注册普通账号。开发时保持 `VITE_API_URL` 为空，Vite 会将 `/api` 代理到本地后台。前端独立部署时再按 [前端配置模板](frontend/.env.example) 设置公开后端地址。

### 第一次使用

1. 在首页新建空白项目“图书预约”，填写初始意图。进入自动创建的任务分支，检查顶部的分支名。
2. 打开 What，添加“读者”和顶层功能“预约自提”。在“场景与验收标准”中录入前面的超时案例。
3. 只确认已核实的标准。去仓库查看变更，创建提交。需要更新主线时再发起合入请求。
4. 如需 AI 建议，普通用户可在[账户设置](http://localhost:3000/settings)配置模型服务地址、密钥和模型名。管理员的服务端模型配置、管理员注册邀请哈希分开设置。项目内容语言优先于用户界面语言，切换语言不会改写历史数据。

<a id="连接"></a>
## 让 Agent 接续网页中的工作

**无需另起一个后台。** 启动上面的服务后，在有本地插件材料的工作区中安装插件（提供 Skill）。当前 Codex Desktop 26.1215.5372.0 / 内置 CLI 0.179.0-alpha.5.1 请使用“插件 + 原生 MCP”分离方式：保留插件与 Skill，停用插件自带的 MCP 注册，再在 Codex 配置中注册原生 `mcp_servers.requirement-space`。这样当前聊天会话可调用完整 156 个工具；传统内置 MCP 方式在该桌面版本只向聊天暴露 91 个（见[工具完整性验收记录](plugin/verification/tool_completeness/REPORT.md)）。

```powershell
$market = (Resolve-Path .\plugin\dist\marketplace).Path
codex plugin marketplace add "$market"
codex plugin add requirement-space@requirement-space-local --json
```

退出 Codex 并备份实际 `config.toml` 后，合并[本地分离配置示例](plugin/config-examples/codex-split/local.toml)（或[内网](plugin/config-examples/codex-split/intranet.toml)、[正式服务器](plugin/config-examples/codex-split/production.toml)示例，替换为目标可达 HTTPS `/mcp/` 地址；Skill 不包含部署地址）。不要覆盖整个配置或写重复同名 TOML 表。

```toml
[plugins."requirement-space@requirement-space-local".mcp_servers.requirement-space]
enabled = false

[mcp_servers.requirement-space]
url = "http://127.0.0.1:8000/mcp/"
```

重启 Codex 或新开会话，`codex mcp list` 应只有一个 `requirement-space`，然后执行 `codex mcp login requirement-space`。按客户端提示打开网页，使用同一工作台账号登录，选择允许访问的项目和权限。安装后如当前会话尚未发现插件或工具，可新开会话再检查；判断是否完整时必须看当前聊天会话的可调用名称，不能只看工具总数或 app-server 状态。可通过[连接管理](http://localhost:3000/connections)撤销委托。旧插件内置 MCP 方式保留为可选，已验证的旧宿主为 Codex CLI 0.149.1；详见[插件手册](plugin/README.md)与[宿主支持矩阵](plugin/host-support-matrix.md)。

若只需要工具，跳过插件安装，直接注册 MCP 服务。其他支持 Streamable HTTP 与 OAuth 的客户端可填写同一地址。

```powershell
codex mcp add requirement-space --url http://127.0.0.1:8000/mcp/
codex mcp login requirement-space
```

客户端连接地址保留末尾斜杠以避开握手重定向，后台 `OAUTH_MCP_RESOURCE` 默认仍为 `http://127.0.0.1:8000/mcp`。同一客户端选择一种接入方式即可。

以插件安装时的显式 Skill 名为例，以下三个请求可以独立发送。

> **只澄清**　$requirement-space:requirement-space 我们要做图书预约自提。请找出最影响验收的两个问题，先不要建项目或写入。

> **限定写入**　读取“图书预约”项目中我负责的任务分支。给“预约自提”增加一个“取书成功后到期检查”的反例。先给我看建议，我同意后再保存，保持待确认，不提交。

> **跨端回读**　我刚在网页调整了超时标准。请重读同一分支，列出它与上次提交的差异，只导出结果。

独立安装 Skill 时显式名称为 `$requirement-space`。也可以不加载 Skill，直接使用 MCP 工具。连接后先核对账号、项目和分支；工具名和输入以当前聊天会话实际可调用集合为准（MCP 服务返回的 `tools/list` 与 app-server 状态只证明服务发现，不能替代会话级核对）。若缺少 `list_projects` 等工具，请按[工具缺失规则](plugin/README.md#工具缺失时的规则)明确报告，不要改用本地数据库、凭据、Cookie、日志或未授权接口。本地插件的构建、更新与卸载见[插件手册](plugin/README.md)。

<a id="接口"></a>
## 运行一个无需建项的 API 示例

用浏览器登录工作台后，在**该网页的开发者控制台**执行下例。请求使用同源会话，输入两份临时状态，把同一参与者的称谓从“读者”改为“预约人”。这次比较不调用模型，也不会向项目写入内容。

```javascript
const response = await fetch("/api/capabilities/semantic-compare", {
  method: "POST",
  credentials: "same-origin",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({
    left:  { actors: [{ logical_uuid: "actor-1", name: "读者" }] },
    right: { actors: [{ logical_uuid: "actor-1", name: "预约人" }] }
  })
})
const body = await response.json()
console.log(response.status, body.result ?? body)
```

预期 HTTP 200，结果含 `equal: false` 和 `changed: ["actors"]`。删除整个 `right` 输入再调用会收到 422。对应的 MCP 工具为 `inline_semantic_compare`。

| 目的 | HTTP 或 MCP 入口 |
| --- | --- |
| 查看账号与可访问项目 | `GET /api/auth/me`、`get_connection_context`、`list_projects` |
| 定位工作区与历史 | `get_workspace_context`、`query_objects`、`list_history` |
| 从场景生成验收建议 | `POST /api/capabilities/generate/acceptance-criteria`、`generate_acceptance_criteria_inline` |
| 只导出输入数据 | `POST /api/capabilities/export/json`、`inline_export_json` |
| 修改与提交 | `apply_changes`、`create_commit`、`create_merge_request` |


<a id="维护"></a>
## 开发与维护

| 位置 | 负责什么 |
| --- | --- |
| [frontend/src/pages](frontend/src/pages) · [frontend/src/store](frontend/src/store) | 页面、分支上下文、活动同步和未保存输入 |
| [backend/main.py](backend/main.py) | FastAPI 应用装配、生命周期、异常与 MCP 挂载 |
| [backend/api/modules](backend/api/modules) | 按业务领域组织的 HTTP 路由、公开入口和应用服务 |
| [backend/application](backend/application) | 身份上下文、授权、事务、修订、回执与后台任务协调 |
| [backend/api/capability_catalog.py](backend/api/capability_catalog.py) · [backend/mcp](backend/mcp) | 能力目录、工具映射、输入输出与传输适配 |
| [backend/database](backend/database) · [alembic](alembic) | 持久化模型和数据库迁移 |
| [backend/integration](backend/integration) · [backend/services](backend/services) | 模型生成、领域计算和基础服务 |
| [backend/tests](backend/tests) · [frontend/src/tests](frontend/src/tests) | 契约、应用行为、前端状态和组件测试 |

本地完整工作区还包含[实施与维护指南](docs/implementation_plan/README.md)、`plugin/requirement-space/` 和 `plugin/scripts/`。仓库的 [.gitignore](.gitignore) 将 `docs/`、`plugin/` 排除在常规 Git 跟踪之外。交接时需同时提供相关材料。能力覆盖测试会读取实施目录内的 JSON 文件。

### 回归测试

在仓库根目录新开一个测试终端，使用单独的临时目录。测试过程中会创建和修改数据，不要连接日常工作库。

```powershell
$testRoot = Join-Path ([IO.Path]::GetTempPath()) ("rsw-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $testRoot | Out-Null
$env:DATABASE_URL = "sqlite+aiosqlite:///" + (Join-Path $testRoot "checks.db").Replace("\", "/")
$env:KNOWLEDGE_STORAGE_DIR = Join-Path $testRoot "knowledge"
.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider -q backend/tests
```

前端检查从仓库根目录执行。

```powershell
Set-Location frontend
npm run lint
npm test
npm run build
```

### 迁移、部署与故障定位

- **数据。** 在单独终端显式设置目标 `DATABASE_URL`。对空白验证库执行 `.\.venv\Scripts\python.exe -m alembic upgrade head`，再分别检查应用首启和重启。已有数据须先备份并验证可恢复性。SQLite 开启 WAL 时应使用一致性备份，勿手工拆分运行中的库文件。
- **网络。** 前后端分离时，统一配置 `PUBLIC_BASE_URL`、`PUBLIC_WEB_URL`、`ALLOWED_ORIGINS`、两种 OAuth 资源和客户端地址。正式部署使用 HTTPS 和安全 Cookie，反向代理应支持活动流和长耗时请求。不要将本机插件地址直接分发给远端用户。
- **授权。** 遇到 401 先检查登录、令牌和资源地址。403 检查委托范围、项目角色与分支权限。404 可能表示资源不存在或当前账号不可见。
- **冲突。** 409 保留原输入并读取最新依据。503 且错误码为 `write_contention` 时记录请求标识，先核对操作是否已生效，再按动作支持的幂等方式恢复。
- **验证范围。** 本机开发基线覆盖 Windows、单进程 Uvicorn、SQLite、浏览器和 Codex CLI。正式公网代理、PostgreSQL、多进程、生产知识索引及外部模型服务需要在目标环境验证。
