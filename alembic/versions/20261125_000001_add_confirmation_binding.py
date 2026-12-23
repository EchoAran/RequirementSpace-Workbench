"""A05: confirmation binding and decision task identity

Revision ID: 20261125_000001
Revises: 20261120_000001
Create Date: 2026-11-25
"""

import sqlalchemy as sa

from alembic import op

revision = "20261125_000001"
down_revision = "20261120_000001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "collaboration_tasks",
        sa.Column("public_ref", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "collaboration_tasks",
        sa.Column("workspace_id", sa.Integer(), nullable=True),
    )
    op.add_column(
        "collaboration_tasks",
        sa.Column("branch_public_id", sa.String(length=36), nullable=True),
    )
    op.add_column(
        "collaboration_tasks",
        sa.Column("target_logical_uuid", sa.String(length=36), nullable=True),
    )
    op.add_column(
        "collaboration_tasks",
        sa.Column("model_revision", sa.Integer(), nullable=True),
    )
    op.add_column(
        "collaboration_tasks",
        sa.Column("completed_by_user_id", sa.Integer(), nullable=True),
    )
    op.add_column(
        "collaboration_tasks",
        sa.Column("decision_source", sa.String(length=30), nullable=True),
    )
    op.create_index(
        "ix_collaboration_tasks_public_ref",
        "collaboration_tasks",
        ["public_ref"],
        unique=True,
    )
    op.create_index(
        "ix_collaboration_tasks_workspace_id",
        "collaboration_tasks",
        ["workspace_id"],
        unique=False,
    )
    op.create_index(
        "ix_collaboration_tasks_completed_by_user_id",
        "collaboration_tasks",
        ["completed_by_user_id"],
        unique=False,
    )
    with op.batch_alter_table("collaboration_tasks") as batch_op:
        batch_op.create_foreign_key(
            "fk_collaboration_tasks_workspace_id_branch_workspaces",
            "branch_workspaces",
            ["workspace_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_foreign_key(
            "fk_collaboration_tasks_completed_by_user_id_users",
            "users",
            ["completed_by_user_id"],
            ["id"],
            ondelete="SET NULL",
        )

    op.execute(
        "UPDATE collaboration_tasks SET public_ref = 'task_' || id "
        "WHERE public_ref IS NULL"
    )

    op.create_table(
        "confirmation_bindings",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("workspace_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=50), nullable=False),
        sa.Column("logical_uuid", sa.String(length=36), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("task_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id"], ["projects.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"], ["branch_workspaces.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["task_id"], ["collaboration_tasks.id"], ondelete="RESTRICT"
        ),
        sa.UniqueConstraint(
            "workspace_id",
            "kind",
            "logical_uuid",
            name="uq_confirmation_binding_workspace_target",
        ),
    )
    op.create_index(
        "idx_confirmation_binding_project",
        "confirmation_bindings",
        ["project_id"],
        unique=False,
    )
    op.create_index(
        "idx_confirmation_binding_task",
        "confirmation_bindings",
        ["task_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "idx_confirmation_binding_task", table_name="confirmation_bindings"
    )
    op.drop_index(
        "idx_confirmation_binding_project", table_name="confirmation_bindings"
    )
    op.drop_table("confirmation_bindings")

    op.drop_index(
        "ix_collaboration_tasks_completed_by_user_id",
        table_name="collaboration_tasks",
    )
    op.drop_index(
        "ix_collaboration_tasks_workspace_id",
        table_name="collaboration_tasks",
    )
    op.drop_index(
        "ix_collaboration_tasks_public_ref",
        table_name="collaboration_tasks",
    )
    with op.batch_alter_table("collaboration_tasks") as batch_op:
        batch_op.drop_constraint(
            "fk_collaboration_tasks_completed_by_user_id_users",
            type_="foreignkey",
        )
        batch_op.drop_constraint(
            "fk_collaboration_tasks_workspace_id_branch_workspaces",
            type_="foreignkey",
        )
    op.drop_column("collaboration_tasks", "decision_source")
    op.drop_column("collaboration_tasks", "completed_by_user_id")
    op.drop_column("collaboration_tasks", "model_revision")
    op.drop_column("collaboration_tasks", "target_logical_uuid")
    op.drop_column("collaboration_tasks", "branch_public_id")
    op.drop_column("collaboration_tasks", "workspace_id")
    op.drop_column("collaboration_tasks", "public_ref")
