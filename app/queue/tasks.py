from __future__ import annotations

import arq
from loguru import logger

from app.config import settings


async def enqueue_task(task_id: int) -> None:
    redis = await arq.create_pool(arq.connections.RedisSettings.from_dsn(settings.redis_url))
    await redis.enqueue_job("process_task", task_id)
    await redis.aclose()
    logger.info("Enqueued task_id={}", task_id)
