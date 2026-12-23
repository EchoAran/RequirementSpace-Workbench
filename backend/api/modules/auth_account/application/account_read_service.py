"""Read-only account context application entry."""

from __future__ import annotations

from dataclasses import dataclass

from backend.application.errors import ApplicationError
from backend.database.model import UserModel


@dataclass(frozen=True)
class AccountIdentity:
    user_id: int
    email: str
    is_active: bool
    preferred_locale: str | None = None


async def get_account_identity(session, user_id: int) -> AccountIdentity:
    user = await session.get(UserModel, user_id)
    if user is None:
        raise ApplicationError("authentication_required", 401)
    if not user.is_active:
        raise ApplicationError("account_disabled", 401)
    return AccountIdentity(
        user_id=user.id,
        email=user.email,
        is_active=True,
        preferred_locale=user.preferred_locale,
    )
