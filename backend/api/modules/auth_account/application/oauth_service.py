"""委托授权服务：授权码 + PKCE、令牌、刷新、撤销、连接与资源 audience。

协议形态遵循 OAuth 2.1 / RFC 6749 / RFC 6750 / RFC 7009 / RFC 7591 / RFC 7636 /
RFC 8414 / RFC 8707 / RFC 9207 / RFC 9728 以及 MCP 2026-07-28 的授权要求。密码学
原语由 Authlib 提供（PKCE S256 校验、参数拼装、随机令牌生成），本模块只负责业务
身份、连接、scope、项目限制和持久化；不另建用户或项目副本。
"""

from __future__ import annotations

import base64
import binascii
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import unquote, urlparse

from authlib.common.security import generate_token
from authlib.common.urls import add_params_to_uri
from authlib.oauth2.rfc6749.errors import (
    AccessDeniedError,
    InvalidClientError,
    InvalidGrantError,
    InvalidRequestError,
    InvalidScopeError,
    OAuth2Error,
    UnauthorizedClientError,
    UnsupportedGrantTypeError,
    UnsupportedResponseTypeError,
)
from authlib.oauth2.rfc6750.errors import InvalidTokenError
from authlib.oauth2.rfc7591.errors import (
    InvalidClientMetadataError,
    InvalidRedirectURIError,
)
from authlib.oauth2.rfc7636.challenge import (
    CODE_CHALLENGE_PATTERN,
    CODE_VERIFIER_PATTERN,
    compare_s256_code_challenge,
)
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.context import DelegationScope
from backend.application.delegation import (
    ALL_SCOPES,
    PROTECTED_RESOURCE_SCOPES,
    SCOPE_BY_ID,
    ensure_supported_scopes,
    normalize_scope,
    parse_scope,
)
from backend.application.errors import ApplicationError
from backend.core import config as core_config
from backend.core.security import hash_password, hash_session_token, verify_password
from backend.database.model import (
    OAuthAuthorizationCodeModel,
    OAuthClientModel,
    OAuthConnectionModel,
    OAuthTokenModel,
    ProjectMemberModel,
    ProjectMemberStatus,
    ProjectModel,
    UserModel,
    beijing_now,
)

DEFAULT_SCOPE = "projects:read requirements:read versions:read collaboration:read"
AUTHORIZATION_CODE_TTL_SECONDS = 300
AUTHORIZATION_CODE_LENGTH = 48
ACCESS_TOKEN_LENGTH = 48
REFRESH_TOKEN_LENGTH = 48
CLIENT_SECRET_LENGTH = 48
MAX_STATE_LENGTH = 2048
MAX_REDIRECT_URIS = 10
LOCAL_REDIRECT_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
SUPPORTED_GRANT_TYPES = ("authorization_code", "refresh_token")
SUPPORTED_RESPONSE_TYPES = ("code",)
SUPPORTED_AUTH_METHODS = ("none", "client_secret_basic", "client_secret_post")


class InvalidTargetError(OAuth2Error):
    """RFC 8707：token 请求的 resource 与授权时绑定的 audience 不一致。"""

    error = "invalid_target"
    status_code = 400


@dataclass(frozen=True)
class ProtectedResource:
    resource: str
    name: str
    scopes: tuple[str, ...]


_EXTRA_RESOURCES: dict[str, ProtectedResource] = {}


def _config_resources() -> dict[str, ProtectedResource]:
    return {
        core_config.OAUTH_API_RESOURCE: ProtectedResource(
            core_config.OAUTH_API_RESOURCE,
            "RequirementSpace Workbench API",
            PROTECTED_RESOURCE_SCOPES,
        ),
        core_config.OAUTH_MCP_RESOURCE: ProtectedResource(
            core_config.OAUTH_MCP_RESOURCE,
            "RequirementSpace Workbench MCP",
            PROTECTED_RESOURCE_SCOPES,
        ),
    }


def register_protected_resource(
    resource: str, name: str, scopes: tuple[str, ...] | None = None
) -> None:
    """资源服务器登记自己的 canonical resource；B00 装配 MCP 时调用。

    只登记 audience 与展示名，不登记令牌、密钥或第二套授权逻辑。
    """
    normalized = resource.strip().rstrip("/")
    if not normalized.startswith(("http://", "https://")):
        raise ValueError("resource must be an absolute http(s) URI")
    selected = tuple(scopes) if scopes is not None else PROTECTED_RESOURCE_SCOPES
    ensure_supported_scopes(list(selected))
    _EXTRA_RESOURCES[normalized] = ProtectedResource(normalized, name, selected)


def protected_resources() -> dict[str, ProtectedResource]:
    return {**_config_resources(), **_EXTRA_RESOURCES}


def issuer() -> str:
    return core_config.PUBLIC_BASE_URL


def web_app_url() -> str:
    return core_config.PUBLIC_WEB_URL


def default_resource() -> str:
    return core_config.OAUTH_API_RESOURCE


def resource_metadata_path(resource: str) -> str:
    parsed = urlparse(resource)
    path = parsed.path.rstrip("/")
    return f"/.well-known/oauth-protected-resource{path}"


def protected_resource_metadata_url(resource: str) -> str:
    return f"{issuer()}{resource_metadata_path(resource)}"


def resource_for_path(path: str) -> str | None:
    """按受保护入口解析请求应匹配的 audience。

    实际业务 API 固定挂载在 ``/api``；canonical API audience 可以由部署配置成
    不同 URI（例如反向代理路径），所以 ``/api`` 必须显式绑定到配置的 API
    resource，而不能依赖 audience URI 的 path 恰好等于请求 path。
    """
    if path == "/api" or path.startswith("/api/"):
        return core_config.OAUTH_API_RESOURCE
    if path == "/mcp" or path.startswith("/mcp/"):
        return core_config.OAUTH_MCP_RESOURCE
    for resource in protected_resources():
        parsed = urlparse(resource)
        prefix = parsed.path.rstrip("/")
        if prefix and (path == prefix or path.startswith(prefix + "/")):
            return resource
    return None


def authorization_server_metadata() -> dict:
    base = issuer()
    return {
        "issuer": base,
        "authorization_endpoint": f"{base}/oauth/authorize",
        "token_endpoint": f"{base}/oauth/token",
        "registration_endpoint": f"{base}/oauth/register",
        "revocation_endpoint": f"{base}/oauth/revoke",
        "scopes_supported": [scope.scope for scope in SCOPE_BY_ID.values()],
        "response_types_supported": list(SUPPORTED_RESPONSE_TYPES),
        "response_modes_supported": ["query"],
        "grant_types_supported": list(SUPPORTED_GRANT_TYPES),
        "token_endpoint_auth_methods_supported": list(SUPPORTED_AUTH_METHODS),
        "revocation_endpoint_auth_methods_supported": list(SUPPORTED_AUTH_METHODS),
        "code_challenge_methods_supported": ["S256"],
        "authorization_response_iss_parameter_supported": True,
        "client_id_metadata_document_supported": False,
        "service_documentation": f"{web_app_url()}/connections",
    }


def protected_resource_metadata(resource: str) -> dict | None:
    definition = protected_resources().get(resource.rstrip("/"))
    if definition is None:
        return None
    return {
        "resource": definition.resource,
        "authorization_servers": [issuer()],
        "scopes_supported": list(definition.scopes),
        "bearer_methods_supported": ["header"],
        "resource_name": definition.name,
        "resource_documentation": f"{web_app_url()}/connections",
    }


def protected_resource_for_metadata_path(resource_path: str) -> str | None:
    """按 well-known 后缀匹配已登记资源，允许资源 origin 与 issuer 不同。"""
    target = "/" + resource_path.strip("/")
    for resource in protected_resources():
        if urlparse(resource).path.rstrip("/") == target:
            return resource
    return None


@dataclass(frozen=True)
class AuthorizationRequest:
    client: OAuthClientModel
    client_id: str
    redirect_uri: str
    scopes: tuple[str, ...]
    resource: str
    state: str | None
    code_challenge: str
    code_challenge_method: str


@dataclass(frozen=True)
class BearerAuthentication:
    user: UserModel
    token: OAuthTokenModel
    connection: OAuthConnectionModel
    delegation: DelegationScope


def _now() -> datetime:
    return beijing_now()


def _hash(value: str) -> str:
    return hash_session_token(value)


def client_allows_grant(client: OAuthClientModel, grant_type: str) -> bool:
    return grant_type in set(client.grant_types_json or [])


def _ensure_client_grant(client: OAuthClientModel, grant_type: str) -> None:
    if not client_allows_grant(client, grant_type):
        raise UnauthorizedClientError(
            f"Client is not registered for grant_type={grant_type}"
        )


def _as_naive(value: datetime) -> datetime:
    return value.replace(tzinfo=None) if value.tzinfo is not None else value


def _not_after(value: datetime, now: datetime) -> bool:
    return _as_naive(value) <= _as_naive(now)


def _code_ttl_seconds() -> int:
    return int(core_config.OAUTH_AUTHORIZATION_CODE_TTL_SECONDS)


def _access_ttl_seconds() -> int:
    return int(core_config.OAUTH_ACCESS_TOKEN_TTL_SECONDS)


def _refresh_ttl_seconds() -> int:
    return int(core_config.OAUTH_REFRESH_TOKEN_TTL_SECONDS)


def _normalize_resource(value: str | None) -> str:
    if not value:
        return default_resource()
    resource = value.strip().rstrip("/")
    if resource not in protected_resources():
        raise InvalidTargetError("Unknown or unregistered resource")
    return resource


def _validate_redirect_uri_shape(uri: str) -> None:
    parsed = urlparse(uri)
    if parsed.fragment or parsed.username or parsed.password:
        raise InvalidRedirectURIError("redirect URI must not contain fragment or credentials")
    if parsed.scheme not in ("https", "http"):
        raise InvalidRedirectURIError("redirect URI must use https (or http for loopback)")
    if parsed.scheme == "http" and parsed.hostname not in LOCAL_REDIRECT_HOSTS:
        raise InvalidRedirectURIError("http redirect URI is only allowed for loopback hosts")
    if not parsed.netloc:
        raise InvalidRedirectURIError("redirect URI must be absolute")


async def _load_client(session: AsyncSession, client_id: str | None) -> OAuthClientModel:
    if not client_id:
        raise InvalidClientError("Missing client_id")
    client = await session.scalar(
        select(OAuthClientModel).where(OAuthClientModel.client_id == client_id)
    )
    if client is None:
        raise InvalidClientError("Unknown client")
    return client


def _parse_basic_authorization(header: str | None) -> tuple[str, str] | None:
    if not header:
        return None
    scheme, _, encoded = header.partition(" ")
    if scheme.lower() != "basic" or not encoded:
        return None
    try:
        decoded = base64.b64decode(encoded.strip(), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError) as error:
        raise InvalidClientError("Malformed client credentials") from error
    if ":" not in decoded:
        raise InvalidClientError("Malformed client credentials")
    client_id, client_secret = decoded.split(":", 1)
    return unquote(client_id), unquote(client_secret)


async def _authenticate_client(
    session: AsyncSession,
    form: dict[str, str],
    authorization_header: str | None,
) -> OAuthClientModel:
    basic = _parse_basic_authorization(authorization_header)
    if basic is not None:
        client_id, client_secret = basic
        method = "client_secret_basic"
    else:
        client_id = (form.get("client_id") or "").strip()
        client_secret = form.get("client_secret") or ""
        method = "client_secret_post" if client_secret else "none"
    client = await _load_client(session, client_id)
    if client.token_endpoint_auth_method != method:
        raise InvalidClientError("Client authentication method mismatch")
    if method == "none":
        if client_secret:
            raise InvalidClientError("Public client must not send a client secret")
        return client
    if not client.client_secret_hash or not verify_password(
        client_secret, client.client_secret_hash
    ):
        raise InvalidClientError("Invalid client credentials")
    return client


def _parse_scope(value: str | None, client: OAuthClientModel) -> tuple[str, ...]:
    requested = parse_scope(value) if value else []
    if not requested:
        requested = parse_scope(client.scope) or parse_scope(DEFAULT_SCOPE)
    try:
        ensure_supported_scopes(requested)
    except ValueError as error:
        raise InvalidScopeError(str(error)) from error
    allowed = set(parse_scope(client.scope))
    if not set(requested) <= allowed:
        raise InvalidScopeError("Requested scope exceeds registered client scope")
    return tuple(requested)


async def validate_authorization_target(
    session: AsyncSession, params: dict[str, str]
) -> tuple[OAuthClientModel, str]:
    """只校验 client 与 redirect_uri；通过后才能把协议错误重定向回客户端。"""
    client = await _load_client(session, params.get("client_id"))
    redirect_uri = (params.get("redirect_uri") or "").strip()
    if not redirect_uri:
        raise InvalidRequestError("Missing redirect_uri")
    if redirect_uri not in (client.redirect_uris_json or []):
        raise InvalidRequestError("redirect_uri is not registered for this client")
    return client, redirect_uri


async def load_authorization_request(
    session: AsyncSession, params: dict[str, str]
) -> AuthorizationRequest:
    client, redirect_uri = await validate_authorization_target(session, params)
    _ensure_client_grant(client, "authorization_code")
    response_type = params.get("response_type")
    if response_type != "code":
        raise UnsupportedResponseTypeError("Only response_type=code is supported")
    state = params.get("state")
    if state is not None and len(state) > MAX_STATE_LENGTH:
        raise InvalidRequestError("state is too long")
    scopes = _parse_scope(params.get("scope"), client)
    resource = _normalize_resource(params.get("resource"))
    code_challenge = (params.get("code_challenge") or "").strip()
    method = (params.get("code_challenge_method") or "").strip()
    if not code_challenge:
        raise InvalidRequestError("code_challenge is required")
    if CODE_CHALLENGE_PATTERN.match(code_challenge) is None:
        raise InvalidRequestError("Invalid code_challenge")
    if method != "S256":
        raise InvalidRequestError("Only code_challenge_method=S256 is supported")
    return AuthorizationRequest(
        client=client,
        client_id=client.client_id,
        redirect_uri=redirect_uri,
        scopes=scopes,
        resource=resource,
        state=state,
        code_challenge=code_challenge,
        code_challenge_method=method,
    )


def _error_redirect(
    redirect_uri: str,
    error: OAuth2Error,
    state: str | None,
) -> str:
    params: list[tuple[str, str]] = [("error", error.error)]
    description = getattr(error, "description", None)
    if description:
        params.append(("error_description", description))
    if state:
        params.append(("state", state))
    params.append(("iss", issuer()))
    return add_params_to_uri(redirect_uri, params)


def authorization_error_redirect(params: dict[str, str], error: OAuth2Error) -> str | None:
    """已登记 client + redirect_uri 时按 OAuth 规范重定向错误；否则返回 None。"""
    try:
        parsed = urlparse(params.get("redirect_uri") or "")
        if not parsed.scheme:
            return None
        return _error_redirect(params["redirect_uri"], error, params.get("state"))
    except KeyError:
        return None


async def _resolve_project_restriction(
    session: AsyncSession,
    user_id: int,
    project_access_mode: str,
    project_ids: list[str],
) -> tuple[str, list[str]]:
    if project_access_mode not in ("all", "selected"):
        raise ApplicationError("invalid_project_access_mode", 422)
    if project_access_mode == "all":
        return "all", []
    requested = [str(value).strip() for value in project_ids if str(value).strip()]
    if len(requested) != len(set(requested)):
        raise ApplicationError("duplicate_project_scope", 422)
    if not requested:
        return "selected", []
    rows = (
        await session.execute(
            select(ProjectModel.public_id)
            .join(ProjectMemberModel, ProjectMemberModel.project_id == ProjectModel.id)
            .where(
                ProjectModel.public_id.in_(requested),
                ProjectMemberModel.user_id == user_id,
                ProjectMemberModel.status == ProjectMemberStatus.ACTIVE.value,
            )
        )
    ).scalars().all()
    allowed = set(rows)
    missing = [project_id for project_id in requested if project_id not in allowed]
    if missing:
        raise ApplicationError(
            "invalid_project_scope",
            422,
            detail={"code": "invalid_project_scope", "projects": missing},
        )
    return "selected", requested


async def approve_authorization(
    session: AsyncSession,
    user: UserModel,
    params: dict[str, str],
    *,
    granted_scopes: list[str] | None,
    project_access_mode: str,
    project_ids: list[str],
) -> dict:
    request = await load_authorization_request(session, params)
    scopes = tuple(granted_scopes) if granted_scopes is not None else request.scopes
    try:
        ensure_supported_scopes(list(scopes))
    except ValueError as error:
        raise ApplicationError(
            "unsupported_scope",
            422,
            detail={"code": "unsupported_scope"},
        ) from error
    if not set(scopes) <= set(request.scopes):
        raise ApplicationError("scope_exceeds_request", 422)
    normalized_scope = normalize_scope(scopes)
    mode, selected_projects = await _resolve_project_restriction(
        session, user.id, project_access_mode, project_ids
    )
    now = _now()
    connection = OAuthConnectionModel(
        public_id="conn_" + secrets.token_hex(16),
        user_id=user.id,
        client_id=request.client_id,
        client_name=request.client.client_name,
        resource=request.resource,
        scopes_json=parse_scope(normalized_scope),
        project_access_mode=mode,
        project_ids_json=selected_projects,
        last_used_at=now,
    )
    session.add(connection)
    await session.flush()

    code = generate_token(AUTHORIZATION_CODE_LENGTH)
    session.add(
        OAuthAuthorizationCodeModel(
            code_hash=_hash(code),
            client_id=request.client_id,
            user_id=user.id,
            connection_id=connection.id,
            redirect_uri=request.redirect_uri,
            scope=normalized_scope,
            resource=request.resource,
            code_challenge=request.code_challenge,
            code_challenge_method=request.code_challenge_method,
            expires_at=now + timedelta(seconds=_code_ttl_seconds()),
        )
    )
    await session.commit()

    redirect = add_params_to_uri(
        request.redirect_uri,
        [
            ("code", code),
            *([("state", request.state)] if request.state else []),
            ("iss", issuer()),
        ],
    )
    return {
        "redirectTo": redirect,
        "connectionId": connection.public_id,
        "scopes": parse_scope(normalized_scope),
        "resource": request.resource,
    }


async def deny_authorization(
    session: AsyncSession, params: dict[str, str]
) -> dict:
    request = await load_authorization_request(session, params)
    error = AccessDeniedError("The resource owner denied the request")
    return {"redirectTo": _error_redirect(request.redirect_uri, error, request.state)}


async def _issue_tokens(
    session: AsyncSession,
    *,
    connection: OAuthConnectionModel,
    scope: str,
    resource: str,
    include_refresh_token: bool,
) -> dict:
    now = _now()
    access_token = generate_token(ACCESS_TOKEN_LENGTH)
    refresh_token = generate_token(REFRESH_TOKEN_LENGTH) if include_refresh_token else None
    access_ttl = _access_ttl_seconds()
    refresh_ttl = _refresh_ttl_seconds()
    session.add(
        OAuthTokenModel(
            connection_id=connection.id,
            user_id=connection.user_id,
            client_id=connection.client_id,
            access_token_hash=_hash(access_token),
            refresh_token_hash=_hash(refresh_token) if refresh_token else None,
            scope=scope,
            resource=resource,
            access_expires_at=now + timedelta(seconds=access_ttl),
            refresh_expires_at=(
                now + timedelta(seconds=refresh_ttl) if refresh_token else None
            ),
        )
    )
    connection.last_used_at = now
    response = {
        "access_token": access_token,
        "token_type": "Bearer",
        "expires_in": access_ttl,
        "scope": scope,
    }
    if refresh_token is not None:
        response["refresh_token"] = refresh_token
    return response


async def token_response(
    session: AsyncSession,
    form: dict[str, str],
    authorization_header: str | None,
) -> dict:
    grant_type = form.get("grant_type")
    client = await _authenticate_client(session, form, authorization_header)
    if grant_type not in SUPPORTED_GRANT_TYPES:
        raise UnsupportedGrantTypeError("Unsupported grant_type")
    _ensure_client_grant(client, grant_type)
    if grant_type == "authorization_code":
        return await _exchange_authorization_code(session, client, form)
    return await _exchange_refresh_token(session, client, form)


async def _exchange_authorization_code(
    session: AsyncSession,
    client: OAuthClientModel,
    form: dict[str, str],
) -> dict:
    code_value = (form.get("code") or "").strip()
    if not code_value:
        raise InvalidRequestError("Missing code")
    code = await session.scalar(
        select(OAuthAuthorizationCodeModel).where(
            OAuthAuthorizationCodeModel.code_hash == _hash(code_value)
        )
    )
    if code is None or code.client_id != client.client_id:
        raise InvalidGrantError("Invalid authorization code")
    now = _now()
    if code.used_at is not None:
        raise InvalidGrantError("Authorization code already used")
    if _not_after(code.expires_at, now):
        raise InvalidGrantError("Authorization code expired")
    if (form.get("redirect_uri") or "") != code.redirect_uri:
        raise InvalidGrantError("redirect_uri does not match")
    connection = await session.get(OAuthConnectionModel, code.connection_id)
    if connection is None or connection.revoked_at is not None:
        raise InvalidGrantError("Authorization grant revoked")
    user = await session.get(UserModel, code.user_id)
    if user is None or not user.is_active:
        raise InvalidGrantError("Authorization grant subject is disabled")
    verifier = form.get("code_verifier") or ""
    if not verifier:
        raise InvalidRequestError("Missing code_verifier")
    if CODE_VERIFIER_PATTERN.match(verifier) is None:
        raise InvalidGrantError("Invalid code_verifier")
    if not compare_s256_code_challenge(verifier, code.code_challenge):
        raise InvalidGrantError("Code challenge failed")
    requested_resource = _normalize_resource(form.get("resource")) if form.get("resource") else code.resource
    if requested_resource != code.resource:
        raise InvalidTargetError("resource does not match the authorization request")

    # 先完成全部只读校验，再结束读事务；下一事务的第一条语句是条件写入，
    # 避免 SQLite 读快照升级写锁产生 BUSY_SNAPSHOT，也让并发换码只有一个成功。
    code_id = int(code.id)
    connection_id = int(code.connection_id)
    user_id = int(code.user_id)
    scope_value = code.scope
    resource = code.resource
    include_refresh = client_allows_grant(client, "refresh_token")
    await session.commit()

    consumed = await session.execute(
        update(OAuthAuthorizationCodeModel)
        .where(
            OAuthAuthorizationCodeModel.id == code_id,
            OAuthAuthorizationCodeModel.used_at.is_(None),
        )
        .values(used_at=now)
    )
    if consumed.rowcount != 1:
        raise InvalidGrantError("Authorization code already used")
    # 在签发事务内复查当前账号与连接；失败会回滚上面的 code 消费。
    connection = await session.get(OAuthConnectionModel, connection_id)
    if connection is None or connection.revoked_at is not None:
        raise InvalidGrantError("Authorization grant revoked")
    user = await session.get(UserModel, user_id)
    if user is None or not user.is_active:
        raise InvalidGrantError("Authorization grant subject is disabled")
    token = await _issue_tokens(
        session,
        connection=connection,
        scope=scope_value,
        resource=resource,
        include_refresh_token=include_refresh,
    )
    await session.commit()
    return token


async def _revoke_refresh_family(
    session: AsyncSession, connection_id: int, now: datetime
) -> None:
    """重放已轮换 refresh 时撤销同一连接的全部令牌（RFC 9700 §4.14.2）。"""
    await session.execute(
        update(OAuthTokenModel)
        .where(OAuthTokenModel.connection_id == connection_id)
        .values(access_revoked_at=now, refresh_revoked_at=now)
    )
    await session.commit()


async def _exchange_refresh_token(
    session: AsyncSession,
    client: OAuthClientModel,
    form: dict[str, str],
) -> dict:
    refresh_value = (form.get("refresh_token") or "").strip()
    if not refresh_value:
        raise InvalidRequestError("Missing refresh_token")
    token = await session.scalar(
        select(OAuthTokenModel).where(
            OAuthTokenModel.refresh_token_hash == _hash(refresh_value)
        )
    )
    if token is None or token.client_id != client.client_id:
        raise InvalidGrantError("Invalid refresh token")
    now = _now()
    if token.refresh_rotated_at is not None:
        # 已轮换令牌被再次使用：撤销整个令牌家族，当前 refresh 也不可继续换发。
        await _revoke_refresh_family(session, int(token.connection_id), now)
        raise InvalidGrantError("Refresh token reuse detected")
    if token.refresh_revoked_at is not None:
        raise InvalidGrantError("Refresh token revoked")
    if token.refresh_expires_at is None or _not_after(token.refresh_expires_at, now):
        raise InvalidGrantError("Refresh token expired")
    connection = await session.get(OAuthConnectionModel, token.connection_id)
    if connection is None or connection.revoked_at is not None:
        raise InvalidGrantError("Authorization grant revoked")
    user = await session.get(UserModel, token.user_id)
    if user is None or not user.is_active:
        raise InvalidGrantError("Authorization grant subject is disabled")
    requested_resource = _normalize_resource(form.get("resource")) if form.get("resource") else token.resource
    if requested_resource != token.resource:
        raise InvalidTargetError("resource does not match the issued token")
    requested_scopes = parse_scope(form.get("scope"))
    if requested_scopes:
        try:
            ensure_supported_scopes(requested_scopes)
        except ValueError as error:
            raise InvalidScopeError(str(error)) from error
        if not set(requested_scopes) <= set(parse_scope(token.scope)):
            raise InvalidScopeError("Requested scope exceeds the issued token")
        scope = normalize_scope(requested_scopes)
    else:
        scope = token.scope

    # 与换码相同：先结束只读事务，再以条件写入作为新事务的第一条语句。
    token_id = int(token.id)
    connection_id = int(token.connection_id)
    user_id = int(token.user_id)
    resource = token.resource
    await session.commit()

    rotated = await session.execute(
        update(OAuthTokenModel)
        .where(
            OAuthTokenModel.id == token_id,
            OAuthTokenModel.refresh_revoked_at.is_(None),
            OAuthTokenModel.refresh_rotated_at.is_(None),
        )
        .values(refresh_rotated_at=now)
    )
    if rotated.rowcount != 1:
        current = await session.get(OAuthTokenModel, token_id)
        if current is not None and current.refresh_rotated_at is not None:
            await _revoke_refresh_family(session, connection_id, now)
        raise InvalidGrantError("Refresh token already rotated")
    # 在签发事务内复查当前账号与连接；失败会回滚上面的轮换。
    connection = await session.get(OAuthConnectionModel, connection_id)
    if connection is None or connection.revoked_at is not None:
        raise InvalidGrantError("Authorization grant revoked")
    user = await session.get(UserModel, user_id)
    if user is None or not user.is_active:
        raise InvalidGrantError("Authorization grant subject is disabled")
    new_token = await _issue_tokens(
        session,
        connection=connection,
        scope=scope,
        resource=resource,
        include_refresh_token=True,
    )
    await session.commit()
    return new_token


async def revoke_token(
    session: AsyncSession,
    form: dict[str, str],
    authorization_header: str | None,
) -> None:
    client = await _authenticate_client(session, form, authorization_header)
    raw_token = (form.get("token") or "").strip()
    if not raw_token:
        return
    token_hash = _hash(raw_token)
    now = _now()
    access = await session.scalar(
        select(OAuthTokenModel).where(
            OAuthTokenModel.access_token_hash == token_hash,
            OAuthTokenModel.client_id == client.client_id,
        )
    )
    if access is not None:
        access.access_revoked_at = now
        await session.commit()
        return
    refresh = await session.scalar(
        select(OAuthTokenModel).where(
            OAuthTokenModel.refresh_token_hash == token_hash,
            OAuthTokenModel.client_id == client.client_id,
        )
    )
    if refresh is None:
        return
    connection = await session.get(OAuthConnectionModel, refresh.connection_id)
    if connection is None:
        return
    connection.revoked_at = now
    rows = (
        await session.execute(
            select(OAuthTokenModel).where(
                OAuthTokenModel.connection_id == connection.id
            )
        )
    ).scalars().all()
    for row in rows:
        row.access_revoked_at = row.access_revoked_at or now
        row.refresh_revoked_at = row.refresh_revoked_at or now
    await session.commit()


def _registration_metadata(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise InvalidClientMetadataError("Body must be a JSON object")
    client_name = payload.get("client_name", "MCP client")
    if not isinstance(client_name, str) or not client_name.strip():
        raise InvalidClientMetadataError("client_name must be a non-empty string")
    if len(client_name) > 200:
        raise InvalidClientMetadataError("client_name is too long")
    redirect_uris = payload.get("redirect_uris")
    if not isinstance(redirect_uris, list) or not redirect_uris:
        raise InvalidRedirectURIError("redirect_uris is required")
    if len(redirect_uris) > MAX_REDIRECT_URIS:
        raise InvalidRedirectURIError("Too many redirect_uris")
    normalized_uris: list[str] = []
    for uri in redirect_uris:
        if not isinstance(uri, str) or not uri.strip():
            raise InvalidRedirectURIError("redirect_uris must contain absolute URIs")
        _validate_redirect_uri_shape(uri.strip())
        normalized_uris.append(uri.strip())
    if len(normalized_uris) != len(set(normalized_uris)):
        raise InvalidRedirectURIError("Duplicate redirect_uris")
    grant_types = payload.get("grant_types", list(SUPPORTED_GRANT_TYPES))
    if not isinstance(grant_types, list) or not set(grant_types) <= set(SUPPORTED_GRANT_TYPES):
        raise InvalidClientMetadataError("Unsupported grant_types")
    if "authorization_code" not in grant_types:
        raise InvalidClientMetadataError("authorization_code grant is required")
    response_types = payload.get("response_types", list(SUPPORTED_RESPONSE_TYPES))
    if not isinstance(response_types, list) or response_types != ["code"]:
        raise InvalidClientMetadataError("Only response_types=['code'] is supported")
    auth_method = payload.get("token_endpoint_auth_method", "none")
    if auth_method not in SUPPORTED_AUTH_METHODS:
        raise InvalidClientMetadataError("Unsupported token_endpoint_auth_method")
    scope_value = payload.get("scope")
    if scope_value is None:
        scopes = list(ALL_SCOPES)
    else:
        scopes = parse_scope(scope_value) if isinstance(scope_value, str) else None
        if scopes is None:
            raise InvalidClientMetadataError("scope must be a space-delimited string")
        try:
            ensure_supported_scopes(scopes)
        except ValueError as error:
            raise InvalidClientMetadataError(str(error)) from error
    return {
        "client_name": client_name.strip(),
        "redirect_uris": normalized_uris,
        "grant_types": list(grant_types),
        "response_types": ["code"],
        "token_endpoint_auth_method": auth_method,
        "scopes": scopes,
    }


async def register_client(session: AsyncSession, payload: dict) -> dict:
    metadata = _registration_metadata(payload)
    client_id = "rs_" + generate_token(32)
    client_secret = None
    client_secret_hash = None
    if metadata["token_endpoint_auth_method"] != "none":
        client_secret = generate_token(CLIENT_SECRET_LENGTH)
        client_secret_hash = hash_password(client_secret)
    scope_value = normalize_scope(metadata["scopes"])
    client = OAuthClientModel(
        client_id=client_id,
        client_name=metadata["client_name"],
        redirect_uris_json=metadata["redirect_uris"],
        grant_types_json=metadata["grant_types"],
        scope=scope_value,
        token_endpoint_auth_method=metadata["token_endpoint_auth_method"],
        client_secret_hash=client_secret_hash,
    )
    session.add(client)
    await session.commit()
    response = {
        "client_id": client_id,
        "client_name": metadata["client_name"],
        "redirect_uris": metadata["redirect_uris"],
        "grant_types": metadata["grant_types"],
        "response_types": ["code"],
        "token_endpoint_auth_method": metadata["token_endpoint_auth_method"],
        "scope": scope_value,
        "client_id_issued_at": int(time.time()),
        "client_secret_expires_at": 0,
    }
    if client_secret is not None:
        response["client_secret"] = client_secret
    return response


async def resolve_bearer_token(
    session: AsyncSession, raw_token: str
) -> BearerAuthentication:
    token = await session.scalar(
        select(OAuthTokenModel).where(
            OAuthTokenModel.access_token_hash == _hash(raw_token)
        )
    )
    if token is None:
        raise InvalidTokenError("Unknown access token")
    now = _now()
    if token.access_revoked_at is not None or _not_after(token.access_expires_at, now):
        raise InvalidTokenError("Access token expired or revoked")
    connection = await session.get(OAuthConnectionModel, token.connection_id)
    if connection is None or connection.revoked_at is not None:
        raise InvalidTokenError("Authorization connection revoked")
    user = await session.get(UserModel, token.user_id)
    if user is None:
        raise InvalidTokenError("Unknown token subject")
    if not user.is_active:
        raise ApplicationError("account_disabled", 401)
    delegation = DelegationScope(
        connection_public_id=connection.public_id,
        client_id=connection.client_id,
        resource=token.resource,
        scopes=frozenset(parse_scope(token.scope)),
        project_access_mode=connection.project_access_mode,
        project_ids=frozenset(connection.project_ids_json or []),
    )
    return BearerAuthentication(
        user=user, token=token, connection=connection, delegation=delegation
    )


def _connection_payload(connection: OAuthConnectionModel) -> dict:
    return {
        "id": connection.public_id,
        "clientId": connection.client_id,
        "clientName": connection.client_name,
        "resource": connection.resource,
        "scopes": [
            {
                "scope": scope,
                "title": SCOPE_BY_ID[scope].title,
                "description": SCOPE_BY_ID[scope].description,
            }
            for scope in (connection.scopes_json or [])
            if scope in SCOPE_BY_ID
        ],
        "projectAccessMode": connection.project_access_mode,
        "projectIds": list(connection.project_ids_json or []),
        "createdAt": connection.created_at.isoformat() if connection.created_at else None,
        "lastUsedAt": connection.last_used_at.isoformat() if connection.last_used_at else None,
    }


async def list_connections(session: AsyncSession, user_id: int) -> list[dict]:
    rows = (
        await session.execute(
            select(OAuthConnectionModel)
            .where(
                OAuthConnectionModel.user_id == user_id,
                OAuthConnectionModel.revoked_at.is_(None),
            )
            .order_by(OAuthConnectionModel.created_at.desc())
        )
    ).scalars().all()
    return [_connection_payload(row) for row in rows]


async def revoke_connection(
    session: AsyncSession, user_id: int, public_id: str
) -> None:
    connection = await session.scalar(
        select(OAuthConnectionModel).where(
            OAuthConnectionModel.public_id == public_id,
            OAuthConnectionModel.user_id == user_id,
        )
    )
    if connection is None:
        raise ApplicationError("connection_not_found", 404)
    now = _now()
    connection.revoked_at = now
    rows = (
        await session.execute(
            select(OAuthTokenModel).where(
                OAuthTokenModel.connection_id == connection.id
            )
        )
    ).scalars().all()
    for row in rows:
        row.access_revoked_at = row.access_revoked_at or now
        row.refresh_revoked_at = row.refresh_revoked_at or now
    await session.commit()


async def authorization_request_details(
    session: AsyncSession, user: UserModel, params: dict[str, str]
) -> dict:
    request = await load_authorization_request(session, params)
    projects = (
        await session.execute(
            select(ProjectModel.public_id, ProjectModel.name)
            .join(ProjectMemberModel, ProjectMemberModel.project_id == ProjectModel.id)
            .where(
                ProjectMemberModel.user_id == user.id,
                ProjectMemberModel.status == ProjectMemberStatus.ACTIVE.value,
            )
            .order_by(ProjectModel.name)
        )
    ).all()
    return {
        "clientId": request.client_id,
        "clientName": request.client.client_name,
        "redirectUri": request.redirect_uri,
        "redirectHost": urlparse(request.redirect_uri).netloc,
        "requestedScopes": [
            {
                "scope": scope,
                "title": SCOPE_BY_ID[scope].title,
                "description": SCOPE_BY_ID[scope].description,
            }
            for scope in request.scopes
        ],
        "resource": request.resource,
        "state": request.state,
        "issuer": issuer(),
        "projects": [
            {"projectId": project_id, "name": name} for project_id, name in projects
        ],
        "allowProjectCreation": "project.create" in request.scopes,
    }


def oauth_error_body(error: OAuth2Error) -> dict:
    body = {"error": error.error}
    description = getattr(error, "description", None)
    if description:
        body["error_description"] = description
    return body

