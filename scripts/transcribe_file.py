"""Расшифровка записи встречи в текст с временными метками.

Провайдер выбирается сам: OpenAI Whisper по ключу, иначе ElevenLabs Scribe
через прокси (он же используется для синтеза речи).

    python -m scripts.transcribe_file запись.mp3 [куда.txt]
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from app.integrations import whisper


def _stamp(sec: float) -> str:
    return f"{int(sec) // 60:02d}:{int(sec) % 60:02d}"


async def main(src: Path, dest: Path) -> None:
    data = src.read_bytes()
    print(f"{src.name}: {len(data) / 1024 / 1024:.1f} МБ, расшифровываю…")
    got = await whisper.transcribe_words(data, filename=src.name)

    lines = []
    for seg in got.segments:
        text = " ".join(seg.text.split())
        if text:
            lines.append(f"[{_stamp(seg.start)}] {text}")
    body = "\n".join(lines) if lines else " ".join(got.text.split())
    dest.write_text(body + "\n", "utf-8")
    print(f"готово: {dest} — {len(body)} знаков, реплик {len(lines)}")


if __name__ == "__main__":
    source = Path(sys.argv[1])
    target = Path(sys.argv[2]) if len(sys.argv) > 2 else source.with_suffix(".txt")
    asyncio.run(main(source, target))
