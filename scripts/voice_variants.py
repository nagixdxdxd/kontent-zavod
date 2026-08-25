"""Варианты озвучки одного текста — чтобы выбрать ухом, а не на глаз.

Заказчик: «есть запинки в голосе, то он прерывается, то не договаривает слова».
Замер по готовым роликам показал, что слова НЕ теряются (совпадение со сценарием
98–99%, пауз дольше 0.3 с всего три-четыре, и все на знаках). Значит дело в
подаче, а её надо слушать.

Скрипт синтезирует один и тот же текст в нескольких вариантах и складывает
рядом, чтобы сравнить.

    python -m scripts.voice_variants текст.txt [папка]
"""
from __future__ import annotations

import asyncio
import re
import sys
from pathlib import Path

from loguru import logger

from app.config import settings
from app.integrations.elevenlabs import _post

_BASE = "https://api.elevenlabs.io/v1"


def soften_dashes(text: str) -> str:
    """Тире — запятыми и точками.

    На тире синтез делает резкий обрыв, и это слышно как «прерывается». В
    закадровом тексте задачи 14 их шестнадцать штук на полторы тысячи знаков.
    Пояснительное тире в середине фразы заменяем запятой, тире после точки —
    убираем совсем.
    """
    text = re.sub(r"\s*[—–]\s*$", ".", text)
    text = re.sub(r"([.!?])\s*[—–]\s*", r"\1 ", text)
    return re.sub(r"\s*[—–]\s*", ", ", text)


# Что сравниваем. `speaker=narrator` в конвейере это stability 0.65 / style 0.2.
VARIANTS: dict[str, dict] = {
    "1_как_сейчас": {"voice": {"stability": 0.65, "style": 0.2, "similarity_boost": 0.75,
                               "use_speaker_boost": True}, "soften": False},
    "2_спокойнее": {"voice": {"stability": 0.85, "style": 0.0, "similarity_boost": 0.75,
                              "use_speaker_boost": True}, "soften": False},
    "3_без_тире": {"voice": {"stability": 0.65, "style": 0.2, "similarity_boost": 0.75,
                             "use_speaker_boost": True}, "soften": True},
    "4_спокойнее_без_тире": {"voice": {"stability": 0.85, "style": 0.0,
                                       "similarity_boost": 0.75, "use_speaker_boost": True},
                             "soften": True},
}


async def one(name: str, text: str, voice: dict, out: Path) -> None:
    r = await _post(
        f"{_BASE}/text-to-speech/{settings.story_voice_id}",
        {"xi-api-key": settings.elevenlabs_api_key, "Content-Type": "application/json"},
        {"text": text, "model_id": "eleven_multilingual_v2", "voice_settings": voice},
    )
    if r.status_code >= 400:
        logger.error("{}: {} — {}", name, r.status_code, r.text[:200])
        return
    out.write_bytes(r.content)
    logger.info("{}: готово, {:.0f} КБ", name, len(r.content) / 1024)


async def main(src: Path, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    text = src.read_text("utf-8").strip()
    for name, cfg in VARIANTS.items():
        body = soften_dashes(text) if cfg["soften"] else text
        await one(name, body, cfg["voice"], folder / f"{name}.mp3")
    print(f"готово: {folder}")


if __name__ == "__main__":
    source = Path(sys.argv[1])
    target = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("test_output/voice_variants")
    asyncio.run(main(source, target))
