from __future__ import annotations

from html import escape

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from app.bot.keyboards import format_keyboard
from app.bot.labels import formats_help
from app.bot.users import ensure_user
from app.db.models import Task, TaskKind
from app.db.session import get_session

router = Router()


@router.message(Command("draft"))
async def cmd_draft(message: Message) -> None:
    if message.from_user is None:
        return

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await message.answer(
            "✍️ <b>Задача с готовым сценарием</b>\n"
            "Использование: <code>/draft текст сценария</code>",
            parse_mode="HTML",
        )
        return

    text = parts[1].strip()
    title = text[:60] + ("…" if len(text) > 60 else "")

    user_id = await ensure_user(message.from_user)
    async with get_session() as session:
        task = Task(
            created_by_user_id=user_id,
            kind=TaskKind.draft,
            title=title,
            brief_text=text,
        )
        session.add(task)
        await session.flush()
        task_id = task.id

    await message.answer(
        f"📥 Сценарий <b>#{task_id}</b> заведён\n"
        f"<b>{escape(title)}</b>\n\n"
        f"🎬 <b>Каким форматом снимаем?</b>\n\n{formats_help()}",
        parse_mode="HTML",
        reply_markup=format_keyboard(task_id),
    )
