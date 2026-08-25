"""Отправка готового ролика автору задачи в личку.

Раньше бот только СООБЩАЛ, что ролик готов: «✅ Ролик готов — 108 секунд, лежит в
архиве». Сам файл никуда не уходил. Отправка была двух видов — в группу (её
заказчик просил выключить) и по команде `/archive`, о которой надо знать. Человек
получал строчку без ролика и спрашивал, где он.

Здесь готовится отправляемая копия: Telegram не примет через Bot API файл больше
50 МБ, а наш ролик на две минуты весит около ста.
"""
from __future__ import annotations

from pathlib import Path

from loguru import logger

from app.config import settings
from app.montage.ffmpeg import probe, run_checked
from app.storage.s3 import storage

SEND_KEY = "tasks/{}/send.mp4"
# С запасом от предела Bot API в 50 МБ: контейнер и звук добавляют сверху.
_TARGET_BYTES = 42 * 1024 * 1024
_MIN_KBPS = 900
_MAX_KBPS = 4000


def _bitrate_kbps(seconds: float) -> int:
    """Битрейт, при котором ролик влезет в предел. Звук считаем отдельно."""
    audio_kbps = 128
    room = _TARGET_BYTES * 8 / max(seconds, 1.0) / 1000 - audio_kbps
    return int(max(_MIN_KBPS, min(_MAX_KBPS, room)))


async def prepare(task_id: int, source: Path) -> bool:
    """Сжать ролик под отправку и положить в хранилище. Ошибка не рушит задачу."""
    try:
        seconds = (await probe(source)).duration_sec
        dest = source.with_name("send.mp4")
        kbps = _bitrate_kbps(seconds)
        await run_checked(
            "ffmpeg", "-y", "-v", "error", "-i", str(source),
            "-c:v", "libx264", "-b:v", f"{kbps}k", "-maxrate", f"{int(kbps * 1.2)}k",
            "-bufsize", f"{kbps * 2}k", "-preset", "medium",
            "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(dest),
        )
        data = dest.read_bytes()
        if len(data) > _TARGET_BYTES * 1.2:
            logger.warning("отправка: копия всё ещё {} МБ — оставляю архиву",
                           len(data) // 1024 // 1024)
            return False
        storage.put(settings.s3_bucket_renders, SEND_KEY.format(task_id), data, "video/mp4")
        logger.info("отправка: копия задачи {} готова, {} МБ при {} кбит/с",
                    task_id, len(data) // 1024 // 1024, kbps)
        return True
    except Exception as exc:  # noqa: BLE001 — ролик уже снят, отправка не важнее
        logger.warning("отправка: копию не собрал — {}", str(exc)[:160])
        return False
