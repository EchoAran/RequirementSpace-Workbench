"""A08 委托授权用例共用真实 HTTP 辅助。"""

from __future__ import annotations

import base64
import hashlib
import secrets
from urllib.parse import parse_qs, urlparse

from backend.core import config as core_config
from backend.tests.project_lifecycle.helpers import DEFAULT_PASSWORD, register

REDIRECT_URI = "http://127.0.0.1:8765/callback"
API_RESOURCE = core_config.OAUTH_API_RESOURCE
MCP_RESOURCE = core_config.OAUTH_MCP_RESOURCE


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .decode("ascii")
        .rstrip("=")
    )
    return verifier, challenge


async def register_oauth_client(
    client,
    *,
    name: str = "A08 MCP client",
    redirect_uri: str = REDIRECT_URI,
    scope: str | None = None,
    auth_method: str = "none",
    grant_types: list[str] | None = None,
) -> dict:
    payload = {
        "client_name": name,
        "redirect_uris": [redirect_uri],
        "token_endpoint_auth_method": auth_method,
    }
    if scope is not None:
        payload["scope"] = scope
    if grant_types is not None:
        payload["grant_types"] = grant_types
    response = await client.post("/oauth/register", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def authorization_params(
    *,
    client_id: str,
    challenge: str,
    scope: str,
    redirect_uri: str = REDIRECT_URI,
    state: str = "a08-state",
    resource: str | None = API_RESOURCE,
    method: str = "S256",
) -> dict:
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": scope,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": method,
    }
    if resource is not None:
        params["resource"] = resource
    return params


async def approve_authorization(
    browser_client,
    params: dict,
    *,
    granted_scopes: list[str] | None = None,
    project_access_mode: str = "all",
    project_ids: list[str] | None = None,
) -> dict:
    response = await browser_client.post(
        "/api/oauth/authorization-decision",
        json={
            **params,
            "decision": "approve",
            "grantedScopes": granted_scopes,
            "projectAccessMode": project_access_mode,
            "projectIds": project_ids or [],
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def parse_redirect(redirect_to: str) -> dict:
    query = parse_qs(urlparse(redirect_to).query)
    return {key: values[0] for key, values in query.items()}


async def issue_token(
    browser_client,
    *,
    scopes: list[str],
    project_access_mode: str = "all",
    project_ids: list[str] | None = None,
    resource: str | None = API_RESOURCE,
    client: dict | None = None,
    redirect_uri: str = REDIRECT_URI,
) -> dict:
    if client is None:
        client = await register_oauth_client(
            browser_client, scope=" ".join(scopes)
        )
    verifier, challenge = pkce_pair()
    params = authorization_params(
        client_id=client["client_id"],
        challenge=challenge,
        scope=" ".join(scopes),
        redirect_uri=redirect_uri,
        resource=resource,
    )
    decision = await approve_authorization(
        browser_client,
        params,
        granted_scopes=scopes,
        project_access_mode=project_access_mode,
        project_ids=project_ids,
    )
    redirect = parse_redirect(decision["redirectTo"])
    token_response = await browser_client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "client_id": client["client_id"],
            "code": redirect["code"],
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
            **({"resource": resource} if resource else {}),
        },
    )
    assert token_response.status_code == 200, token_response.text
    body = token_response.json()
    body["connectionId"] = decision["connectionId"]
    body["clientId"] = client["client_id"]
    body["headers"] = {
        "Authorization": f"Bearer {body['access_token']}",
    }
    return body


async def exchange_code(
    client,
    *,
    client_id: str,
    code: str,
    verifier: str,
    redirect_uri: str = REDIRECT_URI,
    resource: str | None = API_RESOURCE,
    client_secret: str | None = None,
):
    data = {
        "grant_type": "authorization_code",
        "client_id": client_id,
        "code": code,
        "redirect_uri": redirect_uri,
        "code_verifier": verifier,
    }
    if resource:
        data["resource"] = resource
    if client_secret:
        data["client_secret"] = client_secret
    return await client.post("/oauth/token", data=data)


async def refresh_token(client, *, client_id: str, refresh: str):
    return await client.post(
        "/oauth/token",
        data={
            "grant_type": "refresh_token",
            "client_id": client_id,
            "refresh_token": refresh,
        },
    )


async def revoke_token(
    client,
    *,
    client_id: str,
    token: str,
    hint: str | None = None,
    client_secret: str | None = None,
):
    data = {"token": token, "client_id": client_id}
    if hint:
        data["token_type_hint"] = hint
    if client_secret:
        data["client_secret"] = client_secret
    return await client.post("/oauth/revoke", data=data)


async def register_user(client, email: str) -> int:
    return await register(client, email)


DEFAULT_TEST_PASSWORD = DEFAULT_PASSWORD
