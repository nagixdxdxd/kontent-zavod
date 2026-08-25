"""initial schema

Revision ID: 0001
Revises:
Create Date: 2026-05-12 00:00:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("tg_id", sa.BigInteger(), nullable=False),
        sa.Column("username", sa.String(64), nullable=True),
        sa.Column(
            "role",
            sa.Enum("admin", "operator", "owner", name="userrole"),
            nullable=False,
            server_default="operator",
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tg_id"),
    )
    op.create_index("ix_users_tg_id", "users", ["tg_id"])

    op.create_table(
        "tasks",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("created_by_user_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.Enum("draft", "raw", "brief", name="taskkind"), nullable=False),
        sa.Column(
            "status",
            sa.Enum("queued", "in_progress", "review", "approved", "rejected", "published", "failed", name="taskstatus"),
            nullable=False,
            server_default="queued",
        ),
        sa.Column("title", sa.String(256), nullable=False),
        sa.Column("brief_text", sa.Text(), nullable=True),
        sa.Column("source_asset_id", sa.Integer(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"]),
    )

    op.create_table(
        "assets",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("task_id", sa.Integer(), nullable=False),
        sa.Column(
            "kind",
            sa.Enum(
                "source_text", "source_audio", "source_video", "script", "scene_plan",
                "voice", "avatar", "broll", "render", "cover",
                name="assetkind",
            ),
            nullable=False,
        ),
        sa.Column("s3_key", sa.String(512), nullable=False),
        sa.Column("mime", sa.String(128), nullable=False, server_default="application/octet-stream"),
        sa.Column("meta_json", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.id"]),
    )

    # Now that assets table exists, add FK from tasks.source_asset_id
    op.create_foreign_key("fk_tasks_source_asset_id", "tasks", "assets", ["source_asset_id"], ["id"])

    op.create_table(
        "scenes",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("task_id", sa.Integer(), nullable=False),
        sa.Column("idx", sa.Integer(), nullable=False),
        sa.Column("plan_json", sa.JSON(), nullable=True),
        sa.Column("voice_asset_id", sa.Integer(), nullable=True),
        sa.Column("avatar_asset_id", sa.Integer(), nullable=True),
        sa.Column("broll_asset_id", sa.Integer(), nullable=True),
        sa.Column(
            "status",
            sa.Enum("pending", "done", "failed", name="scenestatus"),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.id"]),
        sa.ForeignKeyConstraint(["voice_asset_id"], ["assets.id"]),
        sa.ForeignKeyConstraint(["avatar_asset_id"], ["assets.id"]),
        sa.ForeignKeyConstraint(["broll_asset_id"], ["assets.id"]),
    )

    op.create_table(
        "lessons",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("task_id", sa.Integer(), nullable=False),
        sa.Column("channel_message_id", sa.BigInteger(), nullable=True),
        sa.Column("test_url", sa.String(512), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("task_id"),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.id"]),
    )

    op.create_table(
        "reviews",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("task_id", sa.Integer(), nullable=False),
        sa.Column("reviewer_user_id", sa.Integer(), nullable=False),
        sa.Column(
            "verdict",
            sa.Enum("approved", "rework", "rejected", name="reviewverdict"),
            nullable=False,
        ),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.id"]),
        sa.ForeignKeyConstraint(["reviewer_user_id"], ["users.id"]),
    )


def downgrade() -> None:
    op.drop_table("reviews")
    op.drop_table("lessons")
    op.drop_table("scenes")
    op.drop_constraint("fk_tasks_source_asset_id", "tasks", type_="foreignkey")
    op.drop_table("assets")
    op.drop_table("tasks")
    op.drop_index("ix_users_tg_id", "users")
    op.drop_table("users")
    op.execute("DROP TYPE IF EXISTS reviewverdict")
    op.execute("DROP TYPE IF EXISTS scenestatus")
    op.execute("DROP TYPE IF EXISTS assetkind")
    op.execute("DROP TYPE IF EXISTS taskstatus")
    op.execute("DROP TYPE IF EXISTS taskkind")
    op.execute("DROP TYPE IF EXISTS userrole")
