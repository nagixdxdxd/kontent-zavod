"""Выбор формата ролика для уже заведённой задачи.

Формат решает, каким конвейером задача пойдёт, поэтому без него она не уходит
в очередь и ждёт нажатия кнопки. Здесь же команда `/format`, чтобы вернуться к
выбору позже: кнопки в старом сообщении легко потерять в переписке.
"""
from __future__ import annotations

from html import escape

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from app.bot.keyboards import FormatCallback, format_keyboard
from app.bot.labels import format_label, formats_help
from app.db.models import Task, TaskStatus, VideoFormat
from app.db.session import get_session
from app.queue.tasks import enqueue_task

router = Router()

# Переставлять формат у задачи, которая уже собирается или собрана, нельзя:
# ролик пришлось бы генерить заново за новые деньги.
_CHANGEABLE = (TaskStatus.queued, TaskStatus.failed)


@router.message(Command("format"))
async def cmd_format(message: Message) -> None:
    parts = (message.text or "").split()
    if len(parts) < 2 or not parts[1].isdigit():
        await message.answer(
            "🎬 <b>Форматы роликов</b>\n\n"
            f"{formats_help()}\n\n"
            "Формат спрашивается сам при создании задачи (/new). Поменять его у "
            "задачи, которая ещё не ушла в работу: <code>/format id</code>",
            parse_mode="HTML",
        )
        return

    task_id = int(parts[1])
    async with get_session() as session:
        task = await session.get(Task, task_id)
        if task is None:
            await message.answer(f"🤷 Задача <b>#{task_id}</b> не найдена.", parse_mode="HTML")
            return
        title, status, current = task.title, task.status, task.video_format

    if status not in _CHANGEABLE:
        await message.answer(
            f"⚠️ Задача <b>#{task_id}</b> уже в работе ({format_label(current)}), "
            "формат менять поздно — заведи новую через /new.",
            parse_mode="HTML",
        )
        return

    current_line = f"Сейчас: <b>{format_label(current)}</b>\n\n" if current else ""
    await message.answer(
        f"🎬 <b>Задача #{task_id}</b> · {escape(title[:60])}\n\n"
        f"{current_line}{formats_help()}",
        parse_mode="HTML",
        reply_markup=format_keyboard(task_id),
    )


@router.callback_query(FormatCallback.filter())
async def pick_format(query: CallbackQuery, callback_data: FormatCallback) -> None:
    try:
        video_format = VideoFormat(callback_data.video_format)
    except ValueError:
        await query.answer("Неизвестный формат", show_alert=True)
        return

    task_id = callback_data.task_id
    async with get_session() as session:
        task = await session.get(Task, task_id)
        if task is None:
            await query.answer("Задача не найдена", show_alert=True)
            return
        if task.status not in _CHANGEABLE:
            await query.answer("Задача уже в работе — формат менять поздно", show_alert=True)
            return
        first_choice = task.video_format is None
        task.video_format = video_format
        title = task.title

    # В очередь ставим только на первом выборе: повторное нажатие меняет формат,
    # но не плодит вторую задачу в очереди на тот же ролик.
    if first_choice:
        await enqueue_task(task_id)
    await query.answer(format_label(video_format))
    if query.message:
        await query.message.edit_text(
            f"✅ Задача <b>#{task_id}</b> принята в работу\n"
            f"<b>{escape(title)}</b>\n\n"
            f"🎬 Формат: <b>{format_label(video_format)}</b>\n"
            f"🕓 Статус: <i>в очереди</i>\n"
            f"🔎 Следить: <code>/status {task_id}</code>",
            parse_mode="HTML",
        )
