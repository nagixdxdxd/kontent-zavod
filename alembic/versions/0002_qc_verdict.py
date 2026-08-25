"""qc verdict columns + qc_report asset kind

Revision ID: 0002
Revises: 0001
Create Date: 2026-05-15 04:45:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: Union[str, None] = "0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "tasks",
        sa.Column("qc_passed", sa.Boolean(), nullable=True),
    )
    op.add_column(
        "tasks",
        sa.Column("qc_score", sa.Float(), nullable=True),
    )
    op.add_column(
        "tasks",
        sa.Column("qc_json", sa.JSON(), nullable=True),
    )
    op.execute("ALTER TYPE assetkind ADD VALUE IF NOT EXISTS 'qc_report'")


def downgrade() -> None:
    op.drop_column("tasks", "qc_json")
    op.drop_column("tasks", "qc_score")
    op.drop_column("tasks", "qc_passed")
    # Postgres не умеет удалять значения enum без пересоздания типа.
    # Оставляем 'qc_report' в типе — это безопасно: значение не используется после downgrade.
