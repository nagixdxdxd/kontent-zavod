"""Расшифровка через Whisper large на Replicate — когда нужна точность.

Зачем третий способ. Локальный `small` (см. `scripts/whisper_local.py`) даёт
таймкоды, но путает слова: «PDF» → «птф», «экрана» → «краба». ElevenLabs Scribe
точнее по словам, но отдаёт текст одним куском без границ реплик. Здесь — и слова,
и метки, ценой пары центов за запись.

Модель — WHISPERX, а не `openai/whisper`. Тот на нашей записи ушёл в зацикливание
(«вы можете их выделить» шесть раз подряд), потерял заглавные буквы и знаки
препинания. WhisperX — тот же large, но с фильтром тишины: 17 минут за 13 секунд,
слова и пунктуация на месте.

    python -m scripts.transcribe_replicate запись.mp3 [куда.txt]
"""
from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

import httpx
from loguru import logger

from app.config import settings
from app.integrations import replicate

# Модель сообщества — вызывается по версии, а не по имени.
VERSION = "655845d6190ef70573c669245f245892cd039df4b880a1e3a65852c09252f5cc"
API = "https://api.replicate.com/v1"


def _stamp(sec: float) -> str:
    return f"{int(sec) // 60:02d}:{int(sec) % 60:02d}"


async def main(src: Path, dest: Path) -> None:
    if not settings.replicate_api_token:
        raise SystemExit("нет REPLICATE_API_TOKEN")

    head = {"Authorization": f"Bearer {settings.replicate_api_token}",
            "Content-Type": "application/json"}
    data = src.read_bytes()
    async with httpx.AsyncClient(timeout=600) as client:
        url = await replicate.upload(client, data, src.name)
        logger.info("файл загружен: {:.1f} МБ", len(data) / 1024 / 1024)

        started = time.time()
        r = await client.post(f"{API}/predictions", headers=head, json={
            "version": VERSION,
            "input": {
                "audio_file": url,
                "language": "ru",
                # Выравнивание по словам не включаем: нужны реплики, а не
                # покадровые тайминги, и без него считается втрое быстрее.
                "align_output": False,
                "batch_size": 16,
            },
        })
        if r.status_code >= 400:
            raise SystemExit(f"replicate {r.status_code}: {r.text[:300]}")
        job = r.json()["id"]
        logger.info("задание {} поставлено", job)

        while True:
            got = (await client.get(f"{API}/predictions/{job}", headers=head)).json()
            status = got.get("status")
            if status in ("succeeded", "failed", "canceled"):
                break
            await asyncio.sleep(5)

    if status != "succeeded":
        raise SystemExit(f"расшифровка не удалась: {status} — {str(got.get('error'))[:300]}")

    out = got.get("output") or {}
    segments = out.get("segments") or []
    lines = []
    for seg in segments:
        text = " ".join(str(seg.get("text", "")).split())
        if text:
            lines.append(f"[{_stamp(float(seg.get('start', 0)))}] {text}")
    body = "\n".join(lines) or " ".join(str(out.get("transcription", "")).split())
    dest.write_text(body + "\n", "utf-8")
    print(f"готово: {dest} — реплик {len(lines)}, знаков {len(body)}, "
          f"за {time.time() - started:.0f} с")


if __name__ == "__main__":
    source = Path(sys.argv[1])
    target = Path(sys.argv[2]) if len(sys.argv) > 2 else source.with_suffix(".large.txt")
    asyncio.run(main(source, target))
