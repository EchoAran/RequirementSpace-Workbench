"""R2-03: separate formal Kano decisions from draft/generation state

Revision ID: 20261221_000001
Revises: 20261203_000002
Create Date: 2026-12-21
"""

import sqlalchemy as sa

from alembic import op

revision = "20261221_000001"
down_revision = "20261203_000002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "branch_workspaces",
        sa.Column("kano_generation_status", sa.String(length=20), nullable=True),
    )
    op.add_column(
        "branch_workspaces",
        sa.Column("kano_generation_run_id", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "branch_workspaces",
        sa.Column("kano_generation_draft_id", sa.String(length=50), nullable=True),
    )
    # Old code stored transient generation states in the formal kano_status
    # column, losing the previous formal decision. Preserve what is knowable:
    # move those transient states to the new execution field and leave the
    # formal decision as not-applied (missing). Do not guess a previous value.
    op.execute(
        sa.text(
            "UPDATE branch_workspaces "
            "SET kano_generation_status = kano_status, kano_status = 'missing' "
            "WHERE kano_status IN ('generating', 'failed')"
        )
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE branch_workspaces "
            "SET kano_status = kano_generation_status "
            "WHERE kano_generation_status IN ('generating', 'failed') "
            "AND kano_status = 'missing'"
        )
    )
    op.drop_column("branch_workspaces", "kano_generation_draft_id")
    op.drop_column("branch_workspaces", "kano_generation_run_id")
    op.drop_column("branch_workspaces", "kano_generation_status")
