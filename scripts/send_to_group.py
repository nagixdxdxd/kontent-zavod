"""Отправить готовый файл в группу — с обложкой и правильными пропорциями.

Нужно для показов вне конвейера: примеры моделей, пробные версии озвучки,
сравнения. Обычная публикация умеет только задачи из базы, а тут файл на диске.

Размеры кадра и обложку передаём обязательно: без них Телеграм рисует превью
квадратом и обрезает картинку по бокам.

    python -m scripts.send_to_group файл.mp4 "подпись" [ещё.mp4 "подпись" …]
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.types import BufferedInputFile
from loguru import logger

from app.config import settings
from app.publish.telegram_channel import video_meta, video_thumb


async def main(pairs: list[tuple[Path, str]]) -> None:
    if not settings.telegram_channel_id:
        raise SystemExit("не задан TELEGRAM_CHANNEL_ID")
    # Таймаут по умолчанию 60 секунд: ролик на десятки мегабайт не успевает.
    bot = Bot(token=settings.telegram_bot_token, session=AiohttpSession(timeout=600),
              default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    try:
        for path, caption in pairs:
            data = path.read_bytes()
            w, h, dur = await asyncio.to_thread(video_meta, data)
            thumb = await asyncio.to_thread(video_thumb, data)
            msg = await bot.send_video(
                chat_id=settings.telegram_channel_id,
                video=BufferedInputFile(data, filename=path.name),
                thumbnail=BufferedInputFile(thumb, filename="thumb.jpg"),
                caption=caption, parse_mode="HTML", supports_streaming=True,
                width=w, height=h, duration=dur,
            )
            logger.info("отправлено {} — сообщение {} ({}x{}, {}с)",
                        path.name, msg.message_id, w, h, dur)
    finally:
        await bot.session.close()


if __name__ == "__main__":
    args = sys.argv[1:]
    if len(args) < 2 or len(args) % 2:
        raise SystemExit("нужны пары: файл «подпись»")
    asyncio.run(main([(Path(args[i]), args[i + 1]) for i in range(0, len(args), 2)]))
