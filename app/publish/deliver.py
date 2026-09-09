"""Отправка готового ролика автору задачи в личку.

Раньше бот только СООБЩАЛ, что ролик готов: «✅ Ролик готов — 108 секунд, лежит в
архиве». Сам файл никуда не уходил. Отправка была двух видов — в группу (её
заказчик просил выключить) и по команде `/archive`, о которой надо знать. Человек
получал строчку без ролика и спрашивал, где он.

Здесь готовится отправляемая копия: Telegram не примет через Bot API файл больше
50 МБ, а наш ролик на две минуты весит около ста.
"""
from __future__ import annotations

import json
from pathlib import Path

from loguru import logger

from app.config import settings
from app.montage.ffmpeg import probe, run_checked
from app.storage.s3 import storage

SEND_KEY = "tasks/{}/send.mp4"
PART_KEY = "tasks/{}/send_{}.mp4"
PARTS_KEY = "tasks/{}/send_parts.json"
# С запасом от предела Bot API в 50 МБ: контейнер и звук добавляют сверху.
_TARGET_BYTES = 42 * 1024 * 1024
_MIN_KBPS = 900
_MAX_KBPS = 6000
# Ниже этого 1080p расплывается: урок на 159 секунд ушёл заказчику одним файлом
# при 2087 кбит/с, и он написал «стал хуже генерить и очень некрасиво», хотя
# сам рендер был 137 МБ. Длинный ролик лучше отдать частями, чем мылом.
FLOOR_KBPS = 3500


def _bitrate_kbps(seconds: float) -> int:
    """Битрейт, при котором ролик влезет в предел. Звук считаем отдельно."""
    audio_kbps = 128
    room = _TARGET_BYTES * 8 / max(seconds, 1.0) / 1000 - audio_kbps
    return int(max(_MIN_KBPS, min(_MAX_KBPS, room)))


def part_count(seconds: float) -> int:
    """На сколько частей резать, чтобы каждая держала битрейт не ниже порога."""
    parts = 1
    while parts < 8 and _bitrate_kbps(seconds / parts) < FLOOR_KBPS:
        parts += 1
    return parts


async def _encode(source: Path, dest: Path, *, start: float, seconds: float,
                  kbps: int) -> bytes:
    await run_checked(
        "ffmpeg", "-y", "-v", "error", "-ss", f"{start:.3f}", "-i", str(source),
        "-t", f"{seconds:.3f}",
        "-c:v", "libx264", "-b:v", f"{kbps}k", "-maxrate", f"{int(kbps * 1.2)}k",
        "-bufsize", f"{kbps * 2}k", "-preset", "medium",
        "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(dest),
    )
    return dest.read_bytes()


async def prepare(task_id: int, source: Path) -> bool:
    """Сжать ролик под отправку и положить в хранилище. Ошибка не рушит задачу.

    Короткий ролик — один файл `send.mp4`. Длинный режется на части равной
    длины (`send_1.mp4`…), а число частей лежит в `send_parts.json`.
    """
    try:
        total = (await probe(source)).duration_sec
        parts = part_count(total)
        each = total / parts
        kbps = _bitrate_kbps(each)
        for n in range(1, parts + 1):
            dest = source.with_name(f"send_{n}.mp4" if parts > 1 else "send.mp4")
            data = await _encode(source, dest, start=(n - 1) * each, seconds=each,
                                 kbps=kbps)
            if len(data) > _TARGET_BYTES * 1.2:
                logger.warning("отправка: часть {} всё ещё {} МБ — оставляю архиву",
                               n, len(data) // 1024 // 1024)
                return False
            key = PART_KEY.format(task_id, n) if parts > 1 else SEND_KEY.format(task_id)
            storage.put(settings.s3_bucket_renders, key, data, "video/mp4")
            logger.info("отправка: копия задачи {} ({}/{}) готова, {} МБ при {} кбит/с",
                        task_id, n, parts, len(data) // 1024 // 1024, kbps)
        if parts > 1:
            storage.put(settings.s3_bucket_renders, PARTS_KEY.format(task_id),
                        json.dumps({"parts": parts}).encode(), "application/json")
        return True
    except Exception as exc:  # noqa: BLE001 — ролик уже снят, отправка не важнее
        logger.warning("отправка: копию не собрал — {}", str(exc)[:160])
        return False
