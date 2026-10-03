from __future__ import annotations

import arq
from arq.connections import RedisSettings
from loguru import logger

from app.config import settings
from app.db.models import Asset, AssetKind, Task, VideoFormat
from app.db.session import get_session
from app.pipelines.dialog import run_dialog_pipeline
from app.pipelines.montage import run_montage
from app.pipelines.story import run_story_pipeline
from app.pipelines.talkinghead import run_talkinghead
from app.pipelines.twoshot_pipeline import run_twoshot_pipeline
from app.pipelines.video import run_pipeline


async def _has_footage(task_id: int) -> bool:
    """Видео-исходник в задаче = монтаж, а не генерация с нуля."""
    async with get_session() as session:
        task = await session.get(Task, task_id)
        if task is None or not task.source_asset_id:
            return False
        asset = await session.get(Asset, task.source_asset_id)
        return bool(asset and asset.kind == AssetKind.source_video)


async def _video_format(task_id: int) -> VideoFormat | None:
    async with get_session() as session:
        task = await session.get(Task, task_id)
        return task.video_format if task else None


async def _dispatch(task_id: int) -> None:
    if await _has_footage(task_id):
        await run_montage(task_id)
        return

    # Формат выбирает заказчик кнопкой в боте, и он же определяет весь конвейер.
    # Задачи без формата (заведённые до его появления) доигрываются прежними
    # ветками по PIPELINE_MODE.
    video_format = await _video_format(task_id)
    if video_format == VideoFormat.story:
        await run_story_pipeline(task_id)
    elif video_format == VideoFormat.dialog:
        await run_dialog_pipeline(task_id)
    elif settings.pipeline_mode == "talkinghead":
        await run_talkinghead(task_id)
    elif settings.pipeline_mode == "twoshot":
        await run_twoshot_pipeline(task_id)
    else:
        await run_pipeline(task_id)


async def process_task(ctx: dict, task_id: int) -> None:
    logger.info("Worker picked up task_id={} (mode={})", task_id, settings.pipeline_mode)
    await _dispatch(task_id)


async def rerun_from_stage(ctx: dict, task_id: int, stage: str) -> None:
    # TODO(week-2): реальный resume по стадиям. Сейчас перезапуск всегда с начала.
    logger.info("Rerun task_id={} (stage={} ignored, full restart)", task_id, stage)
    await _dispatch(task_id)


class WorkerSettings:
    functions = [process_task, rerun_from_stage]
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    max_jobs = 4
    job_timeout = 10800  # 3h — covers provider queue stalls + first Remotion run (Chrome download)
