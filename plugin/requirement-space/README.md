# Requirement Space plugin package

This package provides the `requirement-space` Skill and, for the traditional optional
setup, a bundled remote Streamable HTTP MCP declaration for the Requirement Space
backend. The Skill contains no deployment origin; the MCP URL is supplied by the
host configuration (or by the optional build input for the bundled transport).

## What is inside

- `plugin.json` — portable Agent Plugins 1.0.0 manifest with OpenAI presentation metadata.
- `mcp.json` — the optional bundled remote `requirement-space` MCP declaration.
- `skills/requirement-space/SKILL.md` — working method, tool availability/missing-tool rules, and tool routing.
- `skills/requirement-space/agents/openai.yaml` — skill interface and optional MCP dependency declaration.
- `skills/requirement-space/references/` — generated live tool catalog, capability map, state/safety guide, and on-demand task playbooks.
- `skills/requirement-space/examples/` — worked patterns for analysis, edits, assumptions, candidates, conflicts, merges, reviews, reopening, and inline capabilities.
- `assets/requirement-space.svg` — plugin/skill icon.

The plugin does not contain a second backend, database, permission system, OAuth
server, model credential, or credential store. Business facts, mutations,
transactions, confirmations, receipts, audit, and versions stay in the existing
Requirement Space backend.

## Current Codex Desktop installation: Skill plugin + native MCP

Codex Desktop 26.1215.5372.0 / bundled CLI 0.179.0-alpha.5.1 has a session-level
tool-exposure limit when the plugin's bundled MCP declaration is enabled: the
MCP server and app-server status can discover 156 tools while the actual chat
session exposes only 91, omitting business tools such as `list_projects`,
`write_actor`, and `write_feature`. Use the split installation for the complete
tool set, and keep the plugin installed for its Skill:

1. Install this plugin from the local marketplace as usual so the
   `requirement-space:requirement-space` Skill remains available.
2. Disable only the plugin's bundled MCP registration in the host configuration,
   and register the same service under native `mcp_servers.requirement-space`:

```toml
[plugins."requirement-space@requirement-space-local".mcp_servers.requirement-space]
enabled = false

[mcp_servers.requirement-space]
url = "http://127.0.0.1:8000/mcp/"
```

For intranet or production, replace the native URL with the deployment's
client-reachable HTTPS `/mcp/` address. Keep the trailing slash on the transport
path; the OAuth resource remains the server-configured resource without the
transport slash. Do not hardcode a deployment origin in the Skill or prompts.
Repository-level examples for local, intranet, and production are in
`plugin/config-examples/codex-split/`.

3. Restart or start a new Codex session, complete `requirement-space` OAuth
   through the native MCP login, and verify the **current chat session's**
   callable tool names—not only the server-discovery count.

The repository-level `plugin/README.md` has the complete commands, merge/backup
rules, login, verification, update, and rollback steps.

## Traditional bundled-MCP installation (optional; known limitation)

Installing this plugin without the split configuration keeps the older
plugin-provided MCP transport. It remains the verified optional path on Codex CLI
0.149.1. On the current Codex Desktop build above, the bundled path exposes only
the 91-tool chat subset; do not use it when full business capability is required
until the host version is revalidated. Do not delete fields, rename tools, change
ordering, or relax authorization to work around this host behavior.

## Deployment parameters and Skill isolation

The Skill source is not tied to one deployment origin. The optional build script
injects the MCP URL supplied at build/install time into the bundled `mcp.json`
and the skill dependency declaration only for the traditional transport. In the
recommended split mode, the deployment address comes from the host's native
`mcp_servers.requirement-space` table and the plugin's bundled registration is
disabled; the same plugin/Skill can be used with local, intranet, or production
servers. The backend's own deployment configuration supplies the OAuth issuer,
API resource audience, MCP resource audience, Web origin, and service
database/storage paths.

Important deployment facts:

- Use the MCP endpoint address configured for the target backend, including its
  exact path. For the current Codex clients on Windows, the backend's `/mcp`
  endpoint must be addressed with a trailing slash (`/mcp/`) because the mounted
  FastAPI app returns a 307 redirect for `/mcp`, and the installed Codex MCP
  transport does not follow that redirect during its initialize handshake. The
  backend OAuth audience remains the configured MCP resource (for example
  `PUBLIC_BASE_URL/mcp`), so the trailing slash does not change the audience.
- Use HTTP only for loopback development; use HTTPS for any remote deployment.
- Never put client secrets, access tokens, passwords, model API keys, or user
  data in this package or the Skill.

## Tool availability rules

The packaged catalog, the connected MCP server's discovered `tools/list`, and the
tools exposed in the current chat are separate sets. If a required tool is
missing—for example `list_projects`, `write_actor`, or `write_feature`—report the
exact missing name and only results from real successful calls. Never use shell
or local database/SQLite access, filesystem caches, credentials, cookies, logs,
environment variables, or unauthorized direct HTTP as a fallback. Distinguish a
missing tool from `401`/`403`/`409` and use the normal OAuth-authorized connector.
See the packaged `SKILL.md` and `references/state-and-safety.md` for the full rule.

## Install and use

The host must support Codex plugins and local marketplaces. Codex CLI 0.149.1 is
the locally exercised host for the traditional bundled package. On Codex Desktop
26.1215.5372.0 / CLI 0.179.0-alpha.5.1 use the split installation above for the
full session tool set; the full desktop split acceptance is recorded in the
repository under `plugin/verification/tool_completeness/`. ChatGPT web/mobile use
the public plugin directory, not a local marketplace; the IDE extension does not
support plugins.

1. Build the package from the repository root with a valid MCP URL for the
   optional bundled transport (see repository `plugin/README.md`).
2. Register the generated local marketplace and install `requirement-space`.
3. For the current desktop recommendation, merge the split host configuration
   and disable the bundled MCP registration while keeping the plugin/Skill enabled.
4. Restart or start a new Codex session.
5. When prompted, complete the Requirement Space OAuth login in Codex for the
   native or bundled `requirement-space` server. Codex discovers the backend's
   OAuth metadata, registers a client (DCR), and stores the token itself. The
   plugin package stores no token.
6. Invoke the **plugin-installed** skill explicitly with
   `$requirement-space:requirement-space` (plugin qualified name). Use the bare
   standalone name `$requirement-space` only when the skill is installed
   independently (not as part of this plugin).

Exact commands and update/uninstall/revocation steps are in the repository-level
`plugin/README.md`.

## Skill name

The formal skill name is `requirement-space` because the Agent Skills standard
allows lowercase letters, digits, and hyphens only. The product name is
Requirement Space; the directory and name must match.

- Plugin installation: use `$requirement-space:requirement-space`.
- Standalone skill installation: the skill name is `requirement-space`; use
  `$requirement-space`.
- The client skill selector shows the installed entry; when installed from this
  plugin select the plugin-qualified entry.
