"""Озвучка итога комиксной минуты v13: как ответить на возражение «дорого».

Текст одобрен заказчиком 01.10. Каждая строка — отдельный дубль, чтобы на
карточке строка появлялась ровно со своим словом (см. `broll/build_outro.py`).

    python -m scripts.comic_outro_voice
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from loguru import logger

from app.config import settings
from app.voice import speak

OUT = Path("test_output/comic_styles/outro")

LINES = {
    "c0": "Владелец говорит: дорого. Отвечай так.",
    "c1": "Считай не килограмм, а чашу.",
    "c2": "Восемь грамм против двадцати трёх.",
    "c3": "Чаша Вэ-Тэ-О дешевле: двести сорок восемь рублей против двухсот девяноста девяти.",
    "c4": "С килограмма прибыль втрое выше.",
    "c5": "И это не замена линейке, а премиум для самых платёжеспособных гостей.",
}


async def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name, text in LINES.items():
        dest = OUT / f"{name}.mp3"
        if dest.exists():
            continue
        dest.write_bytes(await speak(text, settings.story_voice_id, speaker="narrator"))
        logger.info("итог {} озвучен", name)


if __name__ == "__main__":
    asyncio.run(main())
