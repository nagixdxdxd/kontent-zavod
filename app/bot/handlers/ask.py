"""Команда /ask — спросить бота о продукте и получить ответ сразу.

Заказчик на созвоне: сотруднику часто нужен не ролик на тридцать минут, а одна
фраза — где производят, сколько ферментаций, что сказать клиенту. Ролик за этим
снимать дорого и долго.
"""
from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from app.agents.answer import answer_question

router = Router()


@router.message(Command("ask"))
async def cmd_ask(message: Message) -> None:
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await message.answer(
            "💬 <b>Спросить про продукт</b>\n"
            "Использование: <code>/ask ваш вопрос</code>\n"
            "Например: <code>/ask сколько ферментаций проходит кубинский лист</code>",
            parse_mode="HTML")
        return

    note = await message.answer("💬 Смотрю в материалах…")
    try:
        text = await answer_question(parts[1])
    except Exception:
        await note.edit_text("⚠️ Не смог ответить — попробуйте ещё раз через минуту.")
        raise
    await note.edit_text(text)
