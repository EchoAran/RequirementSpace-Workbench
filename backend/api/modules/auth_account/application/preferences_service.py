from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.locale import is_valid_locale
from backend.database.model import UserModel


class UserPreferencesService:
    async def update_locale_for_user(
        self,
        session: AsyncSession,
        user_id: int,
        preferred_locale: str,
    ) -> str:
        from backend.application.errors import ApplicationError
        from backend.database.model import UserModel

        user = await session.get(UserModel, user_id)
        if user is None or not user.is_active:
            raise ApplicationError("authentication_required", 401)
        return await self.update_locale(
            user=user,
            preferred_locale=preferred_locale,
            session=session,
        )

    async def update_locale(
        self,
        user: UserModel,
        preferred_locale: str,
        session: AsyncSession,
    ) -> str:
        if not is_valid_locale(preferred_locale):
            raise ValueError("invalid_preferred_locale")
        user.preferred_locale = preferred_locale
        session.add(user)
        await session.flush()
        return preferred_locale
