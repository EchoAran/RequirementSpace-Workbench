"""Audit plugin 0.1.3 package consistency and preserved 0.1.2 artifacts."""

from __future__ import annotations

import hashlib
import json
import zipfile
import secrets
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "plugin" / "dist"
OUT = ROOT / "plugin" / "verification" / "tool_completeness" / "runs" / (
    f"package_audit-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}.json"
)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def normalized_digest(data: bytes) -> str:
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def mapping(path: Path) -> dict[str, str]:
    return {p.relative_to(path).as_posix(): normalized_digest(p.read_bytes()) for p in sorted(path.rglob("*")) if p.is_file()}


def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    info = json.loads((DIST / "BUILD_INFO.json").read_text(encoding="utf-8"))
    version = info["version"]
    built = DIST / f"requirement-space-{version}"
    marketplace = DIST / "marketplace" / "plugins" / "requirement-space"
    source = ROOT / "plugin" / "requirement-space"
    zip_path = DIST / f"requirement-space-{version}.zip"
    with zipfile.ZipFile(zip_path) as archive:
        zip_files = {name.removeprefix("requirement-space/"): normalized_digest(archive.read(name))
                     for name in archive.namelist() if not name.endswith("/")}
    source_mapping = {}
    for p in sorted(source.rglob("*")):
        if not p.is_file():
            continue
        data = p.read_bytes()
        if p.name in {"mcp.json", "openai.yaml"}:
            data = data.replace(b"__REQUIREMENT_SPACE_MCP_URL__", info["mcp_url"].encode("utf-8"))
        source_mapping[p.relative_to(source).as_posix()] = normalized_digest(data)
    report = {
        "version": version,
        "zip_sha256": digest(zip_path),
        "source_matches_built": source_mapping == mapping(built),
        "built_matches_marketplace": mapping(built) == mapping(marketplace),
        "built_matches_zip": mapping(built) == zip_files,
        "old_0_1_2_zip_sha256": digest(DIST / "requirement-space-0.1.2.zip"),
        "old_0_1_2_history_preserved": (DIST / "history" / "0.1.2" / "BUILD_INFO.json").exists(),
        "old_0_1_2_marketplace_preserved": (DIST / "history" / "0.1.2" / "marketplace").exists(),
        "old_0_1_3_zip_sha256": digest(DIST / "requirement-space-0.1.3.zip"),
        "old_0_1_3_history_preserved": (DIST / "history" / "0.1.3" / "BUILD_INFO.json").exists(),
        "old_0_1_3_marketplace_preserved": (DIST / "history" / "0.1.3" / "marketplace").exists(),
        "old_0_1_4_zip_sha256": digest(DIST / "requirement-space-0.1.4.zip"),
        "old_0_1_4_history_preserved": (DIST / "history" / "0.1.4" / "BUILD_INFO.json").exists(),
        "old_0_1_4_marketplace_preserved": (DIST / "history" / "0.1.4" / "marketplace").exists(),
        "expected_old_0_1_2_zip": digest(DIST / "requirement-space-0.1.2.zip") == "482ea02feeea413fd0fe489149b5fa34d721dd09d42e9ab0b1fe98150c3bd301",
        "expected_old_0_1_3_zip": digest(DIST / "requirement-space-0.1.3.zip") == "76405fcff2b0203ef900c2b88386fb487cbb15b753c6d76769042d860439cd8e",
        "expected_old_0_1_4_zip": digest(DIST / "requirement-space-0.1.4.zip") == "0779833257924cec10f8dbc2d87b94a4f4e41cd5d75c8e5fafc75c48dee53752",
        "current_plugin_json_version": json.loads((source / "plugin.json").read_text(encoding="utf-8"))["version"],
    }
    report["ok"] = all(report[k] for k in [
        "source_matches_built", "built_matches_marketplace", "built_matches_zip",
        "old_0_1_2_history_preserved", "old_0_1_2_marketplace_preserved",
        "old_0_1_3_history_preserved", "old_0_1_3_marketplace_preserved",
        "old_0_1_4_history_preserved", "old_0_1_4_marketplace_preserved",
        "expected_old_0_1_2_zip", "expected_old_0_1_3_zip",
        "expected_old_0_1_4_zip",
    ]) and report["current_plugin_json_version"] == version
    assert report["ok"], report
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
