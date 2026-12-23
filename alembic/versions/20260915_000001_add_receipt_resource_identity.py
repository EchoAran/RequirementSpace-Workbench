"""add lifecycle resource identity facts to operation receipts

Revision ID: 20260915_000001
Revises: 20260914_000001
Create Date: 2026-09-15
"""

from alembic import op
import sqlalchemy as sa

revision = "20260915_000001"
down_revision = "20260914_000001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "operation_receipts",
        sa.Column("resource_alias", sa.String(length=200), nullable=True),
    )
    op.add_column(
        "operation_receipts",
        sa.Column("resource_owner_user_id", sa.Integer(), nullable=True),
    )
    op.create_index(
        "ix_operation_receipts_resource_alias",
        "operation_receipts",
        ["resource_alias"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_operation_receipts_resource_alias", table_name="operation_receipts")
    op.drop_column("operation_receipts", "resource_owner_user_id")
    op.drop_column("operation_receipts", "resource_alias")
