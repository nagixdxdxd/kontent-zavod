"""Smoke tests — no live services required."""
from __future__ import annotations

import os
from unittest.mock import MagicMock, patch


def test_config_loads() -> None:
    from app.config import settings

    assert settings.app_env in ("dev", "prod", "staging")
    assert settings.s3_bucket_raw
    assert settings.s3_bucket_renders


def test_models_import() -> None:
    from app.db.models import Asset, Lesson, Review, Scene, Task, User  # noqa: F401

    assert Task.__tablename__ == "tasks"
    assert User.__tablename__ == "users"
    assert Asset.__tablename__ == "assets"
    assert Scene.__tablename__ == "scenes"
    assert Lesson.__tablename__ == "lessons"
    assert Review.__tablename__ == "reviews"


def test_bot_assembles() -> None:
    from aiogram import Bot, Dispatcher
    from aiogram.fsm.storage.memory import MemoryStorage

    from app.bot.handlers import router

    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)
    # if no exception, routers assembled correctly
    assert dp


def test_s3_client_initialises_with_mock_endpoint() -> None:
    with patch("boto3.client") as mock_boto:
        mock_client = MagicMock()
        mock_client.list_buckets.return_value = {"Buckets": []}
        mock_boto.return_value = mock_client

        # re-import to trigger boto3.client call with patched version
        import importlib
        import app.storage.s3 as s3_module

        s3 = s3_module.S3Storage()
        s3.ensure_buckets()

        assert mock_client.create_bucket.call_count == 2  # kz-raw and kz-renders


def test_scene_plan_model() -> None:
    from app.agents.storyboard import ScenePlan

    sp = ScenePlan(idx=0, type="avatar", speech="Привет!", visual_prompt="", duration_sec=5.0)
    assert sp.idx == 0
    assert sp.type == "avatar"
    d = sp.model_dump()
    assert d["duration_sec"] == 5.0
