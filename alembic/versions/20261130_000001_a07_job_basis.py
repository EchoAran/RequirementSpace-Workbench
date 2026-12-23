"""A07: captured input basis for perception jobs

Revision ID: 20261130_000001
Revises: 20261125_000002
Create Date: 2026-11-30
"""

import sqlalchemy as sa
from alembic import op

revision = "20261130_000001"
down_revision = "20261125_000002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("perception_jobs") as batch_op:
        batch_op.add_column(sa.Column("input_basis_json", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("perception_jobs") as batch_op:
        batch_op.drop_column("input_basis_json")
