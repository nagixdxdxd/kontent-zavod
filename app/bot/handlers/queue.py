from __future__ import annotations

from html import escape

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message
from sqlalchemy import select

from app.bot.labels import FORMAT_LABELS, status_icon
from app.db.models import Task
from app.db.session import get_session

router = Router()


@router.message(Command("queue"))
async def cmd_queue(message: Message) -> None:
    async with get_session() as session:
        tasks = (
            await session.execute(
                select(Task).order_by(Task.created_at.desc()).limit(10)
            )
        ).scalars().all()

    if not tasks:
        await message.answer("📋 Очередь пуста — пришли /new, чтобы добавить задачу.")
        return

    lines = ["📋 <b>Последние задачи</b>\n"]
    for t in tasks:
        title = escape(t.title[:50])
        # Значок формата отделяет «истории» от «диалогов» на беглый взгляд,
        # а «⏳» помечает задачи, которые ждут выбора и потому стоят на месте.
        mark = FORMAT_LABELS[t.video_format].split()[0] if t.video_format else "⏳"
        lines.append(f"{status_icon(t.status)} {mark} <b>#{t.id}</b> · {title}")

    lines.append("\n🔎 Подробнее: <code>/status id</code>")
    await message.answer("\n".join(lines), parse_mode="HTML")
