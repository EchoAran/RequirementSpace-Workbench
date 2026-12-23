"""委托 scope 与资源限制的 HTTP 执行点。

Cookie 会话是账号本人的完整入口，不经过本模块；Bearer 委托只在其连接已授予的
scope 与项目限制内执行，并与 owning module 的成员/角色/分支规则取交集。
"""

from __future__ import annotations

from fastapi import HTTPException, Request

from backend.api.capability_catalog import (
    capability_for_route,
    is_oauth_infrastructure,
)
from backend.api.dependencies.auth import bearer_challenge
from backend.application.delegation import account_aggregate_allowed

_DOCS_PATHS = frozenset({"/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"})


def _forbidden(
    request: Request,
    code: str,
    *,
    scope: str | None = None,
    description: str | None = None,
) -> HTTPException:
    return HTTPException(
        status_code=403,
        detail={"code": code},
        headers={
            "WWW-Authenticate": bearer_challenge(
                request.url.path,
                error="insufficient_scope",
                scope=scope,
                description=description,
            )
        },
    )


async def enforce_delegated_access(request: Request) -> None:
    delegation = getattr(request.state, "delegation", None)
    if delegation is None:
        return

    path = request.url.path
    if path in _DOCS_PATHS or is_oauth_infrastructure(path):
        return

    route = request.scope.get("route")
    route_path = getattr(route, "path", None)
    if route_path is None:
        return

    capability = capability_for_route(request.method, route_path)
    if capability is None:
        if path.startswith("/api/"):
            raise _forbidden(
                request,
                "delegated_capability_not_registered",
                description="capability_not_registered",
            )
        return

    if not capability.oauth_allowed:
        raise _forbidden(
            request, "delegated_scope_forbidden", description="web_session_required"
        )

    missing = sorted(capability.scopes - delegation.scopes)
    if missing:
        raise _forbidden(
            request,
            "insufficient_scope",
            scope=" ".join(missing),
            description="insufficient_scope",
        )

    project_public_id = request.path_params.get("project_id")
    if (
        capability.resource_kind == "project"
        and project_public_id is not None
        and not delegation.allows_project(str(project_public_id))
    ):
        raise _forbidden(
            request, "project_not_authorized", description="project_not_authorized"
        )

    if (
        capability.resource_kind == "account_aggregate"
        and not account_aggregate_allowed(delegation)
    ):
        raise _forbidden(
            request,
            "account_scope_restricted",
            description="account_scope_restricted",
        )
