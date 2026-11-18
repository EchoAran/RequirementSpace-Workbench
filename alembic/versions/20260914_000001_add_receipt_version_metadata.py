"""add receipt version metadata to operation_receipts

Revision ID: 20260914_000001
Revises: 20260913_000001
Create Date: 2026-09-14 00:00:01.000000

重放回执必须原样呈现首次成功提交的实际版本与活动游标，否则客户端拿到成功结果
却丢失 X-Model-Revision / X-Activity-Cursor。两列可为空：A02 之前写入的回执
没有版本元数据，升级后保持为空而不是伪造修订。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '20260914_000001'
down_revision: Union[str, Sequence[str], None] = '20260913_000001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('operation_receipts') as batch:
        batch.add_column(sa.Column('model_revision', sa.Integer(), nullable=True))
        batch.add_column(sa.Column('activity_cursor', sa.String(length=200), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('operation_receipts') as batch:
        batch.drop_column('activity_cursor')
        batch.drop_column('model_revision')
