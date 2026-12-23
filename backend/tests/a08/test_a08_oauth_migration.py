"""A08 旧刷新家族带数据迁移。"""

from __future__ import annotations

from datetime import datetime

from alembic.config import Config
from sqlalchemy import create_engine, text

from alembic import command


def _config(monkeypatch, db_path):
    url = f"sqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", url)
    return config, url


def test_backfill_old_rotation_marks_predecessors_but_not_revoked_connections(
    tmp_path, monkeypatch
):
    db_path = tmp_path / "old-refresh-family.db"
    config, url = _config(monkeypatch, db_path)
    command.upgrade(config, "20261203_000001")

    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO users
                    (id, email, password_hash, role, is_active, preferred_locale,
                     created_at, updated_at)
                VALUES
                    (1, 'old-data@test.local', 'hash', 'user', 1, 'zh-CN',
                     '2026-12-02 10:00:00', '2026-12-02 10:00:00')
                """
            )
        )
        conn.execute(
            text(
                """
                INSERT INTO oauth_connections
                    (id, public_id, user_id, client_id, client_name, resource,
                     scopes_json, project_access_mode, project_ids_json,
                     revoked_at, created_at, updated_at)
                VALUES
                    (1, 'conn-active', 1, 'client-1', 'Old client',
                     'http://127.0.0.1:8000/api', '["projects:read"]', 'all', '[]',
                     NULL, '2026-12-02 10:00:00', '2026-12-02 10:00:00'),
                    (2, 'conn-revoked', 1, 'client-1', 'Old client',
                     'http://127.0.0.1:8000/api', '["projects:read"]', 'all', '[]',
                     '2026-12-02 10:05:00', '2026-12-02 10:00:00', '2026-12-02 10:05:00')
                """
            )
        )
        token_sql = """
            INSERT INTO oauth_tokens
                (connection_id, user_id, client_id, access_token_hash,
                 refresh_token_hash, scope, resource, access_expires_at,
                 refresh_expires_at, access_revoked_at, refresh_revoked_at,
                 created_at, updated_at)
            VALUES
                (:connection_id, 1, 'client-1', :access_hash, :refresh_hash,
                 'projects:read', 'http://127.0.0.1:8000/api',
                 '2026-12-03 10:00:00', '2026-12-31 10:00:00',
                 NULL, :refresh_revoked_at,
                 '2026-12-02 10:00:00', '2026-12-02 10:00:00')
        """
        conn.execute(
            text(token_sql),
            {
                "connection_id": 1,
                "access_hash": "access-predecessor",
                "refresh_hash": "refresh-predecessor",
                "refresh_revoked_at": "2026-12-02 10:00:00",
            },
        )
        conn.execute(
            text(token_sql),
            {
                "connection_id": 1,
                "access_hash": "access-active-successor",
                "refresh_hash": "refresh-active-successor",
                "refresh_revoked_at": None,
            },
        )
        conn.execute(
            text(token_sql),
            {
                "connection_id": 2,
                "access_hash": "access-explicit-revoke",
                "refresh_hash": "refresh-explicit-revoke",
                "refresh_revoked_at": "2026-12-02 10:05:00",
            },
        )
    engine.dispose()

    command.upgrade(config, "head")

    engine = create_engine(url)
    with engine.connect() as conn:
        rows = {
            row["refresh_token_hash"]: row
            for row in conn.execute(
                text(
                    "SELECT refresh_token_hash, refresh_rotated_at, "
                    "refresh_revoked_at FROM oauth_tokens"
                )
            ).mappings()
        }
    engine.dispose()

    assert rows["refresh-predecessor"]["refresh_rotated_at"] is not None
    assert datetime.fromisoformat(
        rows["refresh-predecessor"]["refresh_rotated_at"]
    ) == datetime.fromisoformat(rows["refresh-predecessor"]["refresh_revoked_at"])
    assert rows["refresh-active-successor"]["refresh_rotated_at"] is None
    assert rows["refresh-active-successor"]["refresh_revoked_at"] is None
    assert rows["refresh-explicit-revoke"]["refresh_rotated_at"] is None
    assert rows["refresh-explicit-revoke"]["refresh_revoked_at"] is not None
