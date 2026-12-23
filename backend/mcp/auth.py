"""MCP OAuth token verification and principal reconstruction.

The MCP transport reuses the A08 token store and audience rules.  This module
contains no token issuance or revocation logic; it only verifies the bearer
token presented to the MCP endpoint and reconstructs the same Principal used by
the application layer.
"""

from __future__ import annotations

from dataclasses import dataclass

from authlib.oauth2.rfc6750.errors import InvalidTokenError
from mcp.server.auth.provider import AccessToken, TokenVerifier

from backend.api.modules.auth_account import public as auth_account_public
from backend.application.context import DelegationScope, Principal
from backend.application.errors import ApplicationError
from backend.database.database import AsyncSessionLocal


@dataclass(frozen=True)
class MCPPrincipalContext:
    principal: Principal
    access_token: AccessToken

    @property
    def user_id(self) -> int:
        return self.principal.user_id

    @property
    def scopes(self) -> frozenset[str]:
        return frozenset(self.access_token.scopes)


class AccessTokenVerifier(TokenVerifier):
    """Verify an A08 opaque token and expose its delegation as AccessToken claims."""

    async def verify_token(self, token: str) -> AccessToken | None:
        async with AsyncSessionLocal() as session:
            try:
                authentication = await auth_account_public.resolve_bearer_token(
                    session, token
                )
            except (ApplicationError, InvalidTokenError):
                return None
            delegation = authentication.delegation
            return AccessToken(
                token=token,
                client_id=delegation.client_id,
                scopes=sorted(delegation.scopes),
                expires_at=(
                    int(authentication.token.access_expires_at.timestamp())
                    if authentication.token.access_expires_at is not None
                    else None
                ),
                resource=authentication.token.resource,
                subject=str(authentication.user.id),
                claims={
                    "user_id": authentication.user.id,
                    "account_ref": f"account:{authentication.user.id}",
                    "connection_public_id": delegation.connection_public_id,
                    "connection_internal_id": authentication.connection.id,
                    "project_access_mode": delegation.project_access_mode,
                    "project_ids": sorted(delegation.project_ids),
                },
            )


def principal_from_access_token(token: AccessToken) -> MCPPrincipalContext:
    claims = token.claims or {}
    delegation = DelegationScope(
        connection_public_id=claims.get("connection_public_id", ""),
        client_id=token.client_id,
        resource=token.resource or "",
        scopes=frozenset(token.scopes),
        project_access_mode=claims.get("project_access_mode", "all"),
        project_ids=frozenset(claims.get("project_ids") or ()),
    )
    principal = Principal(
        user_id=int(claims.get("user_id") or token.subject or 0),
        delegation=delegation,
    )
    return MCPPrincipalContext(principal=principal, access_token=token)


def require_scope(context: MCPPrincipalContext, *scopes: str) -> None:
    missing = [scope for scope in scopes if scope not in context.scopes]
    if missing:
        raise MCPToolError(
            "insufficient_scope",
            403,
            "Missing required scope: " + ", ".join(missing),
        )


class MCPToolError(Exception):
    def __init__(self, code: str, status: int, message: str):
        super().__init__(message)
        self.code = code
        self.status = status
        self.message = message
