from __future__ import annotations

import logging
import time
from collections.abc import AsyncGenerator

from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

try:
    from .model import Base
except ImportError:
    from model import Base


import os
import urllib.parse

from backend.application.errors import ApplicationError
from backend.core.config import DATABASE_URL as raw_db_url
from backend.core.logging import get_logger, log_event, sanitize_database_url, sanitize_message
from backend.core.logging.events import (
    DB_BOOTSTRAP_COMPLETED,
    DB_BOOTSTRAP_FAILED,
    DB_BOOTSTRAP_STARTED,
    DB_CONNECTION_URL_NORMALIZED,
    DB_INIT_COMPLETED,
    DB_INIT_FAILED,
    DB_INIT_STARTED,
    DB_STAMP_COMPLETED,
    DB_STAMP_FAILED,
    DB_STAMP_STARTED,
)

logger = get_logger("backend.database")


def _db_engine_name(db_url: str) -> str:
    if "sqlite" in db_url:
        return "sqlite"
    if db_url.startswith(("postgresql", "postgres")):
        return "postgresql"
    return "unknown"


def _sync_migration_url(db_url: str) -> str:
    if db_url.startswith("sqlite+aiosqlite://"):
        return db_url.replace("sqlite+aiosqlite://", "sqlite://")
    if db_url.startswith("postgresql+asyncpg://"):
        return db_url.replace("postgresql+asyncpg://", "postgresql://")
    if db_url.startswith("postgres://"):
        return db_url.replace("postgres://", "postgresql://")
    return db_url


def _log_db_event(
    level: int,
    event: str,
    message: str,
    **fields: object,
) -> None:
    log_event(logger, level, "db", event, message, **fields)

if raw_db_url.startswith("postgresql://") or raw_db_url.startswith("postgres://"):
    # Translate scheme to postgresql+asyncpg
    scheme = "postgresql+asyncpg"
    rest = raw_db_url.split("://", 1)[1]

    # Automatically strip '-pooler' from Neon connection strings to avoid transaction pooler errors on Alembic migrations
    if "-pooler" in rest:
        rest = rest.replace("-pooler", "")
        _log_db_event(
            logging.INFO,
            DB_CONNECTION_URL_NORMALIZED,
            "Database connection URL normalized for migration compatibility",
            db_engine="postgresql",
            database_url=sanitize_database_url(raw_db_url),
            normalization="strip_neon_pooler",
        )

    # Use dummy scheme http to let urlparse extract netloc correctly
    parsed = urllib.parse.urlparse(f"http://{rest}")

    # Strip 'sslmode' and 'channel_binding' as asyncpg does not support them and throws TypeError
    query_params = urllib.parse.parse_qs(parsed.query)
    query_params.pop("sslmode", None)
    query_params.pop("channel_binding", None)
    new_query = urllib.parse.urlencode(query_params, doseq=True)

    DATABASE_URL = f"{scheme}://{parsed.netloc}{parsed.path}"
    if new_query:
        DATABASE_URL += f"?{new_query}"

    engine: AsyncEngine = create_async_engine(
        DATABASE_URL,
        echo=False,
        future=True,
        pool_pre_ping=True,
        pool_recycle=300,
        connect_args={"ssl": True, "timeout": 5}
    )
else:
    DATABASE_URL = raw_db_url
    engine: AsyncEngine = create_async_engine(
        DATABASE_URL,
        echo=False,
        future=True,
        pool_pre_ping=True,
    )


@event.listens_for(Engine, "connect")
def enable_sqlite_foreign_keys(dbapi_connection, connection_record) -> None:
    # Only run SQLite PRAGMAs on real sqlite connections
    conn_module = type(dbapi_connection).__module__.lower()
    conn_class = type(dbapi_connection).__name__.lower()
    if "sqlite" in conn_module or "sqlite" in conn_class:
        try:
            dbapi_connection.isolation_level = None
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.close()
        except Exception:
            pass


@event.listens_for(Engine, "begin")
def begin_sqlite_transaction(connection) -> None:
    """SQLite 默认延迟 BEGIN；仅对本项目的 autocommit 连接显式开启事务。

    Alembic/测试自建引擎保留 SQLAlchemy 默认隔离级别，SQLAlchemy 会自行发出 BEGIN，
    此处不能重复发送，否则报 “cannot start a transaction within a transaction”。
    """
    if connection.dialect.name != "sqlite":
        return
    if getattr(connection.engine, "_explicit_sqlite_begin", False):
        return
    dbapi_connection = connection.connection.dbapi_connection
    if getattr(dbapi_connection, "isolation_level", "default") is None:
        connection.exec_driver_sql("BEGIN")


class ProtocolAsyncSession(AsyncSession):
    """请求级事务：在提交边界统一收尾修订、事件与幂等回执。

    ``commit()`` 是唯一的收尾点：先做幂等重放判定，再 flush 收集本次事务的模型变化，
    随后在同一事务内推进修订并写入活动事件与回执。需要回放完整响应体的幂等请求由 HTTP
    适配层在响应生成后完成最终提交；非 HTTP 调用方直接提交即可获得相同保证。
    """

    async def flush(self, objects=None) -> None:
        """写入竞争在 flush 阶段就映射为明确结果，而不是泄漏成 500。

        模型事实写入的第一步是取得修订所有权（`before_flush` 内的条件更新），
        并发失败方会以数据库锁错误的形式暴露；这里回滚并按当前修订映射为
        ``revision_conflict``（版本已推进）或 ``write_contention``（仍被占用）。
        """
        from backend.application.operations import (
            await_keyed_convergence,
            is_write_contention,
            resolve_write_contention,
        )

        try:
            await super().flush(objects)
        except OperationalError as error:
            operation = self.info.get("operation")
            if operation is None or not is_write_contention(error):
                raise
            await super().rollback()
            contention = await resolve_write_contention(self, operation)
            await await_keyed_convergence(self, operation)
            raise contention from error

    async def commit(self) -> None:
        operation = self.info.get("operation")
        if operation is None or not operation.mutable:
            await super().commit()
            return
        if operation.committed:
            # 已收尾的事务再次 commit 只是普通提交；有新的写入（长任务阶段提交）
            # 时继续走协议，保证每个阶段各自推进一次活动。
            sync_session = self.sync_session
            needs_receipt = (
                operation.idempotency_key is not None and operation.receipt_id is None
            )
            if not needs_receipt and not (
                sync_session.new
                or sync_session.deleted
                or sync_session.dirty
                or operation._pending is not None
            ):
                await super().commit()
                return

        from backend.application.operations import (
            OperationReplay,
            await_keyed_convergence,
            canonicalize_operation_scope,
            complete_operation_transaction,
            conflict_from_replay,
            finalize_operation,
            find_receipt,
        )

        try:
            # 先写后读：SQLite/WAL 下以写入开启事务，避免先读快照后写入触发 BUSY_SNAPSHOT。
            await self.flush()
            await canonicalize_operation_scope(self, operation)
            receipt = await find_receipt(self, operation)
            if receipt is not None:
                # 回滚会让 ORM 实例过期，必须先在异步上下文内取出回执快照。
                snapshot = (
                    receipt.request_hash,
                    receipt.response_status,
                    receipt.response_media_type,
                    receipt.response_body,
                    receipt.model_revision,
                    receipt.activity_cursor,
                )
                await self.rollback()
                if snapshot[0] != operation.request_hash:
                    raise conflict_from_replay(operation.operation_id)
                raise OperationReplay(
                    status_code=snapshot[1],
                    media_type=snapshot[2],
                    body=snapshot[3],
                    model_revision=snapshot[4],
                    activity_cursor=snapshot[5],
                )

            await self.run_sync(
                lambda sync_session: finalize_operation(sync_session, operation)
            )
            if operation.defer_commit:
                return
            await super().commit()
        except IntegrityError:
            # 同键并发写入由回执唯一约束收敛：失败方回滚后返回已成功方的原结果。
            await self.rollback()
            receipt = await find_receipt(self, operation)
            if receipt is None:
                raise
            snapshot = (
                receipt.request_hash,
                receipt.response_status,
                receipt.response_media_type,
                receipt.response_body,
                receipt.model_revision,
                receipt.activity_cursor,
            )
            if snapshot[0] != operation.request_hash:
                raise conflict_from_replay(operation.operation_id) from None
            raise OperationReplay(
                status_code=snapshot[1],
                media_type=snapshot[2],
                body=snapshot[3],
                model_revision=snapshot[4],
                activity_cursor=snapshot[5],
            ) from None
        except ApplicationError as error:
            if error.code != "revision_conflict" or operation.idempotency_key is None:
                raise
            # 同键并发的另一方可能已在窗口内成功：优先返回其原始结果。
            await self.rollback()
            await await_keyed_convergence(self, operation)
            raise

        complete_operation_transaction(operation)
        operation.committed = True


AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    autoflush=False,
    expire_on_commit=False,
    class_=ProtocolAsyncSession,
)


def run_stamp_head() -> None:
    """Stamp Alembic to head to mark schema as up to date after metadata create_all."""
    from pathlib import Path

    from alembic.config import Config

    from alembic import command

    started = time.perf_counter()
    _log_db_event(
        logging.INFO,
        DB_STAMP_STARTED,
        "Database Alembic stamp started",
        alembic_target="head",
    )
    base_dir = Path(__file__).resolve().parents[2]
    db_url = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///./requirement_space.db").strip("'\" ")
    if "-pooler" in db_url:
        db_url = db_url.replace("-pooler", "")

    if "?" in db_url:
        import urllib.parse
        base_part, query_part = db_url.split("?", 1)
        params = urllib.parse.parse_qs(query_part)
        params.pop("sslmode", None)
        params.pop("channel_binding", None)
        new_query = urllib.parse.urlencode(params, doseq=True)
        db_url = f"{base_part}?{new_query}" if new_query else base_part

    alembic_ini_path = base_dir / "alembic.ini"
    alembic_cfg = Config(str(alembic_ini_path))
    alembic_cfg.set_main_option("script_location", str(base_dir / "alembic"))

    alembic_url = _sync_migration_url(db_url)

    alembic_cfg.set_main_option("sqlalchemy.url", alembic_url)

    try:
        command.stamp(alembic_cfg, "head")
    except Exception as e:
        _log_db_event(
            logging.ERROR,
            DB_STAMP_FAILED,
            "Database Alembic stamp failed",
            db_engine=_db_engine_name(db_url),
            database_url=sanitize_database_url(db_url),
            alembic_target="head",
            duration_ms=int((time.perf_counter() - started) * 1000),
            error_type=type(e).__name__,
            error_message=sanitize_message(str(e)),
        )
        raise e
    else:
        _log_db_event(
            logging.INFO,
            DB_STAMP_COMPLETED,
            "Database Alembic stamp completed",
            db_engine=_db_engine_name(db_url),
            alembic_target="head",
            duration_ms=int((time.perf_counter() - started) * 1000),
        )


async def bootstrap_db() -> None:
    """Bootstrap database schema directly from metadata."""
    started = time.perf_counter()
    _log_db_event(
        logging.INFO,
        DB_BOOTSTRAP_STARTED,
        "Database bootstrap started",
        db_engine=_db_engine_name(DATABASE_URL),
    )
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        # Stamp Alembic to head to mark database as migrated (makes future runs idempotent)
        import asyncio
        await asyncio.to_thread(run_stamp_head)
    except Exception as exc:
        _log_db_event(
            logging.ERROR,
            DB_BOOTSTRAP_FAILED,
            "Database bootstrap failed",
            db_engine=_db_engine_name(DATABASE_URL),
            duration_ms=int((time.perf_counter() - started) * 1000),
            error_type=type(exc).__name__,
            error_message=sanitize_message(str(exc)),
        )
        raise
    else:
        _log_db_event(
            logging.INFO,
            DB_BOOTSTRAP_COMPLETED,
            "Database bootstrap completed",
            db_engine=_db_engine_name(DATABASE_URL),
            duration_ms=int((time.perf_counter() - started) * 1000),
        )


async def _inspect_existing_schema() -> dict[str, set[str]]:
    try:
        async with engine.connect() as conn:
            def inspect_db(sync_conn):
                from sqlalchemy import inspect
                inspector = inspect(sync_conn)
                return {
                    table_name: {
                        column["name"]
                        for column in inspector.get_columns(table_name)
                    }
                    for table_name in inspector.get_table_names()
                    if table_name != "alembic_version"
                }
            return await conn.run_sync(inspect_db)
    except Exception as e:
        _log_db_event(
            logging.WARNING,
            DB_INIT_FAILED,
            "Database initialization table inspection failed",
            db_engine=_db_engine_name(DATABASE_URL),
            error_type=type(e).__name__,
            error_message=sanitize_message(str(e)),
        )
        raise


def _validate_current_schema(schema: dict[str, set[str]]) -> None:
    expected_schema = {
        table.name: {column.name for column in table.columns}
        for table in Base.metadata.sorted_tables
    }
    actual_tables = set(schema)
    expected_tables = set(expected_schema)
    missing_tables = sorted(expected_tables - actual_tables)
    unexpected_tables = sorted(actual_tables - expected_tables)
    column_mismatches = {
        table_name: {
            "missing": sorted(expected_schema[table_name] - schema[table_name]),
            "unexpected": sorted(schema[table_name] - expected_schema[table_name]),
        }
        for table_name in sorted(expected_tables & actual_tables)
        if schema[table_name] != expected_schema[table_name]
    }
    if missing_tables or unexpected_tables or column_mismatches:
        _log_db_event(
            logging.ERROR,
            DB_INIT_FAILED,
            "Database initialization rejected a non-current schema",
            db_engine=_db_engine_name(DATABASE_URL),
            table_count=len(schema),
            missing_tables=missing_tables,
            unexpected_tables=unexpected_tables,
            column_mismatch_tables=sorted(column_mismatches),
            error_type="SchemaMismatchError",
        )
        raise ValueError(
            "CRITICAL DATABASE ERROR: The configured database does not match the current clean schema. "
            f"Missing tables: {missing_tables}; unexpected tables: {unexpected_tables}; "
            f"column mismatch tables: {sorted(column_mismatches)}. "
            "Configure an empty database and restart the application. Existing data is not migrated or repaired."
        )


async def init_db() -> None:
    """Bootstrap an empty database or validate an existing current schema."""
    started = time.perf_counter()
    _log_db_event(
        logging.INFO,
        DB_INIT_STARTED,
        "Database initialization started",
        db_engine=_db_engine_name(DATABASE_URL),
    )
    schema = await _inspect_existing_schema()
    if not schema:
        await bootstrap_db()
    else:
        _validate_current_schema(schema)

    _log_db_event(
        logging.INFO,
        DB_INIT_COMPLETED,
        "Database initialization completed",
        db_engine=_db_engine_name(DATABASE_URL),
        table_count=len(schema),
        duration_ms=int((time.perf_counter() - started) * 1000),
    )


async def drop_db() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


async def close_session_safely(session: AsyncSession) -> None:
    """在请求取消时仍完成连接归还。

    AnyIO 的取消会立即打断 ``await session.close()``，导致连接在池的终止阶段
    再次被取消并留下未归还告警。清理阶段使用 shield，保证 rollback/reset 完成。
    """
    import anyio

    with anyio.CancelScope(shield=True):
        await session.close()


async def _request_session(factory) -> AsyncGenerator[AsyncSession, None]:
    session = factory()
    keep_open = False
    try:
        yield session
        keep_open = session.info.get("operation") is not None
        if not keep_open and session.in_transaction():
            await session.commit()
    except BaseException:
        # 写请求的会话由 OperationCommitMiddleware 在回滚/提交后关闭；读请求直接
        # close（close 自身回滚），避免 rollback 与 close 并发造成
        # IllegalStateChangeError。取消同样走这里。
        keep_open = session.info.get("operation") is not None
        if not keep_open:
            await close_session_safely(session)
            keep_open = True
        raise
    finally:
        if not keep_open:
            await close_session_safely(session)


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """请求会话：读请求由依赖提交/关闭；写请求由提交边界收尾。

    业务写请求在响应发出前由 ``OperationCommitMiddleware`` 提交或回滚并关闭会话，
    依赖不抢先 rollback/close；读请求没有操作上下文，在本依赖内提交并关闭。取消或
    失败时同样不在 rollback 进行中调用 close。
    """
    async for session in _request_session(AsyncSessionLocal):
        yield session


if __name__ == "__main__":
    import asyncio

    asyncio.run(init_db())
