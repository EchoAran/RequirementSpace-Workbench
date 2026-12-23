"""Same-process Streamable HTTP MCP assembly for B00."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager

from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from backend.api.modules.auth_account import public as auth_account_public
from backend.core.config import OAUTH_MCP_RESOURCE, PUBLIC_BASE_URL
from backend.mcp.auth import AccessTokenVerifier
from backend.mcp.manifest import TOOL_CAPABILITIES
from backend.mcp.tools import register_tools


def create_server() -> MCPServer:
    server = MCPServer(
        "requirement-space-workbench",
        title="RequirementSpace Workbench MCP",
        version="b01",
        instructions=(
            "Read and write project workspace access for RequirementSpace. "
            "Use stable project/branch/object refs and follow ReadRef values returned by tools."
        ),
        auth=AuthSettings(
            issuer_url=PUBLIC_BASE_URL,
            resource_server_url=OAUTH_MCP_RESOURCE,
            required_scopes=[],
            validate_token_resource=True,
            service_documentation_url=f"{PUBLIC_BASE_URL.rstrip('/')}/connections",
        ),
        token_verifier=AccessTokenVerifier(),
    )
    register_tools(server)
    return server


# Kept for discovery/contract tests that only inspect tool metadata.
server = create_server()


class MCPAppProxy:
    """Stable mount point whose session manager is recreated per app lifespan.

    MCP SDK session managers cannot be restarted after shutdown.  FastAPI's
    TestClient enters and exits the application lifespan for individual tests,
    so the mounted target is rebuilt at every startup while the URL stays /mcp.
    """

    def __init__(self) -> None:
        self._app: Starlette | None = None
        self._verifier = AccessTokenVerifier()

    async def _scope_error(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        missing: list[str],
    ) -> None:
        resource_metadata = auth_account_public.protected_resource_metadata_url(
            OAUTH_MCP_RESOURCE
        )
        challenge = (
            f'Bearer resource_metadata="{resource_metadata}", '
            'error="insufficient_scope", '
            f'scope="{" ".join(missing)}", '
            'error_description="insufficient_scope"'
        )
        response = JSONResponse(
            {
                "error": "insufficient_scope",
                "error_description": "Missing required scope",
                "required_scope": " ".join(missing),
            },
            status_code=403,
            headers={"WWW-Authenticate": challenge},
        )
        await response(scope, receive, send)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self._app is None:
            response = JSONResponse({"error": "mcp_not_started"}, status_code=503)
            await response(scope, receive, send)
            return
        if scope.get("type") == "http" and scope.get("method") == "POST":
            body = b""
            messages = []
            while True:
                message = await receive()
                messages.append(message)
                body += message.get("body", b"")
                if not message.get("more_body", False):
                    break
            replay_index = 0

            async def replay_receive():
                nonlocal replay_index
                if replay_index < len(messages):
                    message = messages[replay_index]
                    replay_index += 1
                    return message
                return await receive()

            headers = {
                key.decode("latin-1").lower(): value.decode("latin-1")
                for key, value in scope.get("headers", [])
            }
            authorization = headers.get("authorization", "")
            tool_name = None
            try:
                payload = json.loads(body.decode("utf-8"))
                if (
                    isinstance(payload, dict)
                    and payload.get("method") == "tools/call"
                    and isinstance(payload.get("params"), dict)
                ):
                    tool_name = payload["params"].get("name")
            except (UnicodeDecodeError, json.JSONDecodeError):
                pass
            if authorization.lower().startswith("bearer ") and tool_name:
                access = await self._verifier.verify_token(authorization[7:])
                entry = TOOL_CAPABILITIES.get(tool_name)
                if (
                    access is not None
                    and access.resource == OAUTH_MCP_RESOURCE
                    and entry is not None
                ):
                    scopes = set(access.scopes)
                    missing = sorted(
                        scope_name
                        for scope_name in entry["scopes"]
                        if scope_name not in scopes
                    )
                    if missing:
                        await self._scope_error(scope, replay_receive, send, missing)
                        return
            await self._app(scope, replay_receive, send)
            return
        await self._app(scope, receive, send)


mcp_app = MCPAppProxy()


@asynccontextmanager
async def mcp_lifespan():
    lifespan_app = server.streamable_http_app(
        streamable_http_path="/",
        json_response=False,
        stateless_http=False,
    )
    context = lifespan_app.router.lifespan_context(lifespan_app)
    await context.__aenter__()
    mcp_app._app = lifespan_app
    try:
        yield
    finally:
        mcp_app._app = None
        await context.__aexit__(None, None, None)


def mount_mcp(app) -> None:
    app.mount("/mcp", mcp_app)
