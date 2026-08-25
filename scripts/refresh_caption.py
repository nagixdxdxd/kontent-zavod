"""Обновить подпись у уже опубликованного в группе урока.

Нужно, когда ссылка на тест появилась (или изменилась) после публикации:
перезаливать видео ради подписи незачем — Телеграм умеет править её на месте.

    python -m scripts.refresh_caption 29
"""
from __future__ import annotations

import asyncio
import sys

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from sqlalchemy import select

from app.config import settings
from app.db.models import Lesson, Task
from app.db.session import get_session
from app.publish.telegram_channel import test_link


async def one(bot: Bot, task_id: int) -> None:
    async with get_session() as session:
        task = await session.get(Task, task_id)
        lesson = (
            await session.execute(select(Lesson).where(Lesson.task_id == task_id))
        ).scalar_one_or_none()

    if task is None or lesson is None or not lesson.channel_message_id:
        print(f"#{task_id}: в группе не публиковался")
        return

    url = await test_link(bot, task_id)
    caption = f"<b>{task.title}</b>"
    if url:
        caption += f'\n\n📝 <a href="{url}">Пройти тест</a>'
    await bot.edit_message_caption(
        chat_id=settings.telegram_channel_id,
        message_id=lesson.channel_message_id,
        caption=caption,
        parse_mode="HTML",
    )
    async with get_session() as session:
        row = (
            await session.execute(select(Lesson).where(Lesson.task_id == task_id))
        ).scalar_one_or_none()
        if row is not None:
            row.test_url = url or None
    print(f"#{task_id}: подпись обновлена, ссылка: {url or 'нет'}")


async def main(ids: list[int]) -> None:
    bot = Bot(token=settings.telegram_bot_token,
              default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    try:
        for task_id in ids:
            await one(bot, task_id)
    finally:
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main([int(a) for a in sys.argv[1:]] or [29]))
