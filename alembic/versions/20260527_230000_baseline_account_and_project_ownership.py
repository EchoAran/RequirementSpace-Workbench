"""baseline account tables and project ownership

Revision ID: 20260527_230000
Revises: 57970a473607
Create Date: 2026-05-27 23:00:00.000000

该修订补齐初始 schema 之后、项目成员与版本控制迁移之前就应存在的账号基础表，
以及 projects.owner_user_id / projects.public_id。历史库中已有项目没有 owner，
该列保持可空；public_id 在此就地回填，保证后续 revision 与业务查询可以运行。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import uuid


revision: str = '20260527_230000'
down_revision: Union[str, Sequence[str], None] = '57970a473607'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'users',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('email', sa.String(length=255), nullable=False),
        sa.Column('password_hash', sa.String(length=255), nullable=False),
        sa.Column('role', sa.String(length=50), nullable=False),
        sa.Column('is_active', sa.Boolean(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_users_email', 'users', ['email'], unique=True)

    op.create_table(
        'user_llm_configs',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('api_url', sa.String(length=500), nullable=False),
        sa.Column('encrypted_api_key', sa.Text(), nullable=False),
        sa.Column('api_key_last4', sa.String(length=4), nullable=False),
        sa.Column('model_name', sa.String(length=255), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('user_id', name='uq_user_llm_configs_user_id'),
    )
    op.create_index('ix_user_llm_configs_user_id', 'user_llm_configs', ['user_id'], unique=True)

    op.create_table(
        'auth_sessions',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('session_token_hash', sa.String(length=64), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_auth_sessions_user_id', 'auth_sessions', ['user_id'], unique=False)
    op.create_index(
        'ix_auth_sessions_session_token_hash',
        'auth_sessions',
        ['session_token_hash'],
        unique=True,
    )

    with op.batch_alter_table('projects') as batch:
        batch.add_column(sa.Column('public_id', sa.String(length=36), nullable=True))
        batch.add_column(sa.Column('owner_user_id', sa.Integer(), nullable=True))
        batch.create_foreign_key(
            'fk_projects_owner_user',
            'users',
            ['owner_user_id'],
            ['id'],
            ondelete='CASCADE',
        )

    bind = op.get_bind()
    rows = bind.execute(
        sa.text("SELECT id FROM projects WHERE public_id IS NULL")
    ).fetchall()
    for (project_id,) in rows:
        bind.execute(
            sa.text("UPDATE projects SET public_id = :public_id WHERE id = :project_id"),
            {"public_id": str(uuid.uuid4()), "project_id": project_id},
        )

    op.create_index('ix_projects_public_id', 'projects', ['public_id'], unique=True)
    op.create_index('ix_projects_owner_user_id', 'projects', ['owner_user_id'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_projects_owner_user_id', table_name='projects')
    op.drop_index('ix_projects_public_id', table_name='projects')
    with op.batch_alter_table('projects') as batch:
        batch.drop_constraint('fk_projects_owner_user', type_='foreignkey')
        batch.drop_column('owner_user_id')
        batch.drop_column('public_id')
    op.drop_index('ix_auth_sessions_session_token_hash', table_name='auth_sessions')
    op.drop_index('ix_auth_sessions_user_id', table_name='auth_sessions')
    op.drop_table('auth_sessions')
    op.drop_index('ix_user_llm_configs_user_id', table_name='user_llm_configs')
    op.drop_table('user_llm_configs')
    op.drop_index('ix_users_email', table_name='users')
    op.drop_table('users')
