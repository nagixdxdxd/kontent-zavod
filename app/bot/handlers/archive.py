"""Архив готовых роликов: /archive — найти и получить снятое раньше.

Заказчик на созвоне: половина запросов повторяется, и ждать полчаса ради уже
существующего ролика бессмысленно. Ищем по заголовку и заданию, отдаём файл
из хранилища прямо в личку.
"""
from __future__ import annotations

import asyncio
import json
from html import escape

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import BufferedInputFile, CallbackQuery, Message
from loguru import logger

from app import archive
from app.bot.keyboards import ArchiveCallback, archive_keyboard
from app.bot.labels import format_label
from app.config import settings
from app.db.models import VideoFormat
from app.publish.telegram_channel import prepare_publish_parts, video_meta, video_thumb
from app.storage.s3 import storage

router = Router()

# Telegram не примет через Bot API файл больше 50 МБ — с запасом.
MAX_SEND_BYTES = 45 * 1024 * 1024


def _fmt(value: str) -> str:
    try:
        return format_label(VideoFormat(value))
    except ValueError:
        return "—"


@router.message(Command("archive"))
async def cmd_archive(message: Message) -> None:
    parts = (message.text or "").split(maxsplit=1)
    query = parts[1].strip() if len(parts) > 1 else ""

    hits = await archive.search(query)
    if not hits:
        suffix = f" по запросу «{escape(query)}»" if query else ""
        await message.answer(
            f"🗂 Готовых роликов{suffix} нет.\n"
            "Снять новый: /new — займёт около получаса.",
            parse_mode="HTML")
        return

    head = f"🗂 <b>Архив роликов</b>{f' · «{escape(query)}»' if query else ''}\n"
    lines = [head]
    for h in hits:
        lines.append(f"🎬 <b>#{h.task_id}</b> · {escape(h.title[:60])}\n"
                     f"    <i>{_fmt(h.video_format)}</i>")
    lines.append("\nНажмите кнопку — пришлю ролик сюда же.")
    await message.answer("\n".join(lines), parse_mode="HTML",
                         reply_markup=archive_keyboard([(h.task_id, h.title) for h in hits]))


async def _ready_parts(task_id: int) -> int:
    """Сколько частей уже нарезано. Перекодировать второй раз незачем."""
    try:
        raw = await asyncio.to_thread(
            storage.get, settings.s3_bucket_renders, f"tasks/{task_id}/publish_meta.json")
        meta = json.loads(raw.decode())
    except Exception:  # noqa: BLE001 — частей просто нет
        return 0
    return int(meta.get("num_parts") or len(meta.get("titles") or []) or 0)


@router.callback_query(ArchiveCallback.filter())
async def cb_send(query: CallbackQuery, callback_data: ArchiveCallback) -> None:
    task_id = callback_data.task_id
    key = await archive.render_key(task_id)
    if not key or query.message is None:
        await query.answer("Файл не нашёлся", show_alert=True)
        return
    await query.answer("Отправляю…")

    try:
        data = await asyncio.to_thread(storage.get, settings.s3_bucket_renders, key)
    except Exception as exc:  # noqa: BLE001 — хранилище не должно ронять бота
        logger.warning("archive: не достал {} — {}", key, str(exc)[:120])
        await query.message.answer(f"⚠️ Ролик #{task_id} не отдался из хранилища.")
        return

    # Телеграм не примет цельный файл больше 50 МБ. Части уже умеет готовить
    # публикация в группу — переиспользуем её, чтобы человек всё равно получил
    # ролик, а не отписку «смотрите в группе».
    if len(data) > MAX_SEND_BYTES:
        ready = await _ready_parts(task_id)
        if ready:
            note = await query.message.answer(f"🎬 Ролик #{task_id} · {ready} частей, отправляю…")
            parts = ready
        else:
            note = await query.message.answer(
                f"🎬 Ролик #{task_id} весит {len(data) // 1024 // 1024} МБ — "
                "готовлю к отправке, около минуты.")
            try:
                parts = await prepare_publish_parts(task_id)
            except Exception:
                logger.exception("archive: не нарезал #{}", task_id)
                await note.edit_text(f"⚠️ Ролик #{task_id} не удалось подготовить к отправке.")
                return
            await note.edit_text(f"🎬 Ролик #{task_id} · {parts} частей, отправляю…")

        for i in range(1, parts + 1):
            chunk = await asyncio.to_thread(
                storage.get, settings.s3_bucket_renders, f"tasks/{task_id}/publish_part_{i}.mp4")
            logger.info("archive: отправляю #{} часть {}/{} — {} байт",
                        task_id, i, parts, len(chunk))
            w, h, dur = await asyncio.to_thread(video_meta, chunk)
            thumb = await asyncio.to_thread(video_thumb, chunk)
            await query.message.answer_video(
                BufferedInputFile(chunk, filename=f"lesson_{task_id}_{i}.mp4"),
                caption=f"🎬 <b>#{task_id}</b> · часть {i}/{parts}",
                parse_mode="HTML", supports_streaming=True,
                thumbnail=BufferedInputFile(thumb, filename=f"thumb_{i}.jpg"),
                width=w, height=h, duration=dur)
            logger.info("archive: часть {}/{} задачи #{} ушла", i, parts, task_id)
        await note.edit_text(f"🎬 Ролик #{task_id} отправлен · {parts} частей")
        return

    w, h, dur = await asyncio.to_thread(video_meta, data)
    thumb = await asyncio.to_thread(video_thumb, data)
    await query.message.answer_video(
        BufferedInputFile(data, filename=f"lesson_{task_id}.mp4"),
        caption=f"🎬 <b>#{task_id}</b> · из архива",
        parse_mode="HTML", supports_streaming=True,
        thumbnail=BufferedInputFile(thumb, filename="thumb.jpg"),
        width=w, height=h, duration=dur)
