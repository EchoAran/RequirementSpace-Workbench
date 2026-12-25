"""Round-2 package audit: source, dist, ZIP, marketplace and installed cache."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[2]
VERSION = json.loads((WORKSPACE / "plugin" / "requirement-space" / "plugin.json").read_text(encoding="utf-8"))["version"]
DIST = WORKSPACE / "plugin" / "dist"
SOURCE = WORKSPACE / "plugin" / "requirement-space"
BUILT = DIST / f"requirement-space-{VERSION}"
ZIP = DIST / f"requirement-space-{VERSION}.zip"
MARKETPLACE = DIST / "marketplace"
CODEX_JS = Path(os.environ["APPDATA"]) / "npm" / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
RUNTIME_ROOT = Path(r"E:\CodexTemp\RequirementSpace-Workbench")
OUT = WORKSPACE / "plugin" / "verification" / "round2" / "package_audit.json"


def hashes(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def main() -> None:
    build_info = json.loads((DIST / "BUILD_INFO.json").read_text(encoding="utf-8"))
    mcp_url = build_info["mcp_url"]
    source_hashes = hashes(SOURCE)
    built_hashes = hashes(BUILT)
    marketplace_hashes = hashes(MARKETPLACE / "plugins" / "requirement-space")
    normalized_source = {}
    normalized_built = dict(built_hashes)
    for relative, digest in source_hashes.items():
        if relative in {"mcp.json", "skills/requirement-space/agents/openai.yaml"}:
            text = (SOURCE / relative).read_text(encoding="utf-8").replace(
                "__REQUIREMENT_SPACE_MCP_URL__", mcp_url
            )
            built_text = (BUILT / relative).read_text(encoding="utf-8")
            normalized_source[relative] = hashlib.sha256(
                text.replace("\r\n", "\n").encode("utf-8")
            ).hexdigest()
            normalized_built[relative] = hashlib.sha256(
                built_text.replace("\r\n", "\n").encode("utf-8")
            ).hexdigest()
        else:
            normalized_source[relative] = digest

    zip_hashes = {}
    with zipfile.ZipFile(ZIP) as archive:
        for name in archive.namelist():
            if name.endswith("/"):
                continue
            relative = name.removeprefix("requirement-space/")
            zip_hashes[relative] = hashlib.sha256(archive.read(name)).hexdigest()

    runtime = Path(tempfile.mkdtemp(prefix="b02-audit-", dir=str(RUNTIME_ROOT)))
    env = os.environ.copy()
    env.update(
        {"USERPROFILE": str(runtime), "HOME": str(runtime), "CODEX_HOME": str(runtime / ".codex")}
    )
    installed_hashes = {}
    try:
        (runtime / ".codex").mkdir()
        for args in (
            ["plugin", "marketplace", "add", str(MARKETPLACE), "--json"],
            ["plugin", "add", "requirement-space@requirement-space-local", "--json"],
        ):
            proc = subprocess.run(
                ["node", str(CODEX_JS), *args],
                cwd=str(WORKSPACE), env=env, capture_output=True, text=True, encoding="utf-8", timeout=120,
            )
            if proc.returncode != 0:
                raise SystemExit(f"command failed: {args}: {proc.stderr}")
        cache = runtime / ".codex" / "plugins" / "cache" / "requirement-space-local" / "requirement-space" / VERSION
        installed_hashes = hashes(cache)
    finally:
        shutil.rmtree(runtime, ignore_errors=True)

    sums = {}
    for line in (DIST / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines():
        digest, name = line.split("  ", 1)
        sums[name] = digest
    report = {
        "plugin_version": VERSION,
        "build_info": build_info,
        "zip_sha256_matches_build_info": sums.get(ZIP.name) == hashlib.sha256(ZIP.read_bytes()).hexdigest() == build_info["package_sha256"],
        "source_normalized_equals_dist": normalized_source == normalized_built,
        "dist_equals_marketplace": built_hashes == marketplace_hashes,
        "zip_equals_dist": zip_hashes == built_hashes,
        "installed_cache_equals_dist": installed_hashes == built_hashes,
        "source_files": len(source_hashes),
        "built_files": len(built_hashes),
        "installed_files": len(installed_hashes),
        "source_only_after_normalization": sorted(set(normalized_source) - set(built_hashes)),
        "built_only_after_normalization": sorted(set(built_hashes) - set(normalized_source)),
    }
    report["ok"] = all(
        report[key]
        for key in (
            "zip_sha256_matches_build_info",
            "source_normalized_equals_dist",
            "dist_equals_marketplace",
            "zip_equals_dist",
            "installed_cache_equals_dist",
        )
    )
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
