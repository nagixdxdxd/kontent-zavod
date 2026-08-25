"""Расшифровка с пословными таймингами через WhisperX на Replicate.

Нужна не ради текста, а ради ТАЙМИНГОВ: по ним видно места, где в дорожке
звучит речь, а слов нет — это и есть запинка синтеза.

Почему не `app/integrations/whisper.py`: там расшифровка для монтажа исходников
(OpenAI или ElevenLabs Scribe). Scribe не даёт границ слов, а ключа OpenAI в
проекте нет. WhisperX даёт и слова, и время, и стоит центы.
"""
from __future__ import annotations

import asyncio

import httpx
from loguru import logger

from app.config import settings
from app.integrations import replicate

# Модель сообщества — вызывается по версии, а не по имени.
VERSION = "655845d6190ef70573c669245f245892cd039df4b880a1e3a65852c09252f5cc"
API = "https://api.replicate.com/v1"


async def words(audio: bytes, filename: str = "voice.mp3",
                *, language: str = "ru") -> list[tuple[float, float, str]]:
    """Список (начало, конец, слово). Пустой список — расшифровать не вышло.

    Молчим об ошибках наружу: проверка озвучки не должна ронять сборку ролика.
    """
    if not settings.replicate_api_token:
        return []
    head = {"Authorization": f"Bearer {settings.replicate_api_token}",
            "Content-Type": "application/json"}
    try:
        async with httpx.AsyncClient(timeout=600) as client:
            url = await replicate.upload(client, audio, filename)
            r = await client.post(f"{API}/predictions", headers=head, json={
                "version": VERSION,
                "input": {"audio_file": url, "language": language,
                          "align_output": True, "batch_size": 16},
            })
            if r.status_code >= 400:
                logger.warning("whisperx: {} — {}", r.status_code, r.text[:160])
                return []
            job = r.json()["id"]
            while True:
                got = (await client.get(f"{API}/predictions/{job}", headers=head)).json()
                if got.get("status") in ("succeeded", "failed", "canceled"):
                    break
                await asyncio.sleep(4)
    except Exception as exc:  # noqa: BLE001 — проверка не важнее ролика
        logger.warning("whisperx: не ответил ({})", str(exc)[:120])
        return []

    if got.get("status") != "succeeded":
        logger.warning("whisperx: {}", str(got.get("error"))[:160])
        return []
    out = got.get("output") or {}
    return [(float(w["start"]), float(w["end"]), str(w.get("word", "")))
            for s in (out.get("segments") or []) for w in (s.get("words") or [])
            if w.get("start") is not None and w.get("end") is not None]
