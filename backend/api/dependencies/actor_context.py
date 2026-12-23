import uuid

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import get_optional_user
from backend.api.dependencies.delegation import enforce_delegated_access
from backend.api.dependencies.operations import prepare_operation
from backend.api.dependencies.version_control import reject_commit_write
from backend.core.actor_context import ActorContext, _current_actor_context
from backend.database.database import get_session
from backend.database.model import UserModel


async def get_actor_context(
    request: Request = None,
    user: UserModel | None = Depends(get_optional_user),
    session: AsyncSession = Depends(get_session),
):
    """FastAPI dependency to resolve the ActorContext from request state and authenticated user."""
    request_id = None
    if request is not None:
        request_id = getattr(request.state, "request_id", None)
        if not request_id:
            request_id = request.headers.get("X-Request-ID")
            if not request_id:
                request_id = str(uuid.uuid4())
            request.state.request_id = request_id

    if user:
        actor = ActorContext.user(user_id=user.id, request_id=request_id)
    else:
        actor = ActorContext.system(request_id=request_id)

    if request is not None:
        await enforce_delegated_access(request)

    if request is not None and request.method not in {"GET", "HEAD", "OPTIONS"}:
        # 历史提交只读先于动作解析：指定 commit_id 的写入必须得到明确拒绝，
        # 不能被“分支只读/权限不足”等后续校验掩盖。
        await reject_commit_write(request)
        await prepare_operation(request, session, user.id if user else None)

    # Set the ContextVar for the duration of the request
    token = _current_actor_context.set(actor)
    try:
        yield actor
    finally:
        _current_actor_context.reset(token)
