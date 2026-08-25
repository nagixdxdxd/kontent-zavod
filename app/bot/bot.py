from __future__ import annotations

import asyncio

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand
from loguru import logger

from app.bot.dashboard import start_dashboard
from app.bot.handlers import router
from app.config import settings
from app.publish.progress import subscribe_progress_loop
from app.publish.telegram_channel import subscribe_publish_loop
from app.storage.s3 import storage

BOT_COMMANDS = [
    BotCommand(command="new", description="📝 Новая задача"),
    BotCommand(command="draft", description="✍️ Задача с готовым сценарием"),
    BotCommand(command="format", description="🎬 Формат ролика: история или диалог"),
    BotCommand(command="ask", description="💬 Спросить про продукт"),
    BotCommand(command="script", description="📄 Сценарий задачи на согласование"),
    BotCommand(command="balance", description="💳 Остатки на счетах"),
    BotCommand(command="queue", description="📋 Очередь задач"),
    BotCommand(command="status", description="🔎 Статус задачи по ID"),
    BotCommand(command="retry", description="🔁 Продолжить остановленную задачу"),
    BotCommand(command="archive", description="🗂 Поиск по архиву уроков"),
    BotCommand(command="test", description="📝 Пройти тест по уроку"),
    BotCommand(command="mytests", description="📊 Мои результаты тестов"),
    BotCommand(command="help", description="ℹ️ Справка"),
]

BOT_DESCRIPTION = (
    "Контент-завод — фабрика коротких учебных роликов WTO.\n"
    "Присылай задачу или готовый сценарий — соберу ролик с озвучкой "
    "и аватаром, проведу через проверку и опубликую."
)

BOT_SHORT_DESCRIPTION = "Фабрика учебных видеороликов WTO: сценарий → монтаж → публикация."


async def main() -> None:
    storage.ensure_buckets()

    # Таймаут по умолчанию у aiogram — 60 секунд на запрос. Ролик на десятки
    # мегабайт за минуту выгрузиться не успевает: запрос обрывался, и человек,
    # нажав кнопку в архиве, не получал ничего (поймали на живой проверке).
    bot = Bot(
        token=settings.telegram_bot_token,
        session=AiohttpSession(timeout=600),
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)

    await bot.set_my_commands(BOT_COMMANDS)
    try:
        await bot.set_my_description(BOT_DESCRIPTION)
        await bot.set_my_short_description(BOT_SHORT_DESCRIPTION)
    except Exception as exc:
        logger.warning("Failed to set bot description: {}", exc)

    stop_event = asyncio.Event()
    subscriber_task = asyncio.create_task(subscribe_publish_loop(bot, stop_event))
    # Трансляция хода работы автору задачи: воркер кладёт строки в редис.
    progress_task = asyncio.create_task(subscribe_progress_loop(bot, stop_event))

    try:
        dashboard_runner = await start_dashboard()
    except Exception as exc:
        logger.warning("Failed to start dashboard: {}", exc)
        dashboard_runner = None

    logger.info("Bot starting polling…")
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        stop_event.set()
        subscriber_task.cancel()
        progress_task.cancel()
        for t in (subscriber_task, progress_task):
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        if dashboard_runner is not None:
            await dashboard_runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
