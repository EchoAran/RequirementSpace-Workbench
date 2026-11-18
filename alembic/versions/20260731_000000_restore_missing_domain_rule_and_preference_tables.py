"""restore missing domain rule, rule link and branch preference tables

Revision ID: 20260731_000000
Revises: 20260730_200000
Create Date: 2026-07-31 00:00:00.000000

这些表在当前 ORM 中已存在，但历史迁移链从未创建。该修订把它们放回引入
分支工作区（20260730_200000）之后、后续合并请求迁移之前，使空库迁移与
既有 create_all 结构一致。已 stamp 到 head 的数据库不会重复执行该修订。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '20260731_000000'
down_revision: Union[str, Sequence[str], None] = '20260730_200000'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('generative_drafts') as batch:
        batch.add_column(sa.Column('owner_user_id', sa.Integer(), nullable=True))
        batch.create_foreign_key(
            'fk_generative_drafts_owner_user',
            'users',
            ['owner_user_id'],
            ['id'],
            ondelete='CASCADE',
        )
    op.create_index(
        'ix_generative_drafts_owner_user_id',
        'generative_drafts',
        ['owner_user_id'],
        unique=False,
    )

    op.create_table(
        'domain_rules',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('logical_uuid', sa.String(length=36), nullable=False),
        sa.Column('workspace_id', sa.Integer(), nullable=True),
        sa.Column('project_id', sa.Integer(), nullable=False),
        sa.Column('parent_rule_id', sa.Integer(), nullable=True),
        sa.Column('title', sa.String(length=255), nullable=False),
        sa.Column('statement', sa.Text(), nullable=False),
        sa.Column('origin', sa.String(length=32), server_default='manual', nullable=False),
        sa.Column('confirmation_status', sa.String(length=20), server_default='needs_confirmation', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['parent_rule_id'], ['domain_rules.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['project_id'], ['projects.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['workspace_id'], ['branch_workspaces.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('workspace_id', 'logical_uuid', name='uq_domain_rules_workspace_logical_uuid'),
    )
    op.create_index('ix_domain_rules_project_id', 'domain_rules', ['project_id'], unique=False)
    op.create_index('ix_domain_rules_logical_uuid', 'domain_rules', ['logical_uuid'], unique=False)
    op.create_index('ix_domain_rules_workspace_id', 'domain_rules', ['workspace_id'], unique=False)
    op.create_index('ix_domain_rules_parent_rule_id', 'domain_rules', ['parent_rule_id'], unique=False)

    op.create_table(
        'rule_links',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('logical_uuid', sa.String(length=36), nullable=False),
        sa.Column('workspace_id', sa.Integer(), nullable=True),
        sa.Column('project_id', sa.Integer(), nullable=False),
        sa.Column('rule_id', sa.Integer(), nullable=False),
        sa.Column('target_kind', sa.String(length=40), nullable=False),
        sa.Column('target_logical_uuid', sa.String(length=36), nullable=False),
        sa.Column('link_purpose', sa.String(length=20), server_default='applies_to', nullable=False),
        sa.Column('context_text', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['project_id'], ['projects.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['rule_id'], ['domain_rules.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['workspace_id'], ['branch_workspaces.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('workspace_id', 'logical_uuid', name='uq_rule_links_workspace_logical_uuid'),
        sa.UniqueConstraint(
            'rule_id',
            'target_kind',
            'target_logical_uuid',
            'link_purpose',
            name='uq_rule_links_rule_target_purpose',
        ),
    )
    op.create_index('ix_rule_links_project_id', 'rule_links', ['project_id'], unique=False)
    op.create_index('ix_rule_links_rule_id', 'rule_links', ['rule_id'], unique=False)
    op.create_index('ix_rule_links_target', 'rule_links', ['target_kind', 'target_logical_uuid'], unique=False)
    op.create_index('ix_rule_links_logical_uuid', 'rule_links', ['logical_uuid'], unique=False)
    op.create_index('ix_rule_links_workspace_id', 'rule_links', ['workspace_id'], unique=False)

    op.create_table(
        'user_branch_preferences',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('project_id', sa.Integer(), nullable=False),
        sa.Column('branch_name', sa.String(length=100), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['project_id'], ['projects.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('user_id', 'project_id', name='uq_user_project_branch_preference'),
    )


def downgrade() -> None:
    op.drop_table('user_branch_preferences')
    op.drop_index('ix_rule_links_workspace_id', table_name='rule_links')
    op.drop_index('ix_rule_links_logical_uuid', table_name='rule_links')
    op.drop_index('ix_rule_links_target', table_name='rule_links')
    op.drop_index('ix_rule_links_rule_id', table_name='rule_links')
    op.drop_index('ix_rule_links_project_id', table_name='rule_links')
    op.drop_table('rule_links')
    op.drop_index('ix_domain_rules_parent_rule_id', table_name='domain_rules')
    op.drop_index('ix_domain_rules_workspace_id', table_name='domain_rules')
    op.drop_index('ix_domain_rules_logical_uuid', table_name='domain_rules')
    op.drop_index('ix_domain_rules_project_id', table_name='domain_rules')
    op.drop_table('domain_rules')
    op.drop_index('ix_generative_drafts_owner_user_id', table_name='generative_drafts')
    with op.batch_alter_table('generative_drafts') as batch:
        batch.drop_constraint('fk_generative_drafts_owner_user', type_='foreignkey')
        batch.drop_column('owner_user_id')
