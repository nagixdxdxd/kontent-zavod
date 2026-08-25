"""Host-side 3-topic two-shot generator — the proven local path (no Docker).

Runs entirely from the host (VPN on → ElevenLabs reachable), reusing the app's
own integrations: elevenlabs.synthesize for voice + twoshot.generate_twoshot for
the single locked two-shot video. No postgres/redis/minio/worker needed.

Run: PYTHONPATH=. .venv/bin/python scripts/produce_topic_videos.py
Output: test_output/topic_<key>.mp4
"""
from __future__ import annotations

import asyncio
import subprocess
import sys
import tempfile
from pathlib import Path

from loguru import logger

from app.config import settings
from app.integrations import elevenlabs, twoshot

OUT = Path("test_output")
OUT.mkdir(exist_ok=True)

# Background presets — copied from app.pipelines.twoshot_pipeline to avoid pulling
# the heavy steps→kling→fal_client import chain (fal_client isn't in the host venv).
_PRESETS: dict[str, dict[str, str]] = {
    "office": {
        "setting": (
            "in a modern premium corporate meeting room, large floor-to-ceiling glass wall with soft "
            "daylight, minimalist conference table, blurred contemporary office interior behind, "
            "cinematic framing, shallow depth of field, 50mm lens, ultra-detailed, photorealistic, 8k"
        ),
        "left": "confident mature male WTO sales ambassador, short dark hair, neat short beard, dark fitted shirt",
        "right": "thoughtful mature male business partner, short dark hair, clean-shaven, navy shirt",
    },
    "lounge": {
        "setting": (
            "in a premium hookah lounge in the evening, warm amber tungsten light from low pendant lamps, "
            "dark walnut walls, brass fixtures, plush burgundy leather banquette behind, a polished walnut "
            "bar counter with an ornate brass hookah and a premium tobacco package, blurred upscale lounge "
            "interior behind, cinematic framing, shallow depth of field, 50mm lens, photorealistic, 8k"
        ),
        "left": "confident mature male WTO tobacco sales ambassador, short dark hair, neat short beard, dark fitted shirt",
        "right": "thoughtful mature male hookah lounge owner, short dark hair, clean-shaven, business-casual deluxe shirt",
    },
}


def _mp3_to_wav(mp3: bytes) -> bytes:
    """ElevenLabs returns mp3; the two-shot module works in wav (44.1k mono).

    Output goes to a real (seekable) temp file, NOT a pipe: when ffmpeg writes WAV
    to a pipe it cannot rewind to patch the RIFF/data size fields, so the header
    carries a bogus frame count and ``wave``/downstream read a garbage duration.
    """
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "in.mp3"
        dst = Path(td) / "out.wav"
        src.write_bytes(mp3)
        p = subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
             "-ar", "44100", "-ac", "1", str(dst)],
            capture_output=True,
        )
        if p.returncode != 0:
            raise RuntimeError(f"mp3→wav failed: {p.stderr.decode()[:300]}")
        return dst.read_bytes()

# ambassador speaks from the LEFT chair, venue owner from the RIGHT.
_SPEAKER = {"L": "ambassador", "R": "partner"}

# Dialogue grounded in the WTO sales knowledge base (modules 04/05/08 + brand brief).
# ~4-5 short turns ≈ 30s. side: L = ambassador, R = venue owner.
TOPICS = [
    {
        "key": "organic-cert",
        "title": "Возражение: нет сертификата органик",
        "preset": "lounge",
        "turns": [
            ("R", "А у вас же нет сертификата на органик? Гости сейчас придирчивые."),
            ("L", "В табаке такой категории по закону нет ни у кого. Зато в линейке Ultimate Organic — натуральные экстракты и фармацевтический глицерин 99,98 процента."),
            ("R", "И что это даёт гостю?"),
            ("L", "Чистый вкус без химозного послевкусия и мягкий дым. Гость чувствует это с первой чаши и возвращается за ним именно к вам."),
        ],
    },
    {
        "key": "too-expensive",
        "title": "Возражение: дорого",
        "preset": "office",
        "turns": [
            ("R", "Честно — дорого. У меня берут табак втрое дешевле."),
            ("L", "Сравните не цену пачки, а доход с одной чаши. На WTO средний чек выше, и гость заказывает повторно."),
            ("R", "А если не пойдёт?"),
            ("L", "Премиум держит маржу там, где классика её сжигает. Поставим на одну точку — через две недели посчитаете оборот."),
        ],
    },
    {
        "key": "pain-discovery",
        "title": "Выявление боли клиента",
        "preset": "office",
        "turns": [
            ("L", "Скажите, на чём вы сейчас теряете гостя — на вкусе, на скорости отдачи или на повторных визитах?"),
            ("R", "Скорее на повторных. Приходят раз — и всё."),
            ("L", "А что чаще просят, чего в меню нет?"),
            ("R", "Глубокий вкус, что-то премиальное."),
            ("L", "Вот она, точка роста. Дадим то, за чем гость вернётся именно к вам."),
        ],
    },
]


async def produce(topic: dict) -> Path:
    logger.info("topic {!r}: synthesizing {} turns", topic["key"], len(topic["turns"]))
    turns: list[tuple[str, bytes]] = []
    for side, text in topic["turns"]:
        speaker = _SPEAKER[side]
        voice_id = settings.voice_for(speaker)
        mp3 = await elevenlabs.synthesize(text, voice_id, speaker=speaker)
        turns.append((side, _mp3_to_wav(mp3)))

    preset = _PRESETS[topic["preset"]]
    logger.info("topic {!r}: generating two-shot (background={})", topic["key"], topic["preset"])
    mp4 = await twoshot.generate_twoshot(
        turns, preset["setting"], preset["left"], preset["right"]
    )
    out = OUT / f"topic_{topic['key']}.mp4"
    out.write_bytes(mp4)
    logger.info("topic {!r}: DONE → {} ({} bytes)", topic["key"], out, len(mp4))
    return out


async def main() -> None:
    only = sys.argv[1:] or None  # optional: keys to run
    results: list[tuple[str, str]] = []
    for topic in TOPICS:
        if only and topic["key"] not in only:
            continue
        try:
            out = await produce(topic)
            results.append((topic["key"], str(out)))
        except Exception as exc:
            logger.exception("topic {!r} FAILED: {}", topic["key"], exc)
            results.append((topic["key"], f"FAILED: {exc}"))
    logger.info("==== SUMMARY ====")
    for key, res in results:
        logger.info("  {}: {}", key, res)


if __name__ == "__main__":
    asyncio.run(main())
