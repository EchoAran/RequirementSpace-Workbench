#!/usr/bin/env python
"""Regenerate plugin references from a live MCP tools/list and B01 coverage.

This script only indexes real service output. It does not define or edit business
contracts and never stores credentials or deployment URLs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path


def _load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _tool_list(raw) -> list[dict]:
    if isinstance(raw, dict):
        raw = raw.get("tools")
    if not isinstance(raw, list):
        raise SystemExit("tools list must be a JSON list or an object with a tools list")
    tools = []
    seen = set()
    for item in raw:
        name = item.get("name")
        if not name or name in seen:
            raise SystemExit(f"invalid or duplicate tool name: {name!r}")
        seen.add(name)
        tools.append(item)
    return sorted(tools, key=lambda item: item["name"])


def _one_line(value: str, limit: int = 0) -> str:
    text = " ".join(str(value or "").split()).replace("|", "\\|")
    if limit and len(text) > limit:
        return text[: limit - 1].rstrip() + "…"
    return text


def refresh(tools_list: Path, coverage_json: Path, skill_dir: Path, discovered_at: str):
    raw = _load_json(tools_list)
    tools = _tool_list(raw)
    canonical = json.dumps(
        tools, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    digest = hashlib.sha256(canonical).hexdigest()
    references = skill_dir / "references"
    references.mkdir(parents=True, exist_ok=True)

    catalog = {
        "schema": "requirement-space.tool-catalog.v1",
        "discovered_at": discovered_at,
        "tool_count": len(tools),
        "tools_sha256": digest,
        "source_note": (
            "Generated from a live MCP tools/list response from the Requirement "
            "Space service. The service and B01 shared application contracts are "
            "authoritative if a schema changes."
        ),
        "tools": tools,
    }
    (references / "tool-catalog.json").write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    lines = [
        "# Requirement Space MCP tool index",
        "",
        f"Generated from a live MCP tools/list response; {len(tools)} tools.",
        "Use the live connector schema and this index only as an index of real tools;",
        "the backend/shared application contract is authoritative for behavior.",
        "Before naming a tool, verify it here or against the live tool list. If neither",
        "is readable, say that you cannot verify the exact tool name; do not guess.",
        "",
        "Zero-project tools from this catalog (no project creation or implicit write):",
        "",
    ]
    inline_names = (
        "generate_acceptance_criteria_inline",
        "inline_semantic_compare",
        "inline_export_json",
    )
    inline_notes = {
        "generate_acceptance_criteria_inline": "acceptance-criteria suggestions; needs model configuration",
        "inline_semantic_compare": "compare two supplied requirement states",
        "inline_export_json": "export supplied JSON",
    }
    missing_inline = [name for name in inline_names if name not in {tool["name"] for tool in tools}]
    if missing_inline:
        raise SystemExit(f"live tool catalog is missing expected zero-project tools: {missing_inline}")
    for name in inline_names:
        lines.append(f"- `{name}` — {inline_notes[name]}")
    lines += [
        "",
        "| Tool | Required arguments | Description |",
        "| --- | --- | --- |",
    ]
    for tool in tools:
        schema = tool.get("input_schema") or {}
        required = ", ".join(schema.get("required") or []) or "—"
        lines.append(
            f"| `{tool['name']}` | {required} | {_one_line(tool.get('description'), 260)} |"
        )
    lines.append("")
    (references / "tool-index.md").write_text("\n".join(lines), encoding="utf-8")

    coverage = _load_json(coverage_json)
    rows = coverage.get("rows") or []
    tool_names = {tool["name"] for tool in tools}
    capabilities = []
    unknown_tools: set[str] = set()
    by_module: dict[str, list[dict]] = {}
    for row in rows:
        row_tools = sorted(set(row.get("tools") or []))
        unknown_tools.update(tool for tool in row_tools if tool not in tool_names)
        entry = {
            "capability_id": row.get("capability_id"),
            "module": row.get("module"),
            "summary": row.get("summary"),
            "status": row.get("status"),
            "scopes": row.get("scopes") or [],
            "input_sources": row.get("input_sources") or [],
            "tools": row_tools,
            "http_routes": row.get("http_routes") or [],
        }
        capabilities.append(entry)
        by_module.setdefault(str(row.get("module") or "other"), []).append(entry)

    out = {
        "schema": "requirement-space.capability-index.v1",
        "source_schema": coverage.get("schema_revision"),
        "generated_at": discovered_at,
        "source_note": (
            "Generated from B01 capability coverage. Tool names are checked against "
            "the live MCP tool catalog; business contracts remain with the backend."
        ),
        "unknown_tools": sorted(unknown_tools),
        "capabilities": capabilities,
    }
    (references / "capability-map.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    md = [
        "# Requirement Space capability map",
        "",
        f"Generated from B01 capability coverage `{coverage.get('schema_revision')}` and",
        f"checked against a live MCP tools/list ({len(tools)} tools).",
        "Tools are grouped by capability; use `tool-index.md` and the live connector",
        "for exact arguments. This map is routing guidance, not a second business contract.",
        "",
    ]
    if unknown_tools:
        md += ["Coverage-only tool names not present in this live catalog: " + ", ".join(sorted(unknown_tools)), ""]
    for module in sorted(by_module):
        md.append(f"## {module}")
        md.append("")
        for entry in by_module[module]:
            tools_text = ", ".join(f"`{name}`" for name in entry["tools"]) or "—"
            scopes = ", ".join(f"`{scope}`" for scope in entry["scopes"]) or "—"
            sources = ", ".join(entry["input_sources"]) or "—"
            md.append(
                f"- **{entry['capability_id']}** — {entry['summary']}\n"
                f"  - tools: {tools_text}\n"
                f"  - scopes: {scopes}; inputs: {sources}"
            )
        md.append("")
    (references / "capability-map.md").write_text("\n".join(md), encoding="utf-8")

    print(
        json.dumps(
            {
                "tools": len(tools),
                "tools_sha256": digest,
                "capabilities": len(capabilities),
                "unknown_tools": sorted(unknown_tools),
            },
            ensure_ascii=False,
        )
    )


def main() -> None:
    repo = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser()
    parser.add_argument("--tools-list", required=True, type=Path)
    parser.add_argument(
        "--coverage-json",
        type=Path,
        default=repo
        / "docs/implementation_plan/workbench_agent_integration/part_b_agent/b01_capability_coverage.json",
    )
    parser.add_argument(
        "--skill-dir",
        type=Path,
        default=repo / "plugin/requirement-space/skills/requirement-space",
    )
    parser.add_argument(
        "--discovered-at",
        default=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    args = parser.parse_args()
    refresh(
        args.tools_list.resolve(),
        args.coverage_json.resolve(),
        args.skill_dir.resolve(),
        args.discovered_at,
    )


if __name__ == "__main__":
    main()
