from logging.config import fileConfig

from sqlalchemy import engine_from_config
from sqlalchemy import pool

from alembic import context

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

import os
db_url = os.getenv("DATABASE_URL")
if db_url:
    db_url = db_url.strip("'\" ")
    if "-pooler" in db_url:
        db_url = db_url.replace("-pooler", "")
        
    # Strip 'sslmode' and 'channel_binding' query parameters as psycopg2 does not support them
    if "?" in db_url:
        import urllib.parse
        base_part, query_part = db_url.split("?", 1)
        params = urllib.parse.parse_qs(query_part)
        params.pop("sslmode", None)
        params.pop("channel_binding", None)
        new_query = urllib.parse.urlencode(params, doseq=True)
        db_url = f"{base_part}?{new_query}" if new_query else base_part
        
    if db_url.startswith("sqlite+aiosqlite://"):
        sync_url = db_url.replace("sqlite+aiosqlite://", "sqlite://")
    elif db_url.startswith("postgresql+asyncpg://"):
        sync_url = db_url.replace("postgresql+asyncpg://", "postgresql://")
    elif db_url.startswith("postgresql://"):
        sync_url = db_url
    elif db_url.startswith("postgres://"):
        sync_url = db_url.replace("postgres://", "postgresql://")
    else:
        sync_url = db_url
    config.set_main_option("sqlalchemy.url", sync_url)

# Interpret the config file for Python logging.
# 禁用 disable_existing_loggers：默认 True 会把未在 alembic.ini 配置的 logger 置为 disabled，
# 导致同进程内后续测试的 caplog 捕获失效（例如审计日志测试在迁移测试后组合运行失败）。
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# add your model's MetaData object here
# for 'autogenerate' support
from backend.database.model import Base
target_metadata = Base.metadata

# other values from the config, defined by the needs of env.py,
# can be acquired:
# my_important_option = config.get_main_option("my_important_option")
# ... etc.


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.

    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode.

    In this scenario we need to create an Engine
    and associate a connection with the context.

    """
    url = config.get_main_option("sqlalchemy.url")
    connect_args = {}
    if url and ("postgresql" in url or "postgres" in url):
        connect_args = {"connect_timeout": 5}

    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        connect_args=connect_args,
    )
    # 迁移引擎自行发出 BEGIN；标记后跳过 backend.database.database 的全局 begin 监听，
    # 避免同一事务重复 BEGIN。
    connectable._explicit_sqlite_begin = True

    from sqlalchemy import event

    @event.listens_for(connectable, "connect")
    def set_sqlite_autocommit(dbapi_connection, connection_record):
        if hasattr(dbapi_connection, "isolation_level"):
            dbapi_connection.isolation_level = None
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=OFF")
            cursor.close()

    @event.listens_for(connectable, "begin")
    def set_sqlite_begin(conn):
        if conn.dialect.name == "sqlite":
            conn.exec_driver_sql("BEGIN")

    with connectable.connect() as connection:
        raw_conn = connection.connection
        if hasattr(raw_conn, "driver_connection"):
            raw_conn = raw_conn.driver_connection
        if hasattr(raw_conn, "isolation_level"):
            raw_conn.isolation_level = None

        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            transactional_ddl=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
