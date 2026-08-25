"""video format per task

Revision ID: 0003
Revises: 0002
Create Date: 2026-08-13 00:00:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: Union[str, None] = "0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ENUM = sa.Enum("story", "dialog", name="videoformat")


def upgrade() -> None:
    _ENUM.create(op.get_bind(), checkfirst=True)
    op.add_column("tasks", sa.Column("video_format", _ENUM, nullable=True))
    # Задачи, заведённые до появления выбора, доигрываются форматом по умолчанию.
    op.execute("UPDATE tasks SET video_format = 'story' WHERE video_format IS NULL")


def downgrade() -> None:
    op.drop_column("tasks", "video_format")
    _ENUM.drop(op.get_bind(), checkfirst=True)
