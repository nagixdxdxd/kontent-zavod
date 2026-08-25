"""script review before generation

Revision ID: 0004
Revises: 0003
Create Date: 2026-08-15 02:40:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: Union[str, None] = "0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("tasks", sa.Column("script_approved", sa.Boolean(), nullable=False,
                                     server_default=sa.false()))
    op.add_column("tasks", sa.Column("script_note", sa.Text(), nullable=True))
    # Задачи, заведённые до появления подтверждения, доигрываются без него.
    op.execute("UPDATE tasks SET script_approved = true")
    op.execute("ALTER TYPE taskstatus ADD VALUE IF NOT EXISTS 'script_review'")


def downgrade() -> None:
    op.drop_column("tasks", "script_note")
    op.drop_column("tasks", "script_approved")
    # Postgres не умеет убирать значение enum без пересоздания типа — оставляем.
