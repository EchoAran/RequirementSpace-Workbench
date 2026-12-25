"""A08-04/05/06：能力目录覆盖、路由存在性与 scope 合同。"""

from __future__ import annotations

import importlib
from pathlib import Path

from backend.api.capability_catalog import (
    CAPABILITIES,
    OAUTH_INFRASTRUCTURE_PREFIXES,
    ROUTE_CAPABILITIES,
    is_oauth_infrastructure,
)
from backend.application.delegation import ALL_SCOPES
from backend.main import app

_DOCS_PATHS = {"/docs", "/docs/oauth2-redirect", "/openapi.json", "/redoc"}


def _app_routes() -> set[tuple[str, str]]:
    routes: set[tuple[str, str]] = set()
    for route in app.routes:
        methods = getattr(route, "methods", None)
        path = getattr(route, "path", None)
        if not methods or not path:
            continue
        for method in methods:
            if method in {"HEAD", "OPTIONS"}:
                continue
            routes.add((method, path))
    return routes


def test_every_business_route_is_registered_in_catalog():
    app_routes = _app_routes()
    missing = sorted(
        (method, path)
        for method, path in app_routes
        if path not in _DOCS_PATHS
        and not path.startswith("/api/test-")
        and not is_oauth_infrastructure(path)
        and (method, path) not in ROUTE_CAPABILITIES
    )
    assert missing == []


def test_catalog_routes_all_exist_in_application():
    app_routes = _app_routes()
    stale = sorted(route for route in ROUTE_CAPABILITIES if route not in app_routes)
    assert stale == []


def test_catalog_has_no_duplicate_routes_and_complete_contract_fields():
    seen: set[tuple[str, str]] = set()
    for capability in CAPABILITIES:
        assert capability.routes, capability.capability_id
        assert capability.summary, capability.capability_id
        assert capability.minimal_input, capability.capability_id
        assert capability.output, capability.capability_id
        assert capability.side_effects, capability.capability_id
        assert capability.errors, capability.capability_id
        assert capability.transaction_owner, capability.capability_id
        assert capability.evidence, capability.capability_id
        assert capability.application_entry, capability.capability_id
        assert set(capability.scopes) <= ALL_SCOPES, capability.capability_id
        assert capability.resource_kind in {
            "project",
            "project_list",
            "account",
            "account_aggregate",
            "none",
        }, capability.capability_id
        for route in capability.routes:
            assert route not in seen, f"duplicate route {route}"
            seen.add(route)


def test_oauth_infrastructure_routes_are_outside_business_catalog():
    for prefix in OAUTH_INFRASTRUCTURE_PREFIXES:
        assert prefix.startswith("/")
    assert "/oauth/token" not in {route[1] for route in ROUTE_CAPABILITIES}
    assert "/api/oauth/connections" not in {route[1] for route in ROUTE_CAPABILITIES}


def test_catalog_evidence_files_and_application_entries_are_real():
    root = Path(__file__).resolve().parents[3]
    seen: set[str] = set()
    for capability in CAPABILITIES:
        assert capability.capability_id not in seen, capability.capability_id
        seen.add(capability.capability_id)
        evidence = root / capability.evidence
        assert evidence.is_file(), (
            capability.capability_id,
            capability.evidence,
        )
        entry = capability.application_entry
        if entry.startswith("backend."):
            module_name = entry.split("（", 1)[0]
            if ".public." in module_name:
                module_name = module_name.split(".public.", 1)[0] + ".public"
            importlib.import_module(module_name)
