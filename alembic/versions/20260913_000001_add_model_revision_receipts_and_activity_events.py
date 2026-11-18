"""add model revision, idempotency receipts and activity events

Revision ID: 20260913_000001
Revises: 20260912_000001
Create Date: 2026-09-13 00:00:01.000000

A02 共同修订与活动流基础。已有工作区从确定的初始修订 1、序号 0 开始；
本修订不改变任何既有需求数据、提交快照或 state_json/hash。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '20260913_000001'
down_revision: Union[str, Sequence[str], None] = '20260912_000001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('projects') as batch:
        batch.add_column(
            sa.Column('activity_sequence', sa.Integer(), server_default='0', nullable=False)
        )
    with op.batch_alter_table('branch_workspaces') as batch:
        batch.add_column(
            sa.Column('model_revision', sa.Integer(), server_default='1', nullable=False)
        )
        batch.add_column(
            sa.Column('activity_sequence', sa.Integer(), server_default='0', nullable=False)
        )

    op.create_table(
        'operation_receipts',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('namespace_hash', sa.String(length=64), nullable=False),
        sa.Column('actor_user_id', sa.Integer(), nullable=False),
        sa.Column('operation_id', sa.String(length=200), nullable=False),
        sa.Column('resource_scope', sa.String(length=500), nullable=False),
        sa.Column('idempotency_key', sa.String(length=200), nullable=False),
        sa.Column('request_hash', sa.String(length=64), nullable=False),
        sa.Column('response_status', sa.Integer(), nullable=False),
        sa.Column('response_media_type', sa.String(length=120), nullable=False),
        sa.Column('response_body', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['actor_user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('namespace_hash', name='uq_operation_receipts_namespace_hash'),
    )
    op.create_index(
        'ix_operation_receipts_actor_user_id',
        'operation_receipts',
        ['actor_user_id'],
        unique=False,
    )
    op.create_index(
        'ix_operation_receipts_created_at',
        'operation_receipts',
        ['created_at'],
        unique=False,
    )

    op.create_table(
        'activity_events',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('scope_type', sa.String(length=20), nullable=False),
        sa.Column('scope_id', sa.Integer(), nullable=False),
        sa.Column('sequence', sa.Integer(), nullable=False),
        sa.Column('event_type', sa.String(length=200), nullable=False),
        sa.Column('actor_user_id', sa.Integer(), nullable=True),
        sa.Column('project_id', sa.Integer(), nullable=True),
        sa.Column('workspace_id', sa.Integer(), nullable=True),
        sa.Column('resource_refs', sa.JSON(), nullable=False),
        sa.Column('requires_projection', sa.Boolean(), nullable=False),
        sa.Column('audit_log_id', sa.Integer(), nullable=True),
        sa.Column('receipt_id', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['actor_user_id'], ['users.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['audit_log_id'], ['audit_logs.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['project_id'], ['projects.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['receipt_id'], ['operation_receipts.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['workspace_id'], ['branch_workspaces.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint(
            'scope_type',
            'scope_id',
            'sequence',
            name='uq_activity_events_scope_sequence',
        ),
    )
    op.create_index(
        'ix_activity_events_scope_lookup',
        'activity_events',
        ['scope_type', 'scope_id', 'sequence'],
        unique=False,
    )
    op.create_index(
        'ix_activity_events_created_at',
        'activity_events',
        ['created_at'],
        unique=False,
    )
    op.create_index(
        'ix_activity_events_actor_user_id',
        'activity_events',
        ['actor_user_id'],
        unique=False,
    )
    op.create_index(
        'ix_activity_events_project_id',
        'activity_events',
        ['project_id'],
        unique=False,
    )
    op.create_index(
        'ix_activity_events_workspace_id',
        'activity_events',
        ['workspace_id'],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index('ix_activity_events_workspace_id', table_name='activity_events')
    op.drop_index('ix_activity_events_project_id', table_name='activity_events')
    op.drop_index('ix_activity_events_actor_user_id', table_name='activity_events')
    op.drop_index('ix_activity_events_created_at', table_name='activity_events')
    op.drop_index('ix_activity_events_scope_lookup', table_name='activity_events')
    op.drop_table('activity_events')
    op.drop_index('ix_operation_receipts_created_at', table_name='operation_receipts')
    op.drop_index('ix_operation_receipts_actor_user_id', table_name='operation_receipts')
    op.drop_table('operation_receipts')
    with op.batch_alter_table('branch_workspaces') as batch:
        batch.drop_column('activity_sequence')
        batch.drop_column('model_revision')
    with op.batch_alter_table('projects') as batch:
        batch.drop_column('activity_sequence')
