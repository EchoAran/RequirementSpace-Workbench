import logging

from authlib.oauth2.rfc6750.errors import InvalidTokenError
from fastapi import Cookie, Depends, Header, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.api.modules.auth_account import public as auth_account_public
from backend.application.errors import ApplicationError
from backend.core.logging import get_logger, log_event
from backend.core.logging.events import AUTH_PERMISSION_DENIED
from backend.core.security import hash_session_token
from backend.database.database import get_session
from backend.database.model import AuthSessionModel, UserModel, UserRole, beijing_now

logger = get_logger(__name__)


def bearer_challenge(
    path: str,
    *,
    scope: str | None = None,
    error: str | None = None,
    description: str | None = None,
) -> str:
    resource = auth_account_public.resource_for_path(path) or auth_account_public.default_resource()
    parts = [f'resource_metadata="{auth_account_public.protected_resource_metadata_url(resource)}"']
    if error:
        parts.append(f'error="{error}"')
    if description:
        parts.append(f'error_description="{description}"')
    if scope:
        parts.append(f'scope="{scope}"')
    return "Bearer " + ", ".join(parts)


async def _bearer_user(request: Request, raw_token: str, session: AsyncSession) -> UserModel:
    try:
        authentication = await auth_account_public.resolve_bearer_token(session, raw_token)
    except ApplicationError as error:
        if error.detail == "account_disabled":
            raise HTTPException(
                status_code=401,
                detail="account_disabled",
                headers={
                    "WWW-Authenticate": bearer_challenge(
                        request.url.path,
                        error="invalid_token",
                        description="account_disabled",
                    )
                },
            ) from error
        raise HTTPException(
            status_code=error.status_code,
            detail=error.detail,
            headers={
                "WWW-Authenticate": bearer_challenge(
                    request.url.path, error="invalid_token"
                )
            },
        ) from error
    except InvalidTokenError as error:
        raise HTTPException(
            status_code=401,
            detail="invalid_token",
            headers={
                "WWW-Authenticate": bearer_challenge(
                    request.url.path,
                    error="invalid_token",
                    description="invalid_token",
                )
            },
        ) from error

    expected_resource = auth_account_public.resource_for_path(request.url.path)
    if expected_resource is not None and authentication.token.resource != expected_resource:
        raise HTTPException(
            status_code=401,
            detail="invalid_token",
            headers={
                "WWW-Authenticate": bearer_challenge(
                    request.url.path,
                    error="invalid_token",
                    description="audience_mismatch",
                )
            },
        )

    request.state.delegation = authentication.delegation
    request.state.oauth_connection_id = authentication.connection.id
    request.state.oauth_access_token = raw_token
    session.info["delegated_connection_id"] = authentication.connection.id
    session.info["delegation_scope"] = authentication.delegation
    return authentication.user


async def get_optional_user(
    request: Request,
    auth_session: str | None = Cookie(default=None),
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session)
) -> UserModel | None:
    if authorization:
        scheme, _, raw_token = authorization.partition(" ")
        if scheme.lower() != "bearer":
            # 其他 Authorization scheme（如 OAuth 客户端 Basic 认证）不由浏览器会话
            # 解析器处理；它们只属于相应协议端点，不能降级为 Bearer 身份。
            authorization = None
        elif not raw_token.strip():
            raise HTTPException(
                status_code=401,
                detail="invalid_token",
                headers={
                    "WWW-Authenticate": bearer_challenge(
                        request.url.path, error="invalid_token"
                    )
                },
            )
        else:
            return await _bearer_user(request, raw_token.strip(), session)

    if not auth_session:
        return None

    token_hash = hash_session_token(auth_session)
    query = (
        select(AuthSessionModel)
        .where(
            AuthSessionModel.session_token_hash == token_hash,
            AuthSessionModel.revoked_at == None,
            AuthSessionModel.expires_at > beijing_now()
        )
        .options(selectinload(AuthSessionModel.user))
    )
    res = await session.execute(query)
    db_session = res.scalar()
    if db_session is None:
        return None

    return db_session.user


async def get_current_user(
    request: Request,
    user: UserModel | None = Depends(get_optional_user)
) -> UserModel:
    if user is None:
        raise HTTPException(
            status_code=401,
            detail="authentication_required",
            headers={
                "WWW-Authenticate": bearer_challenge(
                    request.url.path, error="invalid_token"
                )
            },
        )
    if not user.is_active:
        raise HTTPException(status_code=401, detail="account_disabled")
    return user


async def require_admin(
    user: UserModel = Depends(get_current_user)
) -> UserModel:
    if user.role != UserRole.ADMIN.value:
        log_event(
            logger,
            logging.WARNING,
            "auth",
            AUTH_PERMISSION_DENIED,
            "Auth permission denied",
            user_id=user.id,
            required_role=UserRole.ADMIN.value,
            actual_role=user.role,
        )
        raise HTTPException(status_code=403, detail="forbidden")
    return user
