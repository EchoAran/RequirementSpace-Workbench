"""Shared helpers for B03 R1 browser/MCP probes."""

from __future__ import annotations

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import secrets
import time
from urllib.parse import parse_qs, urlparse

import httpx


def wait_http(url: str, timeout: float = 40.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if httpx.get(url, trust_env=False, timeout=3.0).status_code in (200, 401):
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    raise RuntimeError(f"service did not start: {url}")


ALL_SCOPES = [
    "projects:read",
    "projects:manage",
    "requirements:read",
    "requirements:write",
    "generation:invoke",
    "collaboration:read",
    "collaboration:write",
    "versions:read",
    "versions:write",
    "knowledge:read",
    "knowledge:write",
    "diagnostics:read",
    "diagnostics:write",
    "exports:read",
    "project.create",
    "capabilities:invoke",
]


def issue_oauth_token(api: httpx.Client, base: str, client_id: str, redirect_uri: str) -> str:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": " ".join(ALL_SCOPES),
        "state": "b03-r1",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "resource": f"{base}/mcp",
    }
    decision = api.post(
        "/api/oauth/authorization-decision",
        json={**params, "decision": "approve", "grantedScopes": ALL_SCOPES, "projectAccessMode": "all", "projectIds": []},
    )
    assert decision.status_code == 200, decision.text
    code = parse_qs(urlparse(decision.json()["redirectTo"]).query)["code"][0]
    exchange = api.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
            "resource": f"{base}/mcp",
        },
    )
    assert exchange.status_code == 200, exchange.text
    return exchange.json()["access_token"]


def register_oauth_client(api: httpx.Client, redirect_uri: str) -> str:
    oauth = api.post(
        "/oauth/register",
        json={
            "client_name": "B03 R1 probe",
            "redirect_uris": [redirect_uri],
            "token_endpoint_auth_method": "none",
            "scope": " ".join(ALL_SCOPES),
        },
    )
    assert oauth.status_code == 201, oauth.text
    return oauth.json()["client_id"]


class MCPCaller:
    def __init__(self, base: str, token: str):
        self.base = base
        self.token = token
        self.executor = ThreadPoolExecutor(max_workers=1)

    def call(self, tool: str, arguments: dict | None = None) -> dict:
        import httpx2
        from mcp.client.client import Client
        from mcp.client.streamable_http import streamable_http_client

        async def _call():
            async with httpx2.AsyncClient(
                headers={"Authorization": f"Bearer {self.token}"},
                timeout=60.0,
                trust_env=False,
            ) as http:
                async with Client(streamable_http_client(f"{self.base}/mcp", http_client=http)) as client:
                    reply = await client.call_tool(tool, arguments or {})
                    payload = reply.structured_content or {}
                    texts = []
                    if not payload:
                        for content in reply.content:
                            text = getattr(content, "text", None)
                            if text:
                                texts.append(text)
                                try:
                                    payload = json.loads(text)
                                except json.JSONDecodeError:
                                    payload = {"text": text}
                                break
                    return {
                        "ok": not bool(reply.is_error) and bool(payload.get("ok", False)),
                        "is_error": bool(reply.is_error),
                        "error": payload.get("error"),
                        "body": payload,
                        "content_texts": texts,
                    }

        return self.executor.submit(lambda: asyncio.run(_call())).result(timeout=90.0)

    def list_tools(self) -> list[dict]:
        import httpx2
        from mcp.client.client import Client
        from mcp.client.streamable_http import streamable_http_client

        async def _list():
            async with httpx2.AsyncClient(
                headers={"Authorization": f"Bearer {self.token}"},
                timeout=60.0,
                trust_env=False,
            ) as http:
                async with Client(streamable_http_client(f"{self.base}/mcp", http_client=http)) as client:
                    result = await client.list_tools()
                    return [tool.model_dump(by_alias=True) for tool in result.tools]

        return self.executor.submit(lambda: asyncio.run(_list())).result(timeout=90.0)

    def close(self) -> None:
        self.executor.shutdown(wait=True)
