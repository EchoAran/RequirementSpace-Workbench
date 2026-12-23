from typing import Literal

from pydantic import Field

from backend.api.base_schema import CamelModel


class ScopeInfo(CamelModel):
    scope: str
    title: str
    description: str


class ProjectOption(CamelModel):
    project_id: str
    name: str


class AuthorizationRequestDetails(CamelModel):
    client_id: str
    client_name: str
    redirect_uri: str
    redirect_host: str
    requested_scopes: list[ScopeInfo]
    resource: str
    state: str | None = None
    issuer: str
    projects: list[ProjectOption]
    allow_project_creation: bool


class AuthorizationDecisionRequest(CamelModel):
    client_id: str
    redirect_uri: str
    response_type: str = "code"
    scope: str | None = None
    state: str | None = None
    code_challenge: str
    code_challenge_method: str = "S256"
    resource: str | None = None
    decision: Literal["approve", "deny"]
    granted_scopes: list[str] | None = None
    project_access_mode: Literal["all", "selected"] = "all"
    project_ids: list[str] = Field(default_factory=list)


class AuthorizationDecisionResponse(CamelModel):
    redirect_to: str
    connection_id: str | None = None
    scopes: list[str] = Field(default_factory=list)
    resource: str | None = None


class ConnectionScopeInfo(CamelModel):
    scope: str
    title: str
    description: str


class ConnectionResponse(CamelModel):
    id: str
    client_id: str
    client_name: str
    resource: str
    scopes: list[ConnectionScopeInfo]
    project_access_mode: str
    project_ids: list[str]
    created_at: str | None = None
    last_used_at: str | None = None


class ConnectionListResponse(CamelModel):
    connections: list[ConnectionResponse]
    revoke_url: str = "/api/oauth/connections"


class OAuthTokenResponse(CamelModel):
    access_token: str
    token_type: str = "Bearer"
    expires_in: int
    refresh_token: str | None = None
    scope: str = ""


class OAuthErrorResponse(CamelModel):
    error: str
    error_description: str | None = None
