"""A/B audition of mature/calm/confident male narrator voices (RU) for WTO course.

Run when ElevenLabs billing is active:
  PYTHONPATH=. .venv/bin/python scripts/voice_audition.py
Outputs test_output/voice_audition/<name>.mp3 — listen and pick.
"""
import asyncio
from pathlib import Path

import httpx

from app.integrations.elevenlabs import synthesize, ElevenLabsError

OUT = Path("test_output/voice_audition")
OUT.mkdir(parents=True, exist_ok=True)

# Premade ElevenLabs voices fitting "взрослый, уверенный, мужественный, спокойный, без суеты".
CANDIDATES = {
    "Brian_deep_calm":   "nPczCjzI2devNBz1zQrb",  # deep, resonant, calm American
    "Bill_mature_trust": "pqHfZKP75CvOlQylNhV4",  # older, trustworthy, documentary
    "George_warm_mature":"JBFqnCBsd6RMkjVDRZzb",  # warm mature, calm storyteller
    "Daniel_authorit":   "onwK4e9ZLuTAKqWW03F9",  # deep authoritative news presenter
}

SAMPLE = (
    "Первый шаг продаж табака WTO — квалификация. "
    "Раздели заведения на три категории и работай с теми, кто принесёт объём и статус."
)


async def main():
    for name, vid in CANDIDATES.items():
        try:
            data = await synthesize(SAMPLE, vid, "narrator")
            if data[:3] != b"ID3" and data[0] != 0xFF:
                print(f"!! {name}: non-audio response ({len(data)}b) — ElevenLabs billing/key issue")
                continue
            (OUT / f"{name}.mp3").write_bytes(data)
            print(f"ok {name}.mp3 ({len(data)} bytes)")
        except ElevenLabsError as e:
            print(f"!! {name}: {e}")


if __name__ == "__main__":
    asyncio.run(main())
