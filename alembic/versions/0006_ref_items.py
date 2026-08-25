"""Исходники заказчика для обучения визуала (мини-чатик на панели).

Revision ID: 0006
Revises: 0005
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: Union[str, None] = "0005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "ref_items",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("s3_key", sa.String(512), nullable=True),
        sa.Column("mime", sa.String(128), nullable=True),
        sa.Column("filename", sa.String(256), nullable=True),
        sa.Column("caption", sa.Text(), nullable=False),
        sa.Column("category", sa.String(64), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("ref_items")
