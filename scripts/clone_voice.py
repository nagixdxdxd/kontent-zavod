"""Клонирование голоса из видео заказчика в ElevenLabs + пробная озвучка.

    python -m scripts.clone_voice <sample.wav> [имя]
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import httpx

from app.config import settings

_BASE = "https://api.elevenlabs.io/v1"

TEST_TEXT = (
    "WTO — это табак, который делают люди, влюблённые в своё дело. "
    "Сегодня покажем, как правильно забивать чашу: пушисто, вровень с бортиком, "
    "без лишнего усилия — тогда дым будет густым, а вкус чистым."
)


async def _post(url: str, **kwargs) -> httpx.Response:
    """Прокси первым, при отказе — напрямую (как app/integrations/elevenlabs.py)."""
    proxy = settings.elevenlabs_proxy or None
    if proxy:
        try:
            async with httpx.AsyncClient(timeout=180.0, proxy=proxy) as client:
                return await client.post(url, **kwargs)
        except httpx.TransportError as exc:
            print(f"proxy failed ({str(exc)[:80]}), trying direct")
    async with httpx.AsyncClient(timeout=180.0) as client:
        return await client.post(url, **kwargs)


async def main() -> None:
    sample = Path(sys.argv[1])
    name = sys.argv[2] if len(sys.argv) > 2 else "WTO Narrator (из ролика «Награды»)"
    headers = {"xi-api-key": settings.elevenlabs_api_key}

    mime = "audio/mpeg" if sample.suffix.lower() == ".mp3" else "audio/wav"
    with sample.open("rb") as fh:
        r = await _post(
            f"{_BASE}/voices/add",
            headers=headers,
            data={"name": name,
                  "description": "Голос диктора из ролика Wotx_1.1 «Награды и ключевые клиенты»"},
            files={"files": (sample.name, fh, mime)},
        )
    print("clone status:", r.status_code)
    if r.status_code != 200:
        print(r.text[:600])
        return
    voice_id = r.json()["voice_id"]
    print("VOICE_ID:", voice_id)

    r = await _post(
        f"{_BASE}/text-to-speech/{voice_id}",
        headers={**headers, "Accept": "audio/mpeg", "Content-Type": "application/json"},
        json={
            "text": TEST_TEXT,
            "model_id": "eleven_multilingual_v2",
            "voice_settings": {"stability": 0.65, "style": 0.2,
                               "similarity_boost": 0.75, "use_speaker_boost": True},
        },
    )
    print("tts status:", r.status_code)
    if r.status_code != 200:
        print(r.text[:600])
        return
    out = Path("test_output/voice_clone/new_voice_sample.mp3")
    out.write_bytes(r.content)
    print("sample saved:", out, len(r.content), "bytes")


asyncio.run(main())
