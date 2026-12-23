"""A02-01：迁移基线、历史 revision 与 stamped 数据库升级证据。

覆盖三种真实隔离数据库形态：
1. 空库执行 ``alembic upgrade head``，表/列与 ORM 元数据一致，A02 表的类型、空值约束、
   外键、唯一约束和索引逐项匹配合同；
2. 已执行旧迁移（A02 之前 revision）且带代表数据的库升级到 head，数据与快照不变；
3. 由 A02 之前的 ORM 结构 ``create_all`` + stamp 旧 revision 建立的库再次 upgrade，
   数据不被改写，缺失列/表被补齐。
"""

import hashlib
import sqlite3

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from alembic import command
from backend.application.operations import (
    OperationReplay,
    OperationState,
    compute_request_hash,
    finalize_operation,
    find_receipt,
    replay_if_recorded,
)
from backend.database.model import Base

PRE_A02_REVISION = "20260912_000001"
A02_REVISION = "20260915_000001"
# A03 在 requirement_branches / generative_drafts 上新增的列；A02 数据存续用例固定在其
# 已验收的 revision，不校验这些列。
A03_ADDED_COLUMNS = {
    "requirement_branches": {"responsible_user_id"},
    "generative_drafts": {"resolved_at", "resolution_payload"},
}
A05_ADDED_COLUMNS = {
    "collaboration_tasks": {
        "public_ref",
        "workspace_id",
        "branch_public_id",
        "target_logical_uuid",
        "model_revision",
        "completed_by_user_id",
        "decision_source",
    },
}
A05_TABLES = {"confirmation_bindings"}
A07_ADDED_COLUMNS = {
    "perception_jobs": {"input_basis_json"},
}
A08_TABLES = {
    "oauth_clients",
    "oauth_connections",
    "oauth_authorization_codes",
    "oauth_tokens",
}
A06_ADDED_COLUMNS = {
    "projects": {"merge_policy", "policy_revision"},
    "requirement_branches": {"creation_metadata_json"},
    "merge_requests": {"target_model_revision", "policy_revision"},
    "merge_reviews": {
        "reviewed_source_head_id",
        "reviewed_target_head_id",
        "policy_revision",
        "review_revision",
    },
}
R2_KANO_LIFECYCLE_ADDED_COLUMNS = {
    "branch_workspaces": {
        "kano_generation_status",
        "kano_generation_run_id",
        "kano_generation_draft_id",
    },
}


def _config(db_path) -> Config:
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    return config


def _head(config: Config) -> str:
    return ScriptDirectory.from_config(config).get_current_head()


def _alembic_version(db_path) -> str:
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as connection:
            return connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
    finally:
        engine.dispose()


def _schema(db_path) -> dict[str, set[str]]:
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        return {
            table: {column["name"] for column in inspector.get_columns(table)}
            for table in inspector.get_table_names()
            if table != "alembic_version"
        }
    finally:
        engine.dispose()


def _expected_schema() -> dict[str, set[str]]:
    return {
        table.name: {column.name for column in table.columns}
        for table in Base.metadata.sorted_tables
    }


def _expected_a02_schema() -> dict[str, set[str]]:
    """A02 已验收 revision 的列集合：当前 ORM 去掉 A03 新增列。"""
    expected = _expected_schema()
    for table, columns in A03_ADDED_COLUMNS.items():
        expected[table] = expected[table] - columns
    for table, columns in A05_ADDED_COLUMNS.items():
        expected[table] = expected[table] - columns
    for table in A05_TABLES:
        expected.pop(table, None)
    for table, columns in A06_ADDED_COLUMNS.items():
        expected[table] = expected[table] - columns
    for table, columns in A07_ADDED_COLUMNS.items():
        expected[table] = expected[table] - columns
    for table in A08_TABLES:
        expected.pop(table, None)
    for table, columns in R2_KANO_LIFECYCLE_ADDED_COLUMNS.items():
        expected[table] = expected[table] - columns
    return expected


def _type_name(value) -> str:
    return str(value).upper().replace(" ", "")


def _a02_constraints(db_path) -> dict:
    """A02 新表/新列的关键约束，按合同硬编码而不是从 ORM 元数据回读。"""
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        details: dict = {}
        for table in ("operation_receipts", "activity_events"):
            details[f"{table}.columns"] = {
                column["name"]: (
                    _type_name(column["type"]),
                    bool(column["nullable"]),
                )
                for column in inspector.get_columns(table)
            }
            details[f"{table}.unique"] = sorted(
                tuple(item["column_names"])
                for item in inspector.get_unique_constraints(table)
            )
            details[f"{table}.fk"] = sorted(
                (
                    item["constrained_columns"][0],
                    item["referred_table"],
                    item["referred_columns"][0],
                    item.get("options", {}).get("ondelete"),
                )
                for item in inspector.get_foreign_keys(table)
            )
            details[f"{table}.index"] = sorted(
                (tuple(item["column_names"]), bool(item["unique"]))
                for item in inspector.get_indexes(table)
            )

        columns = {
            (table, column["name"]): column
            for table in ("projects", "branch_workspaces")
            for column in inspector.get_columns(table)
        }
        details["projects.activity_sequence"] = (
            _type_name(columns[("projects", "activity_sequence")]["type"]),
            bool(columns[("projects", "activity_sequence")]["nullable"]),
            columns[("projects", "activity_sequence")].get("default"),
        )
        for column_name in ("model_revision", "activity_sequence"):
            column = columns[("branch_workspaces", column_name)]
            details[f"branch_workspaces.{column_name}"] = (
                _type_name(column["type"]),
                bool(column["nullable"]),
                column.get("default"),
            )
        return details
    finally:
        engine.dispose()


def _expected_a02_constraints() -> dict:
    integer = "INTEGER"
    return {
        "operation_receipts.columns": {
            "id": (integer, False),
            "namespace_hash": ("VARCHAR(64)", False),
            "actor_user_id": (integer, False),
            "operation_id": ("VARCHAR(200)", False),
            "resource_scope": ("VARCHAR(500)", False),
            "idempotency_key": ("VARCHAR(200)", False),
            "request_hash": ("VARCHAR(64)", False),
            "response_status": (integer, False),
            "response_media_type": ("VARCHAR(120)", False),
            "response_body": ("TEXT", False),
            "model_revision": (integer, True),
            "activity_cursor": ("VARCHAR(200)", True),
            "resource_alias": ("VARCHAR(200)", True),
            "resource_owner_user_id": (integer, True),
            "created_at": ("DATETIME", False),
        },
        "operation_receipts.unique": [("namespace_hash",)],
        "operation_receipts.fk": [("actor_user_id", "users", "id", "CASCADE")],
        "operation_receipts.index": [
            (("actor_user_id",), False),
            (("created_at",), False),
            (("resource_alias",), False),
        ],
        "activity_events.columns": {
            "id": (integer, False),
            "scope_type": ("VARCHAR(20)", False),
            "scope_id": (integer, False),
            "sequence": (integer, False),
            "event_type": ("VARCHAR(200)", False),
            "actor_user_id": (integer, True),
            "project_id": (integer, True),
            "workspace_id": (integer, True),
            "resource_refs": ("JSON", False),
            "requires_projection": ("BOOLEAN", False),
            "audit_log_id": (integer, True),
            "receipt_id": (integer, True),
            "created_at": ("DATETIME", False),
        },
        "activity_events.unique": [("scope_type", "scope_id", "sequence")],
        "activity_events.fk": [
            ("actor_user_id", "users", "id", "SET NULL"),
            ("audit_log_id", "audit_logs", "id", "SET NULL"),
            ("project_id", "projects", "id", "CASCADE"),
            ("receipt_id", "operation_receipts", "id", "SET NULL"),
            ("workspace_id", "branch_workspaces", "id", "CASCADE"),
        ],
        "activity_events.index": [
            (("actor_user_id",), False),
            (("created_at",), False),
            (("project_id",), False),
            (("scope_type", "scope_id", "sequence"), False),
            (("workspace_id",), False),
        ],
        "projects.activity_sequence": (integer, False, "'0'"),
        "branch_workspaces.model_revision": (integer, False, "'1'"),
        "branch_workspaces.activity_sequence": (integer, False, "'0'"),
    }


def _seed_history(db_path) -> tuple[str, str]:
    """在 A02 之前的 schema 中写入多分支历史数据，返回 commit 快照内容。"""
    state_json = '{"actors":[{"name":"legacy"}],"features":[]}'
    state_hash = hashlib.sha256(state_json.encode("utf-8")).hexdigest()
    timestamp = "2026-07-01 00:00:00.000000"
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "INSERT INTO users "
            "(id, email, password_hash, role, is_active, created_at, updated_at) "
            "VALUES (1, 'legacy@example.com', 'hash', 'admin', 1, ?, ?)",
            (timestamp, timestamp),
        )
        connection.execute(
            "INSERT INTO projects "
            "(id, public_id, owner_user_id, name, description, user_requirements, "
            " kano_status, unlocked_stages, created_at, updated_at) "
            "VALUES (1, 'legacy-project', 1, 'Legacy', 'legacy description', "
            " 'legacy requirement', 'missing', '', ?, ?)",
            (timestamp, timestamp),
        )
        connection.execute(
            "INSERT INTO requirement_commits "
            "(id, public_id, project_id, message, state_json, state_hash, "
            " author_user_id, created_at, updated_at) "
            "VALUES (1, 'commit-main', 1, 'main head', ?, ?, 1, ?, ?), "
            "       (2, 'commit-feature', 1, 'feature head', ?, ?, 1, ?, ?)",
            (
                state_json,
                state_hash,
                timestamp,
                timestamp,
                state_json,
                state_hash,
                timestamp,
                timestamp,
            ),
        )
        connection.execute(
            "INSERT INTO requirement_branches "
            "(id, public_id, project_id, name, description, head_commit_id, "
            " source_commit_id, is_protected, is_default, created_by_user_id, "
            " status, created_at, updated_at) "
            "VALUES (1, 'branch-main', 1, 'main', '', 1, NULL, 1, 1, 1, 'active', ?, ?), "
            "       (2, 'branch-feature', 1, 'feature', 'feature branch', 2, 1, 0, 0, 1, 'active', ?, ?)",
            (timestamp, timestamp, timestamp, timestamp),
        )
        connection.execute(
            "INSERT INTO branch_workspaces "
            "(id, project_id, branch_id, user_requirements, kano_status, "
            " unlocked_stages, created_at, updated_at) "
            "VALUES (1, 1, 1, 'legacy requirement', 'missing', '', ?, ?), "
            "       (2, 1, 2, 'legacy requirement', 'missing', '', ?, ?)",
            (timestamp, timestamp, timestamp, timestamp),
        )
    return state_json, state_hash


def test_empty_database_upgrades_to_head_and_matches_orm_schema(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    db_path = tmp_path / "empty.db"
    config = _config(db_path)

    command.upgrade(config, "head")

    assert _alembic_version(db_path) == _head(config)
    assert _schema(db_path) == _expected_schema()
    assert _a02_constraints(db_path) == _expected_a02_constraints()


def test_existing_history_data_survives_a02_upgrade(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    db_path = tmp_path / "history.db"
    config = _config(db_path)

    command.upgrade(config, PRE_A02_REVISION)
    state_json, state_hash = _seed_history(db_path)
    command.upgrade(config, A02_REVISION)

    assert _alembic_version(db_path) == A02_REVISION
    assert _schema(db_path) == _expected_a02_schema()
    assert _a02_constraints(db_path) == _expected_a02_constraints()
    with sqlite3.connect(db_path) as connection:
        project = connection.execute(
            "SELECT name, user_requirements, activity_sequence FROM projects WHERE id = 1"
        ).fetchone()
        assert project == ("Legacy", "legacy requirement", 0)
        workspaces = connection.execute(
            "SELECT id, model_revision, activity_sequence "
            "FROM branch_workspaces ORDER BY id"
        ).fetchall()
        assert workspaces == [(1, 1, 0), (2, 1, 0)]
        commits = connection.execute(
            "SELECT id, state_json, state_hash FROM requirement_commits ORDER BY id"
        ).fetchall()
        assert [row[1] for row in commits] == [state_json, state_json]
        assert [row[2] for row in commits] == [state_hash, state_hash]
        assert connection.execute(
            "SELECT COUNT(*) FROM operation_receipts"
        ).fetchone()[0] == 0
        assert connection.execute(
            "SELECT COUNT(*) FROM activity_events"
        ).fetchone()[0] == 0


def test_stamped_database_upgrade_keeps_data(tmp_path, monkeypatch):
    """真实旧结构：A02 之前的 ORM schema + 旧 revision 的 stamp，而不是最新 ORM。"""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    db_path = tmp_path / "stamped.db"
    timestamp = "2026-07-01 00:00:00.000000"

    engine = create_engine(f"sqlite:///{db_path}")
    try:
        Base.metadata.create_all(engine)
        with engine.begin() as connection:
            # 退化到 A02 之前的真实部署结构：移除 A02 表与列，模拟旧 ORM create_all 的库。
            connection.execute(text("DROP TABLE activity_events"))
            connection.execute(text("DROP TABLE operation_receipts"))
            connection.execute(text("DROP TABLE oauth_tokens"))
            connection.execute(text("DROP TABLE oauth_authorization_codes"))
            connection.execute(text("DROP TABLE oauth_connections"))
            connection.execute(text("DROP TABLE oauth_clients"))
            connection.execute(
                text("ALTER TABLE branch_workspaces DROP COLUMN model_revision")
            )
            connection.execute(
                text("ALTER TABLE branch_workspaces DROP COLUMN activity_sequence")
            )
            connection.execute(
                text("ALTER TABLE branch_workspaces DROP COLUMN kano_generation_status")
            )
            connection.execute(
                text("ALTER TABLE branch_workspaces DROP COLUMN kano_generation_run_id")
            )
            connection.execute(
                text("ALTER TABLE branch_workspaces DROP COLUMN kano_generation_draft_id")
            )
            connection.execute(text("ALTER TABLE projects DROP COLUMN activity_sequence"))
            # A03 之前的分支与草稿结构同样不存在。SQLite 无法在列被外键引用时直接 DROP，
            # 这里按旧列集重建空表，等价于旧 ORM create_all 的结构。
            connection.execute(text("DROP TABLE requirement_branches"))
            connection.execute(
                text(
                    "CREATE TABLE requirement_branches ("
                    "id INTEGER NOT NULL, "
                    "public_id VARCHAR(36) NOT NULL, "
                    "project_id INTEGER NOT NULL, "
                    "name VARCHAR(100) NOT NULL, "
                    "description VARCHAR(500), "
                    "head_commit_id INTEGER, "
                    "source_commit_id INTEGER, "
                    "is_protected BOOLEAN NOT NULL, "
                    "is_default BOOLEAN NOT NULL, "
                    "created_by_user_id INTEGER, "
                    "status VARCHAR(50) NOT NULL, "
                    "created_at DATETIME NOT NULL, "
                    "updated_at DATETIME NOT NULL, "
                    "PRIMARY KEY (id), "
                    "UNIQUE (public_id)"
                    ")"
                )
            )
            connection.execute(
                text("ALTER TABLE generative_drafts DROP COLUMN resolved_at")
            )
            connection.execute(
                text("ALTER TABLE generative_drafts DROP COLUMN resolution_payload")
            )
    finally:
        engine.dispose()

    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "INSERT INTO users "
            "(id, email, password_hash, role, is_active, preferred_locale, "
            " created_at, updated_at) "
            "VALUES (2, 'stamped@example.com', 'hash', 'admin', 1, 'zh-CN', ?, ?)",
            (timestamp, timestamp),
        )
        connection.execute(
            "INSERT INTO projects "
            "(id, public_id, owner_user_id, name, description, user_requirements, "
            " kano_status, unlocked_stages, created_at, updated_at) "
            "VALUES (1, 'stamped-project', 2, 'Stamped', '', 'requirement', "
            " 'missing', '', ?, ?)",
            (timestamp, timestamp),
        )
        connection.execute(
            "INSERT INTO requirement_branches "
            "(id, public_id, project_id, name, description, head_commit_id, "
            " source_commit_id, is_protected, is_default, created_by_user_id, "
            " status, created_at, updated_at) "
            "VALUES (1, 'branch-stamped', 1, 'main', '', NULL, NULL, 1, 1, 2, 'active', ?, ?)",
            (timestamp, timestamp),
        )
        connection.execute(
            "INSERT INTO branch_workspaces "
            "(id, project_id, branch_id, user_requirements, kano_status, "
            " unlocked_stages, created_at, updated_at) "
            "VALUES (1, 1, 1, 'requirement', 'missing', '', ?, ?)",
            (timestamp, timestamp),
        )

    config = _config(db_path)
    command.stamp(config, PRE_A02_REVISION)
    assert _alembic_version(db_path) == PRE_A02_REVISION
    assert "operation_receipts" not in _schema(db_path)

    command.upgrade(config, A02_REVISION)

    assert _alembic_version(db_path) == A02_REVISION
    actual = {
        table: columns
        - A05_ADDED_COLUMNS.get(table, set())
        - A06_ADDED_COLUMNS.get(table, set())
        - A07_ADDED_COLUMNS.get(table, set())
        for table, columns in _schema(db_path).items()
        if table not in A05_TABLES
    }
    assert actual == _expected_a02_schema()
    assert _a02_constraints(db_path) == _expected_a02_constraints()
    with sqlite3.connect(db_path) as connection:
        assert connection.execute(
            "SELECT public_id, name, user_requirements FROM projects WHERE id = 1"
        ).fetchone() == ("stamped-project", "Stamped", "requirement")
        assert connection.execute(
            "SELECT model_revision, activity_sequence FROM branch_workspaces WHERE id = 1"
        ).fetchone() == (1, 0)
        assert connection.execute(
            "SELECT COUNT(*) FROM requirement_branches WHERE id = 1"
        ).fetchone()[0] == 1
        assert connection.execute(
            "SELECT COUNT(*) FROM operation_receipts"
        ).fetchone()[0] == 0
        assert connection.execute(
            "SELECT COUNT(*) FROM activity_events"
        ).fetchone()[0] == 0


async def test_alembic_upgraded_database_writes_and_replays_receipt(tmp_path, monkeypatch):
    """在真实 Alembic 升级得到的库中执行回执写入与重放，而不是 create_all 建的库。"""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    db_path = tmp_path / "receipts.db"
    command.upgrade(_config(db_path), "head")

    timestamp = "2026-07-01 00:00:00.000000"
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "INSERT INTO users "
            "(id, email, password_hash, role, is_active, created_at, updated_at) "
            "VALUES (1, 'receipt@example.com', 'hash', 'admin', 1, ?, ?)",
            (timestamp, timestamp),
        )

    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    factory = async_sessionmaker(engine, autoflush=False, expire_on_commit=False)
    operation = OperationState(
        method="POST",
        path="actor.create",
        operation_id="actor.create",
        resource_scope="project=legacy-project",
        scope_resolved=True,
        payload={"name": "Admin"},
        idempotency_key="receipt-key",
        expected_model_revision=3,
        actor_user_id=1,
    )
    operation.request_hash = compute_request_hash(
        "actor.create", operation.resource_scope, operation.payload, 3
    )
    operation.record_result({"actor_id": 7}, status_code=200)
    operation.model_revision = 4
    operation.activity_cursor = "workspace:branch-legacy:2"

    try:
        async with factory() as session:
            await session.run_sync(
                lambda sync_session: finalize_operation(sync_session, operation)
            )
            await session.commit()

        async with factory() as session:
            receipt = await find_receipt(session, operation)
            assert receipt is not None
            assert receipt.model_revision == 4
            assert receipt.activity_cursor == "workspace:branch-legacy:2"
            assert receipt.response_body == '{"actor_id":7}'
            with pytest.raises(OperationReplay) as replay:
                await replay_if_recorded(session, operation)
            assert replay.value.model_revision == 4
            assert replay.value.activity_cursor == "workspace:branch-legacy:2"
            assert replay.value.status_code == 200
    finally:
        await engine.dispose()
