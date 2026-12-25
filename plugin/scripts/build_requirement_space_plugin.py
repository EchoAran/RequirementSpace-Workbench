#!/usr/bin/env python
"""Build an installable Requirement Space plugin package and local marketplace.

The source tree contains placeholders for deployment-specific URLs. This build
script injects the MCP URL given at build/install time and produces:

- plugin/dist/requirement-space-<version>/       installable plugin directory
- plugin/dist/requirement-space-<version>.zip    reviewable package
- plugin/dist/marketplace/                        local Codex marketplace
- plugin/dist/SHA256SUMS.txt, BUILD_INFO.json

No credentials, tokens, databases, or customer data belong in the package.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

REPO = Path(__file__).resolve().parents[2]
SOURCE = REPO / "plugin" / "requirement-space"
PLACEHOLDER = "__REQUIREMENT_SPACE_MCP_URL__"
MARKETPLACE_NAME = "requirement-space-local"


def validate_mcp_url(value: str) -> str:
    url = value.strip()
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise SystemExit(f"--mcp-url must be an absolute http(s) URL: {value!r}")
    if parsed.username or parsed.password:
        raise SystemExit("--mcp-url must not contain credentials")
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "http" and host not in {"127.0.0.1", "localhost", "::1"}:
        raise SystemExit("plain HTTP is limited to loopback; use HTTPS for a remote deployment")
    if not parsed.path or not parsed.path.strip("/"):
        raise SystemExit("--mcp-url must include the MCP path, for example https://host/mcp")
    return url


def replace_placeholders(path: Path, mcp_url: str) -> None:
    text = path.read_text(encoding="utf-8")
    if text.count(PLACEHOLDER) != 1:
        raise SystemExit(f"expected one URL placeholder in {path}, found {text.count(PLACEHOLDER)}")
    path.write_text(text.replace(PLACEHOLDER, mcp_url), encoding="utf-8")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def zip_plugin(plugin_dir: Path, zip_path: Path, version: str) -> None:
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(plugin_dir.rglob("*")):
            if path.is_file():
                arcname = Path("requirement-space") / path.relative_to(plugin_dir)
                archive.write(path, arcname.as_posix())


def build(mcp_url: str, output_dir: Path) -> dict:
    mcp_url = validate_mcp_url(mcp_url)
    manifest_src = json.loads((SOURCE / "plugin.json").read_text(encoding="utf-8"))
    version = str(manifest_src["version"])
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    plugin_target = output_dir / f"requirement-space-{version}"
    zip_target = output_dir / f"requirement-space-{version}.zip"
    marketplace_root = output_dir / "marketplace"
    marketplace_plugin = marketplace_root / "plugins" / "requirement-space"

    for target in (plugin_target, zip_target, marketplace_root):
        resolved = target.resolve()
        if output_dir != resolved and output_dir not in resolved.parents:
            raise SystemExit(f"refusing to remove path outside output dir: {resolved}")
        if resolved.exists():
            if resolved.is_dir():
                shutil.rmtree(resolved)
            else:
                resolved.unlink()

    shutil.copytree(
        SOURCE,
        plugin_target,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"),
    )
    replace_placeholders(plugin_target / "mcp.json", mcp_url)
    replace_placeholders(
        plugin_target / "skills" / "requirement-space" / "agents" / "openai.yaml",
        mcp_url,
    )
    for path in plugin_target.rglob("*"):
        if path.is_file() and path.suffix.lower() in {".json", ".yaml", ".yml", ".md"}:
            if PLACEHOLDER in path.read_text(encoding="utf-8"):
                raise SystemExit(f"unresolved deployment placeholder in {path}")

    marketplace_dir = marketplace_root / ".agents" / "plugins"
    marketplace_dir.mkdir(parents=True, exist_ok=True)
    marketplace_manifest = {
        "name": MARKETPLACE_NAME,
        "interface": {"displayName": "Requirement Space (local package)"},
        "plugins": [
            {
                "name": "requirement-space",
                "source": {"source": "local", "path": "./plugins/requirement-space"},
                "policy": {
                    "installation": "AVAILABLE",
                    "authentication": "ON_INSTALL",
                },
                "category": "Productivity",
            }
        ],
    }
    (marketplace_dir / "marketplace.json").write_text(
        json.dumps(marketplace_manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    shutil.copytree(plugin_target, marketplace_plugin)

    zip_plugin(plugin_target, zip_target, version)

    info = {
        "plugin": "requirement-space",
        "version": version,
        "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "mcp_url": mcp_url,
        "plugin_dir": plugin_target.name,
        "zip": zip_target.name,
        "marketplace": "marketplace",
        "marketplace_name": MARKETPLACE_NAME,
        "package_sha256": sha256_file(zip_target),
    }
    (output_dir / "BUILD_INFO.json").write_text(
        json.dumps(info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    hashes = [
        f"{sha256_file(zip_target)}  {zip_target.name}",
        f"{sha256_file(plugin_target / 'plugin.json')}  {plugin_target.name}/plugin.json",
        f"{sha256_file(plugin_target / 'mcp.json')}  {plugin_target.name}/mcp.json",
    ]
    (output_dir / "SHA256SUMS.txt").write_text("\n".join(hashes) + "\n", encoding="utf-8")
    return info


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mcp-url", required=True)
    parser.add_argument("--output-dir", type=Path, default=REPO / "plugin" / "dist")
    args = parser.parse_args()
    info = build(args.mcp_url, args.output_dir)
    print(json.dumps(info, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
