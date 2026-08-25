"""End-to-end test runner — bypass Telegram, run one task through the pipeline.

Usage:
    python -m scripts.seed_test_task            # default brief
    python -m scripts.seed_test_task --brief "Возражение про сертификат органик у премиум-лаунджа"

Assumes docker stack (postgres/redis/minio/remotion) and an arq worker are running.
"""
from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from loguru import logger
from sqlalchemy import select

from app.config import settings
from app.db.models import Task, TaskKind, TaskStatus, User, UserRole, VideoFormat
from app.db.session import get_session
from app.queue.tasks import enqueue_task
from app.storage.s3 import storage

_DEFAULT_BRIEF = (
    "Возражение: 'У вас же нет сертификата на органик'. "
    "Контекст: премиум-лаундж в Москве, средний чек высокий. "
    "Что отвечать? Нужен 90-секундный разбор с фактом-якорем."
)
_POLL_INTERVAL_SEC = 5
_POLL_TIMEOUT_SEC = 5400  # 90 min — matches arq worker job_timeout headroom


async def _ensure_user() -> int:
    async with get_session() as session:
        user = (
            await session.execute(select(User).where(User.tg_id == 0))
        ).scalar_one_or_none()
        if user is None:
            user = User(tg_id=0, username="seed-test", role=UserRole.admin)
            session.add(user)
            await session.flush()
        return user.id


async def _create_task(
    user_id: int, brief: str, title: str, video_format: VideoFormat | None
) -> int:
    async with get_session() as session:
        task = Task(
            created_by_user_id=user_id,
            kind=TaskKind.brief,
            title=title,
            brief_text=brief,
            video_format=video_format,
        )
        session.add(task)
        await session.flush()
        return task.id


async def _poll(task_id: int) -> tuple[TaskStatus, dict | None, bool | None, float | None]:
    deadline = asyncio.get_event_loop().time() + _POLL_TIMEOUT_SEC
    last: TaskStatus | None = None
    while asyncio.get_event_loop().time() < deadline:
        async with get_session() as session:
            task = await session.get(Task, task_id)
            if task is None:
                raise RuntimeError(f"task {task_id} disappeared")
            status = task.status
            err = task.error
            qc_json = task.qc_json
            qc_passed = task.qc_passed
            qc_score = task.qc_score
        if status != last:
            logger.info("task_id={} status={}", task_id, status.value)
            last = status
        if status in (TaskStatus.review, TaskStatus.approved, TaskStatus.published):
            return status, qc_json, qc_passed, qc_score
        if status == TaskStatus.failed:
            raise RuntimeError(f"task failed: {err}")
        await asyncio.sleep(_POLL_INTERVAL_SEC)
    raise TimeoutError(f"task {task_id} did not reach review in {_POLL_TIMEOUT_SEC}s")


def _download_render(task_id: int) -> Path:
    out_dir = Path("test_output")
    out_dir.mkdir(exist_ok=True)
    out_path = out_dir / f"{task_id}.mp4"
    data = storage.get(settings.s3_bucket_renders, f"tasks/{task_id}/render.mp4")
    out_path.write_bytes(data)
    return out_path


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--brief", default=_DEFAULT_BRIEF)
    parser.add_argument("--title", default="Тестовый ролик WTO")
    parser.add_argument(
        "--format", choices=[f.value for f in VideoFormat], default=None,
        help="формат ролика; без него задача идёт прежней веткой PIPELINE_MODE",
    )
    args = parser.parse_args()
    video_format = VideoFormat(args.format) if args.format else None

    logger.info("Ensuring S3 buckets...")
    storage.ensure_buckets()

    logger.info("Ensuring seed user...")
    user_id = await _ensure_user()

    logger.info("Creating task...")
    task_id = await _create_task(user_id, args.brief, args.title, video_format)
    logger.info("Created task_id={} (format={})", task_id, args.format or "по PIPELINE_MODE")

    logger.info("Enqueueing task...")
    await enqueue_task(task_id)

    logger.info("Polling for review (timeout {}s)...", _POLL_TIMEOUT_SEC)
    status, qc_json, qc_passed, qc_score = await _poll(task_id)
    logger.info("Task reached status={}", status.value)

    if qc_json is None:
        logger.warning("QC verdict missing — pipeline may have skipped QC step")
    else:
        verdict = "PASS" if qc_passed else "FAIL"
        logger.info("QC verdict: {} (score={})", verdict, qc_score)
        issues = qc_json.get("issues") or []
        if issues:
            logger.warning("QC issues ({}):", len(issues))
            for i, issue in enumerate(issues, 1):
                logger.warning("  {}. {}", i, issue)
        rec = qc_json.get("recommendation")
        if rec:
            logger.info("QC recommendation: {}", rec)

    try:
        out = _download_render(task_id)
        logger.info("Render downloaded: {} ({} bytes)", out, out.stat().st_size)
    except Exception as exc:
        logger.warning("Could not download render: {}", exc)


if __name__ == "__main__":
    asyncio.run(main())
