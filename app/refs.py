"""Исходники заказчика из панели → промпты и кадры конвейера.

Созвон 24.08: «банка то наша, то из подворотни». Заказчик заливает фото своей
продукции и текстовые пометки во вкладку «Исходники» на панели, а сценарист и
художник обязаны их учитывать. Это единственное место, которое читает
ref_items для генерации: подписи уходят в product_context, фото — референсами
в картиночную модель.

Кэш на пять минут: ролик — это десяток кадров подряд, и дёргать базу с S3 на
каждый кадр незачем; свежезалитое подхватится со следующей задачи.
"""
from __future__ import annotations

import asyncio
import time

from loguru import logger
from sqlalchemy import select

from app.config import settings
from app.db.models import RefItem
from app.db.session import get_session
from app.storage.s3 import storage

_CACHE_TTL = 300.0
_MAX_NOTES = 20
# Nano Banana разводит внимание на каждый референс: больше горсти — и банка
# снова «из подворотни». Берём самые свежие, они же самые актуальные.
_MAX_IMAGES = 4
# Телефонные исходники по 40 МБ в промпт не тащим — аплоад в провайдера
# дольше, чем сама генерация.
_MAX_IMAGE_BYTES = 8 * 1024 * 1024

_CACHE: dict[str, object] = {"at": 0.0, "notes": [], "images": []}


async def _fresh() -> tuple[list[str], list[bytes]]:
    if time.time() - float(_CACHE["at"]) < _CACHE_TTL:
        return _CACHE["notes"], _CACHE["images"]  # type: ignore[return-value]
    try:
        async with get_session() as session:
            items = (await session.execute(
                select(RefItem).order_by(RefItem.created_at.desc()).limit(50)
            )).scalars().all()
    except Exception as exc:  # noqa: BLE001 — без исходников конвейер живёт дальше
        logger.warning("refs: база исходников недоступна: {}", exc)
        return [], []

    notes: list[str] = []
    images: list[bytes] = []
    for item in items:
        note = item.caption.strip()
        if note:
            notes.append(f"[{item.category}] {note}" if item.category else note)
        if (
            item.s3_key
            and (item.mime or "").startswith("image/")
            and len(images) < _MAX_IMAGES
            and 0 < item.size_bytes <= _MAX_IMAGE_BYTES
        ):
            try:
                images.append(
                    await asyncio.to_thread(storage.get, settings.s3_bucket_raw, item.s3_key)
                )
            except Exception as exc:  # noqa: BLE001 — один битый файл не роняет задачу
                logger.warning("refs: файл {} не скачался: {}", item.s3_key, exc)

    _CACHE.update({"at": time.time(), "notes": notes[:_MAX_NOTES], "images": images})
    if notes or images:
        logger.info("refs: в контекст ушло {} пометок и {} фото", len(notes), len(images))
    return _CACHE["notes"], _CACHE["images"]  # type: ignore[return-value]


async def notes_block() -> str:
    """Текстовый блок в product_context сценариста. Пусто, если исходников нет."""
    notes, _ = await _fresh()
    if not notes:
        return ""
    return (
        "\n\n# Материалы от заказчика (вкладка «Исходники» на панели) — "
        "приоритетные факты о продукте, важнее общей базы\n\n"
        + "\n".join(f"- {n}" for n in notes)
    )


async def image_refs() -> list[bytes]:
    """Фото продукции от заказчика — референсы для кадров с товаром."""
    _, images = await _fresh()
    return list(images)
