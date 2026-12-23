"""委托授权 HTTP 入口：元数据、授权重定向、令牌、撤销、登记与连接管理。"""

from __future__ import annotations

from urllib.parse import urlencode

from authlib.oauth2.rfc6749.errors import OAuth2Error
from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import get_current_user
from backend.api.modules.auth_account.application import oauth_service
from backend.api.modules.auth_account.schemas.oauth import (
    AuthorizationDecisionRequest,
    AuthorizationDecisionResponse,
    AuthorizationRequestDetails,
    ConnectionListResponse,
)
from backend.database.database import get_session
from backend.database.model import UserModel

router = APIRouter(tags=["oauth"])
api_router = APIRouter(prefix="/api/oauth", tags=["oauth"])


def _oauth_error_response(error: OAuth2Error) -> JSONResponse:
    headers = {
        "Cache-Control": "no-store",
        "Pragma": "no-cache",
    }
    if error.error == "invalid_client":
        headers["WWW-Authenticate"] = 'Basic realm="oauth"'
    return JSONResponse(
        oauth_service.oauth_error_body(error),
        status_code=error.status_code or 400,
        headers=headers,
    )


def _token_headers() -> dict[str, str]:
    return {"Cache-Control": "no-store", "Pragma": "no-cache"}


def _browser_user(
    request: Request, user: UserModel = Depends(get_current_user)
) -> UserModel:
    if getattr(request.state, "delegation", None) is not None:
        raise HTTPException(status_code=403, detail="browser_session_required")
    return user


@router.get("/.well-known/oauth-authorization-server")
async def authorization_server_metadata():
    return JSONResponse(
        oauth_service.authorization_server_metadata(),
        headers={"Cache-Control": "public, max-age=60"},
    )


def _protected_resource_response(resource: str):
    metadata = oauth_service.protected_resource_metadata(resource)
    if metadata is None:
        raise HTTPException(status_code=404, detail="resource_not_registered")
    return JSONResponse(metadata, headers={"Cache-Control": "public, max-age=60"})


@router.get("/.well-known/oauth-protected-resource")
async def protected_resource_metadata_default():
    return _protected_resource_response(oauth_service.default_resource())


@router.get("/.well-known/oauth-protected-resource/{resource_path:path}")
async def protected_resource_metadata_by_path(resource_path: str):
    resource = oauth_service.protected_resource_for_metadata_path(resource_path)
    if resource is None:
        raise HTTPException(status_code=404, detail="resource_not_registered")
    return _protected_resource_response(resource)


@router.get("/oauth/authorize")
async def authorize(
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    params = {key: value for key, value in request.query_params.multi_items()}
    try:
        await oauth_service.validate_authorization_target(session, params)
    except OAuth2Error as error:
        return _oauth_error_response(error)
    try:
        await oauth_service.load_authorization_request(session, params)
    except OAuth2Error as error:
        redirect_uri = params["redirect_uri"]
        return RedirectResponse(
            oauth_service.authorization_error_redirect(params, error)
            or redirect_uri,
            status_code=302,
        )
    consent_url = f"{oauth_service.web_app_url()}/oauth/consent?{urlencode(params)}"
    return RedirectResponse(consent_url, status_code=302)


@router.post("/oauth/token")
async def token(
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    form = await request.form()
    values = {key: str(value) for key, value in form.multi_items()}
    try:
        result = await oauth_service.token_response(
            session, values, request.headers.get("authorization")
        )
    except OAuth2Error as error:
        return _oauth_error_response(error)
    return JSONResponse(result, headers=_token_headers())


@router.post("/oauth/revoke")
async def revoke(
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    form = await request.form()
    values = {key: str(value) for key, value in form.multi_items()}
    try:
        await oauth_service.revoke_token(
            session, values, request.headers.get("authorization")
        )
    except OAuth2Error as error:
        return _oauth_error_response(error)
    return Response(status_code=200, headers=_token_headers())


@router.post("/oauth/register")
async def register(
    payload: dict = Body(...),
    session: AsyncSession = Depends(get_session),
):
    try:
        result = await oauth_service.register_client(session, payload)
    except OAuth2Error as error:
        return _oauth_error_response(error)
    return JSONResponse(result, status_code=201, headers=_token_headers())


@api_router.get(
    "/authorization-request",
    response_model=AuthorizationRequestDetails,
)
async def authorization_request_details(
    client_id: str,
    redirect_uri: str,
    response_type: str = "code",
    scope: str | None = None,
    state: str | None = None,
    code_challenge: str = "",
    code_challenge_method: str = "S256",
    resource: str | None = None,
    user: UserModel = Depends(_browser_user),
    session: AsyncSession = Depends(get_session),
):
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": response_type,
        "scope": scope,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": code_challenge_method,
        "resource": resource,
    }
    try:
        return await oauth_service.authorization_request_details(
            session, user, {key: value for key, value in params.items() if value is not None}
        )
    except OAuth2Error as error:
        raise HTTPException(
            status_code=error.status_code or 400,
            detail=oauth_service.oauth_error_body(error),
        )


@api_router.post(
    "/authorization-decision",
    response_model=AuthorizationDecisionResponse,
)
async def authorization_decision(
    body: AuthorizationDecisionRequest,
    user: UserModel = Depends(_browser_user),
    session: AsyncSession = Depends(get_session),
):
    params = {
        "client_id": body.client_id,
        "redirect_uri": body.redirect_uri,
        "response_type": body.response_type,
        "scope": body.scope,
        "state": body.state,
        "code_challenge": body.code_challenge,
        "code_challenge_method": body.code_challenge_method,
        "resource": body.resource,
    }
    params = {key: value for key, value in params.items() if value is not None}
    try:
        if body.decision == "deny":
            return await oauth_service.deny_authorization(session, params)
        return await oauth_service.approve_authorization(
            session,
            user,
            params,
            granted_scopes=body.granted_scopes,
            project_access_mode=body.project_access_mode,
            project_ids=body.project_ids,
        )
    except OAuth2Error as error:
        raise HTTPException(
            status_code=error.status_code or 400,
            detail=oauth_service.oauth_error_body(error),
        )


@api_router.get("/connections", response_model=ConnectionListResponse)
async def list_connections(
    user: UserModel = Depends(_browser_user),
    session: AsyncSession = Depends(get_session),
):
    connections = await oauth_service.list_connections(session, user.id)
    return {"connections": connections, "revoke_url": "/api/oauth/connections"}


@api_router.delete("/connections/{connection_public_id}")
async def revoke_connection(
    connection_public_id: str,
    user: UserModel = Depends(_browser_user),
    session: AsyncSession = Depends(get_session),
):
    await oauth_service.revoke_connection(session, user.id, connection_public_id)
    return {"status": "revoked", "connectionId": connection_public_id}
