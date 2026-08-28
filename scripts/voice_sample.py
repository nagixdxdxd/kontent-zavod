"""Прослушка кандидатов на голос диалога: одна реплика — всеми голосами.

ElevenLabs с рабочей машины гео-блокируется, поэтому запуск — на сервере,
куда каталог смонтирован в контейнер:

    docker compose exec -T worker python scripts/voice_sample.py

Результат — test_output/voice_samples/<имя>.mp3. Текст идёт через for_speech:
слышно и тембр, и то, как голос держится на ударениях и цифрах словами.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from app.integrations import elevenlabs
from app.voice_text import for_speech

# Реплика в боевом стиле формата: и «маржа», и цена словами — то, на чём
# голоса обычно и спотыкаются.
TEXT = ("Давайте разберём маржу. Баночку двадцать грамм вы покупаете "
        "за шестьсот двадцать шесть рублей.")

VOICES = {
    "01-Gogi-сейчас-амбассадор": "XNrB7jz2HCkpU5yK08kP",
    "02-Doc-сейчас-наставник": "fng3xojnahJ5tKVqrRQJ",
    "03-WTO-Anton": "TpZlRcB7rTBboAYWa2DC",
    "04-WTO-Vladimir": "2yWzeFFP9bP0WcgRi1jx",
    "05-WTO-Mikhail": "a2cWmGM4AUuNsHwInFjF",
    "06-WTO-Narrator": "SjKr3rck4IUb2jrMQdC8",
    "07-Artem-Lebedev": "rQOBu7YxCDxGiFdTm28w",
    "08-Denis": "0BcDz9UPwL3MpsnTeUlO",
    "09-Alex-Diachenko": "xdADm9fX0hNasTe0AGW0",
}

OUT = Path("test_output/voice_samples")


async def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    text = for_speech(TEXT)
    print("текст с ударениями:", text)
    for name, voice_id in VOICES.items():
        dest = OUT / f"{name}.mp3"
        if dest.exists():
            print("есть уже:", dest)
            continue
        data = await elevenlabs.synthesize(text, voice_id)
        dest.write_bytes(data)
        print("ok", dest, len(data), "bytes")


if __name__ == "__main__":
    asyncio.run(main())
