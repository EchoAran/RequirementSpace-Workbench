from __future__ import annotations

from sqlalchemy import delete, select

from backend.database.database import AsyncSessionLocal
from backend.database.model import GenerativeDraftModel


class GenerativeDraftStore:
    """Manages database storage and persistence for all generative drafts.

    Replaces standard in-memory dicts with a durable SQLite table.
    """

    SCOPE_RUN_KEY = "_scope_generation_run_id"

    @staticmethod
    async def save_draft(
        project_id: int | None,
        draft_id: str,
        draft_type: str,
        payload: dict,
        owner_user_id: int,
        session = None,
    ) -> None:
        """Saves or updates a draft in the database."""

        await session.execute(delete(GenerativeDraftModel).where(
                GenerativeDraftModel.draft_id == draft_id,
                GenerativeDraftModel.owner_user_id == owner_user_id,
            ))
        db_draft = GenerativeDraftModel(
            project_id=project_id,
            draft_id=draft_id,
            draft_type=draft_type,
            payload=payload,
            owner_user_id=owner_user_id,
        )
        session.add(db_draft)
        await session.flush()

    @staticmethod
    async def update_draft(
        project_id: int | None,
        draft_id: str,
        draft_type: str,
        payload: dict,
        owner_user_id: int,
        session,
        *,
        expected_run_id: str,
    ) -> bool:
        """Update an existing draft in place only when the run still owns it.

        Regeneration must not delete and re-insert a draft: the row is the
        target lifecycle proof that a discarded or adopted draft is gone.
        """
        stmt = select(GenerativeDraftModel).where(
            GenerativeDraftModel.draft_id == draft_id,
            GenerativeDraftModel.owner_user_id == owner_user_id,
        )
        if project_id is not None:
            stmt = stmt.where(GenerativeDraftModel.project_id == project_id)
        record = (
            await session.execute(
                stmt.with_for_update().execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        run_meta = dict(record.resolution_payload or {}) if record is not None else {}
        if record is None or run_meta.get(GenerativeDraftStore.SCOPE_RUN_KEY) != expected_run_id:
            return False
        record.draft_type = draft_type
        record.payload = payload
        run_meta.pop(GenerativeDraftStore.SCOPE_RUN_KEY, None)
        record.resolution_payload = run_meta or None
        await session.flush()
        return True

    @staticmethod
    async def bind_generation_run(
        draft_id: str,
        owner_user_id: int,
        project_id: int,
        run_id: str,
        session,
    ) -> bool:
        """Bind an existing draft to the currently executing regeneration run."""
        record = (
            await session.execute(
                select(GenerativeDraftModel)
                .where(
                    GenerativeDraftModel.draft_id == draft_id,
                    GenerativeDraftModel.owner_user_id == owner_user_id,
                    GenerativeDraftModel.project_id == project_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if record is None:
            return False
        meta = dict(record.resolution_payload or {})
        meta[GenerativeDraftStore.SCOPE_RUN_KEY] = run_id
        record.resolution_payload = meta
        await session.flush()
        return True

    @staticmethod
    async def clear_generation_run_if_owned(
        draft_id: str,
        run_id: str,
        session,
    ) -> None:
        """Clear only the run token owned by this callback."""
        record = (
            await session.execute(
                select(GenerativeDraftModel).where(
                    GenerativeDraftModel.draft_id == draft_id,
                )
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if record is None:
            return
        meta = dict(record.resolution_payload or {})
        if meta.get(GenerativeDraftStore.SCOPE_RUN_KEY) != run_id:
            return
        meta.pop(GenerativeDraftStore.SCOPE_RUN_KEY, None)
        record.resolution_payload = meta or None

    @staticmethod
    async def get_draft(draft_id: str, owner_user_id: int, session = None) -> dict:
        """Retrieves a draft from the database.

        Raises ValueError('draft_not_found') if not found.
        """

        result = await session.execute(select(GenerativeDraftModel).where(
                GenerativeDraftModel.draft_id == draft_id,
                GenerativeDraftModel.owner_user_id == owner_user_id,
            ))
        db_draft = result.scalar_one_or_none()
        if db_draft is None:
            raise ValueError("draft_not_found")
        return db_draft.payload

    @staticmethod
    async def get_record(draft_id: str, session) -> GenerativeDraftModel | None:
        """按草稿 id 读取记录；调用方负责后续的项目/角色授权判断。"""
        result = await session.execute(
            select(GenerativeDraftModel).where(
                GenerativeDraftModel.draft_id == draft_id
            )
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def delete_draft(draft_id: str, owner_user_id: int, session = None) -> None:
        """Deletes a draft from the database using an existing active session."""

        await session.execute(delete(GenerativeDraftModel).where(
                GenerativeDraftModel.draft_id == draft_id,
                GenerativeDraftModel.owner_user_id == owner_user_id,
            ))
        await session.flush()

    @staticmethod
    async def discard_draft(session, draft_id: str, owner_user_id: int) -> None:
        """Deletes a draft from the database using the provided session."""
        await GenerativeDraftStore.delete_draft(draft_id=draft_id, owner_user_id=owner_user_id, session=session)

    @staticmethod
    async def discard_draft_locally(draft_id: str, owner_user_id: int) -> None:
        """Deletes a draft asynchronously using a localized database session."""
        async with AsyncSessionLocal() as session:
            await session.execute(
                delete(GenerativeDraftModel).where(
                    GenerativeDraftModel.draft_id == draft_id,
                    GenerativeDraftModel.owner_user_id == owner_user_id,
                )
            )
            await session.commit()
