"""A03 项目初始化与任务分支：正式应用入口 + 隔离 SQLite 文件库。"""

from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.database import database as database_module
from backend.database.database import ProtocolAsyncSession
from backend.database.model import Base
from backend.main import app


@pytest.fixture
async def env(tmp_path, monkeypatch):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'a03.db'}",
        connect_args={"timeout": 30},
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(
        engine,
        autoflush=False,
        expire_on_commit=False,
        class_=ProtocolAsyncSession,
    )
    monkeypatch.setattr(database_module, "AsyncSessionLocal", session_factory)
    transport = ASGITransport(app=app)
    clients: list[AsyncClient] = []

    def make_client() -> AsyncClient:
        client = AsyncClient(transport=transport, base_url="http://a03.test")
        clients.append(client)
        return client

    yield SimpleNamespace(
        engine=engine,
        factory=session_factory,
        make_client=make_client,
    )

    for client in clients:
        await client.aclose()
    await engine.dispose()
