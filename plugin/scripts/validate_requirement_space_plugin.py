#!/usr/bin/env python
"""Static checks for the Requirement Space plugin source and built package."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import zipfile
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
SOURCE = REPO / "plugin" / "requirement-space"
PLACEHOLDER = "__REQUIREMENT_SPACE_MCP_URL__"
VERBS = (
    "get_", "list_", "create_", "update_", "delete_", "apply_", "write_",
    "generate_", "confirm_", "discard_", "accept_", "reject_", "preview_",
    "review_", "merge_", "inline_", "query_", "set_", "add_", "remove_",
    "manage_", "transition_", "transfer_", "rename_", "upload_", "retry_",
    "rediagnose_", "resolve_", "reopen_", "cancel_", "decide_", "submit_",
    "export_", "refine_", "regenerate_", "defer_", "mark_", "complete_",
    "interview_", "close_", "commit_", "revert_",
)
FORBIDDEN_FILENAME_RE = re.compile(
    r"(^|/)(\.env(\.|$)|auth\.json$|.*\.(db|sqlite|sqlite3|pem|key|p12|pfx)$|"
    r".*\.db-(shm|wal)$|credentials.*|secrets?.*)$",
    re.IGNORECASE,
)
SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{20,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]{30,}"),
)
USER_PATH_RE = re.compile(r"[A-Za-z]:\\Users\\[^\\\s]+", re.IGNORECASE)


class Checker:
    def __init__(self) -> None:
        self.checks: list[dict] = []
        self.errors: list[str] = []

    def check(self, name: str, ok: bool, detail: str = "") -> None:
        self.checks.append({"name": name, "ok": bool(ok), "detail": detail})
        if not ok:
            self.errors.append(f"{name}: {detail}")

    @property
    def ok(self) -> bool:
        return not self.errors


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def skill_frontmatter(text: str) -> dict:
    if not text.startswith("---\n"):
        raise ValueError("missing YAML frontmatter")
    end = text.find("\n---\n", 4)
    if end < 0:
        raise ValueError("unterminated YAML frontmatter")
    return yaml.safe_load(text[4:end]) or {}


def all_skill_files(root: Path) -> list[Path]:
    return [p for p in sorted(root.rglob("*")) if p.is_file()]


def tool_tokens(text: str) -> set[str]:
    tokens = set(re.findall(r"`([A-Za-z][A-Za-z0-9_]*)`", text))
    return {
        token
        for token in tokens
        if token.startswith(VERBS)
        and "_" in token
        and not token.endswith("_")
        and "*" not in token
        and not token.endswith(("_id", "_ref", "_key", "_revision", "_status", "_name", "_at", "_count", "_url", "_head"))
    }


def check_skill_docs(checker: Checker, plugin_root: Path, tools: set[str], *, source: bool) -> None:
    skill_root = plugin_root / "skills" / "requirement-space"
    skill_file = skill_root / "SKILL.md"
    checker.check("skill-file-exists", skill_file.is_file(), str(skill_file))
    if not skill_file.is_file():
        return
    meta = skill_frontmatter(skill_file.read_text(encoding="utf-8"))
    checker.check("skill-name-valid", meta.get("name") == "requirement-space", repr(meta.get("name")))
    description = meta.get("description") or ""
    checker.check("skill-description-present", bool(description) and len(description) <= 1024, f"len={len(description)}")
    checker.check(
        "skill-description-scope",
        "Requirement Space" in description and "Do not use for generic" in description,
        "description must name the task and the non-trigger scope",
    )
    checker.check("skill-under-500-lines", len(skill_file.read_text(encoding="utf-8").splitlines()) <= 500)
    references = skill_root / "references"
    examples = skill_root / "examples"
    for required in ["tool-catalog.json", "tool-index.md", "capability-map.md", "capability-map.json", "state-and-safety.md"]:
        checker.check(f"reference-{required}", (references / required).is_file(), str(references / required))
    required_examples = {
        "analysis-only.md", "zero-project-build.md", "existing-project-clarify.md",
        "unconfirmed-assumptions.md", "candidate-compare.md", "revision-conflict.md",
        "personal-merge.md", "team-review.md", "long-task-reopen.md", "generate-compare-export.md",
    }
    present = {p.name for p in examples.glob("*.md")} if examples.is_dir() else set()
    checker.check("examples-coverage", required_examples <= present, f"missing={sorted(required_examples - present)}")

    for path in all_skill_files(skill_root):
        if path.suffix.lower() not in {".md", ".json", ".yaml", ".yml", ".txt"}:
            continue
        text = path.read_text(encoding="utf-8")
        if path.relative_to(skill_root).as_posix() != "agents/openai.yaml":
            checker.check(
                f"no-embedded-url-{path.relative_to(skill_root).as_posix()}",
                not re.search(r"https?://", text),
                "Skill/reference content must not hardcode deployment URLs; the generated agents/openai.yaml dependency URL is the build-time connection setting",
            )
        if path.suffix == ".md":
            unknown = sorted(tool_tokens(text) - tools)
            checker.check(
                f"tool-references-known-{path.relative_to(skill_root).as_posix()}",
                not unknown,
                f"unknown={unknown}",
            )
            for target in re.findall(r"\]\(([^)#]+)\)", text):
                if target.startswith("http"):
                    continue
                checker.check(
                    f"local-link-{path.relative_to(skill_root).as_posix()}-{target}",
                    (path.parent / target).resolve().is_file(),
                    target,
                )

    yaml_path = skill_root / "agents" / "openai.yaml"
    agent = yaml.safe_load(yaml_path.read_text(encoding="utf-8")) if yaml_path.is_file() else {}
    checker.check("skill-agent-yaml", isinstance(agent, dict) and bool(agent.get("interface")), "agents/openai.yaml")
    deps = ((agent or {}).get("dependencies") or {}).get("tools") or []
    checker.check(
        "skill-dependency-mcp",
        len(deps) == 1 and deps[0].get("type") == "mcp" and deps[0].get("value") == "requirement-space"
        and deps[0].get("transport") == "streamable-http",
        repr(deps),
    )
    if deps:
        url = deps[0].get("url", "")
        checker.check(
            "skill-dependency-url-form",
            (url == PLACEHOLDER) if source else (url.startswith(("http://", "https://")) and url != PLACEHOLDER),
            url,
        )


def check_package(checker: Checker, plugin_root: Path, *, source: bool) -> None:
    manifest = read_json(plugin_root / "plugin.json")
    checker.check("plugin-schema", manifest.get("$schema") == "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json")
    checker.check("plugin-name", manifest.get("name") == "requirement-space", repr(manifest.get("name")))
    checker.check("plugin-version", bool(re.fullmatch(r"\d+\.\d+\.\d+", str(manifest.get("version")))), str(manifest.get("version")))
    checker.check("plugin-skills", manifest.get("skills") == "./skills/", repr(manifest.get("skills")))
    checker.check("plugin-description", bool(manifest.get("description")))
    interface = ((manifest.get("extensions") or {}).get("com.openai") or {}).get("interface") or {}
    checker.check(
        "plugin-interface",
        all(interface.get(key) for key in ("displayName", "shortDescription", "longDescription", "developerName", "category")),
        "interface metadata incomplete",
    )
    for key in ("composerIcon", "logo"):
        relative = interface.get(key)
        checker.check(f"plugin-asset-{key}", bool(relative) and (plugin_root / relative).is_file(), str(relative))
    server = read_json(plugin_root / "mcp.json")
    checker.check("mcp-schema", server.get("$schema") == "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json")
    servers = server.get("mcpServers") or {}
    entry = servers.get("requirement-space") or {}
    checker.check("mcp-server-name", set(servers) == {"requirement-space"}, repr(sorted(servers)))
    checker.check("mcp-transport", entry.get("type") == "streamable-http", repr(entry.get("type")))
    url = entry.get("url", "")
    checker.check(
        "mcp-url-form",
        (url == PLACEHOLDER) if source else (url.startswith(("http://", "https://")) and url != PLACEHOLDER),
        url,
    )
    if not source:
        agent_url = yaml.safe_load(
            (plugin_root / "skills" / "requirement-space" / "agents" / "openai.yaml").read_text(encoding="utf-8")
        )["dependencies"]["tools"][0]["url"]
        checker.check("mcp-url-matches-skill-dependency", agent_url == url, f"{agent_url!r} != {url!r}")

    for path in all_skill_files(plugin_root):
        rel = path.relative_to(plugin_root).as_posix()
        checker.check(f"forbidden-file-{rel}", not FORBIDDEN_FILENAME_RE.search(rel), rel)
        if path.suffix.lower() in {".json", ".yaml", ".yml", ".md", ".txt", ".svg"}:
            text = path.read_text(encoding="utf-8")
            for pattern in SECRET_PATTERNS:
                if pattern.search(text):
                    checker.check(f"no-secret-pattern-{rel}", False, pattern.pattern)
            checker.check(f"no-user-path-{rel}", not USER_PATH_RE.search(text), rel)
            if source:
                checker.check(
                    f"placeholder-presence-{rel}",
                    (PLACEHOLDER in text) == (rel in {"mcp.json", "skills/requirement-space/agents/openai.yaml"}),
                    rel,
                )
            else:
                checker.check(f"no-placeholder-{rel}", PLACEHOLDER not in text, rel)

    catalog_path = plugin_root / "skills" / "requirement-space" / "references" / "tool-catalog.json"
    catalog = read_json(catalog_path)
    tools = catalog.get("tools") or []
    names = [tool.get("name") for tool in tools]
    checker.check("tool-catalog-count", catalog.get("tool_count") == len(tools), f"{catalog.get('tool_count')} != {len(tools)}")
    checker.check("tool-catalog-unique", len(names) == len(set(names)))
    canonical = json.dumps(tools, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    checker.check("tool-catalog-hash", catalog.get("tools_sha256") == hashlib.sha256(canonical).hexdigest())
    check_skill_docs(checker, plugin_root, set(names), source=source)

    if not source:
        output_dir = plugin_root.parent
        zip_path = output_dir / f"{plugin_root.name}.zip"
        checker.check("zip-exists", zip_path.is_file(), str(zip_path))
        if zip_path.is_file():
            with zipfile.ZipFile(zip_path) as archive:
                members = set(archive.namelist())
                checker.check(
                    "zip-required-members",
                    {"requirement-space/plugin.json", "requirement-space/mcp.json",
                     "requirement-space/skills/requirement-space/SKILL.md"} <= members,
                )
                forbidden = [name for name in members if FORBIDDEN_FILENAME_RE.search(name)]
                checker.check("zip-no-forbidden-files", not forbidden, repr(forbidden))
                for name in members:
                    if name.endswith("/"):
                        continue
                    if name.endswith((".json", ".yaml", ".yml", ".md", ".txt", ".svg")):
                        data = archive.read(name).decode("utf-8", errors="replace")
                        checker.check(f"zip-no-placeholder-{name}", PLACEHOLDER not in data, name)
        sums = output_dir / "SHA256SUMS.txt"
        if sums.is_file():
            lines = [line.strip() for line in sums.read_text(encoding="utf-8").splitlines() if line.strip()]
            expected = f"{sha256_file(zip_path)}  {zip_path.name}" if zip_path.is_file() else ""
            checker.check("zip-sha256", expected in lines, expected)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--built", type=Path, default=None)
    parser.add_argument("--report", type=Path, default=None)
    parser.add_argument("--tools-list", type=Path, default=None)
    args = parser.parse_args()

    checker = Checker()
    check_package(checker, args.source.resolve(), source=True)
    if args.built and args.built.exists():
        check_package(checker, args.built.resolve(), source=False)
    elif args.built:
        checker.check("built-package-exists", False, str(args.built))

    if args.tools_list:
        live = read_json(args.tools_list)
        live_tools = live.get("tools") if isinstance(live, dict) else live
        catalog = read_json(
            args.source.resolve() / "skills" / "requirement-space" / "references" / "tool-catalog.json"
        )
        checker.check(
            "catalog-matches-live-tool-names",
            sorted(tool["name"] for tool in live_tools) == sorted(tool["name"] for tool in catalog["tools"]),
            "live tools/list and reference catalog differ",
        )

    report = {
        "ok": checker.ok,
        "error_count": len(checker.errors),
        "errors": checker.errors,
        "check_count": len(checker.checks),
        "checks": checker.checks,
    }
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: report[key] for key in ("ok", "error_count", "check_count", "errors")}, ensure_ascii=False, indent=2))
    return 0 if checker.ok else 1


if __name__ == "__main__":
    sys.exit(main())
