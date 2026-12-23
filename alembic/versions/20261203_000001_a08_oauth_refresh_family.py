"""A08 fix: track refresh token rotation for reuse detection

Revision ID: 20261203_000001
Revises: 20261202_000001
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op

revision = "20261203_000001"
down_revision = "20261202_000001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("oauth_tokens") as batch_op:
        batch_op.add_column(
            sa.Column("refresh_rotated_at", sa.DateTime(timezone=True), nullable=True)
        )


def downgrade() -> None:
    with op.batch_alter_table("oauth_tokens") as batch_op:
        batch_op.drop_column("refresh_rotated_at")
