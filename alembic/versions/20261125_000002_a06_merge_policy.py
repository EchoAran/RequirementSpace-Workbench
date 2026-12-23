"""A06: merge policy, review evidence and branch derivation metadata

Revision ID: 20261125_000002
Revises: 20261125_000001
Create Date: 2026-11-25
"""

import sqlalchemy as sa

from alembic import op

revision = "20261125_000002"
down_revision = "20261125_000001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("projects") as batch_op:
        batch_op.add_column(
            sa.Column(
                "merge_policy",
                sa.String(length=30),
                nullable=False,
                server_default="owner_managed",
            )
        )
        batch_op.add_column(
            sa.Column(
                "policy_revision",
                sa.Integer(),
                nullable=False,
                server_default="1",
            )
        )
    op.create_index(
        "ix_projects_merge_policy", "projects", ["merge_policy"], unique=False
    )

    with op.batch_alter_table("requirement_branches") as batch_op:
        batch_op.add_column(
            sa.Column("creation_metadata_json", sa.JSON(), nullable=True)
        )

    with op.batch_alter_table("merge_requests") as batch_op:
        batch_op.add_column(
            sa.Column("target_model_revision", sa.Integer(), nullable=True)
        )
        batch_op.add_column(
            sa.Column("policy_revision", sa.Integer(), nullable=True)
        )

    with op.batch_alter_table("merge_reviews") as batch_op:
        batch_op.add_column(
            sa.Column("reviewed_source_head_id", sa.Integer(), nullable=True)
        )
        batch_op.add_column(
            sa.Column("reviewed_target_head_id", sa.Integer(), nullable=True)
        )
        batch_op.add_column(
            sa.Column("policy_revision", sa.Integer(), nullable=True)
        )
        batch_op.add_column(
            sa.Column(
                "review_revision",
                sa.Integer(),
                nullable=False,
                server_default="1",
            )
        )
        batch_op.create_foreign_key(
            "fk_merge_reviews_reviewed_source_head",
            "requirement_commits",
            ["reviewed_source_head_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_foreign_key(
            "fk_merge_reviews_reviewed_target_head",
            "requirement_commits",
            ["reviewed_target_head_id"],
            ["id"],
            ondelete="SET NULL",
        )

    op.execute(
        "UPDATE merge_reviews SET reviewed_source_head_id = "
        "(SELECT source_head_commit_id FROM merge_requests WHERE merge_requests.id = merge_reviews.merge_request_id), "
        "reviewed_target_head_id = "
        "(SELECT target_head_commit_id FROM merge_requests WHERE merge_requests.id = merge_reviews.merge_request_id), "
        "policy_revision = 1"
    )
    op.execute(
        "UPDATE merge_requests SET policy_revision = 1 "
        "WHERE policy_revision IS NULL"
    )


def downgrade() -> None:
    with op.batch_alter_table("merge_reviews") as batch_op:
        batch_op.drop_constraint(
            "fk_merge_reviews_reviewed_target_head", type_="foreignkey"
        )
        batch_op.drop_constraint(
            "fk_merge_reviews_reviewed_source_head", type_="foreignkey"
        )
        batch_op.drop_column("review_revision")
        batch_op.drop_column("policy_revision")
        batch_op.drop_column("reviewed_target_head_id")
        batch_op.drop_column("reviewed_source_head_id")

    with op.batch_alter_table("merge_requests") as batch_op:
        batch_op.drop_column("policy_revision")
        batch_op.drop_column("target_model_revision")

    with op.batch_alter_table("requirement_branches") as batch_op:
        batch_op.drop_column("creation_metadata_json")

    op.drop_index("ix_projects_merge_policy", table_name="projects")
    with op.batch_alter_table("projects") as batch_op:
        batch_op.drop_column("policy_revision")
        batch_op.drop_column("merge_policy")
