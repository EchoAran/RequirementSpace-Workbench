"""project provisioning: branch responsibility and draft resolution claim

Revision ID: 20261120_000001
Revises: 20260915_000001
Create Date: 2026-11-20
"""

import sqlalchemy as sa

from alembic import op

revision = "20261120_000001"
down_revision = "20260915_000001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 负责人是分支的必填事实，不做任何推断回填：没有负责人的写入由数据库拒绝。
    op.add_column(
        "requirement_branches",
        sa.Column("responsible_user_id", sa.Integer(), nullable=False),
    )
    op.create_index(
        "ix_requirement_branches_responsible_user_id",
        "requirement_branches",
        ["responsible_user_id"],
        unique=False,
    )
    with op.batch_alter_table("requirement_branches") as batch_op:
        batch_op.create_foreign_key(
            "fk_requirement_branches_responsible_user_id_users",
            "users",
            ["responsible_user_id"],
            ["id"],
        )

    op.add_column(
        "generative_drafts",
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "generative_drafts",
        sa.Column("resolution_payload", sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("generative_drafts", "resolution_payload")
    op.drop_column("generative_drafts", "resolved_at")

    with op.batch_alter_table("requirement_branches") as batch_op:
        batch_op.drop_constraint(
            "fk_requirement_branches_responsible_user_id_users",
            type_="foreignkey",
        )
    op.drop_index(
        "ix_requirement_branches_responsible_user_id",
        table_name="requirement_branches",
    )
    op.drop_column("requirement_branches", "responsible_user_id")
