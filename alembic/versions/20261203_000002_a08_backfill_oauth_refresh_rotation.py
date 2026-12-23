"""A08 fix: backfill refresh rotation markers for pre-existing token families

Revision ID: 20261203_000002
Revises: 20261203_000001
Create Date: 2026-12-03
"""

import sqlalchemy as sa

from alembic import op

revision = "20261203_000002"
down_revision = "20261203_000001"
branch_labels = None
depends_on = None


def _tables():
    tokens = sa.table(
        "oauth_tokens",
        sa.column("id", sa.Integer()),
        sa.column("connection_id", sa.Integer()),
        sa.column("refresh_token_hash", sa.String()),
        sa.column("refresh_rotated_at", sa.DateTime(timezone=True)),
        sa.column("refresh_revoked_at", sa.DateTime(timezone=True)),
    )
    connections = sa.table(
        "oauth_connections",
        sa.column("id", sa.Integer()),
        sa.column("revoked_at", sa.DateTime(timezone=True)),
    )
    return tokens, connections


def upgrade() -> None:
    """把旧代码轮换时写入 refresh_revoked_at 的前驱标记为已轮换。

    旧版本没有 refresh_rotated_at，轮换和显式撤销都写在 refresh_revoked_at。
    连接仍活跃的 revoked refresh 只可能来自旧轮换；连接已撤销的令牌保持为显式
    撤销。这样升级后重放旧前驱会触发 RFC 9700 §4.14.2 的家族撤销，而显式撤销
    的旧连接仍返回 invalid_grant。
    """
    bind = op.get_bind()
    tokens, connections = _tables()
    rows = bind.execute(
        sa.select(tokens.c.id, tokens.c.refresh_revoked_at)
        .select_from(
            tokens.join(connections, tokens.c.connection_id == connections.c.id)
        )
        .where(
            tokens.c.refresh_token_hash.is_not(None),
            tokens.c.refresh_rotated_at.is_(None),
            tokens.c.refresh_revoked_at.is_not(None),
            connections.c.revoked_at.is_(None),
        )
    ).all()
    for token_id, revoked_at in rows:
        bind.execute(
            sa.update(tokens)
            .where(tokens.c.id == token_id)
            .values(refresh_rotated_at=revoked_at)
        )


def downgrade() -> None:
    bind = op.get_bind()
    tokens, _ = _tables()
    # 只清除回填产生、且从未被新重用检测重写的标记。
    bind.execute(
        sa.update(tokens)
        .where(
            tokens.c.refresh_rotated_at.is_not(None),
            tokens.c.refresh_revoked_at.is_not(None),
            tokens.c.refresh_rotated_at == tokens.c.refresh_revoked_at,
        )
        .values(refresh_rotated_at=None)
    )
