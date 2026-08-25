"""Assemble a voiced demo: stitch 4 animated clips + ElevenLabs voice-over.

Layout (clips in /app/test_output/):
  scene_demo.mp4   6s  partner: opening observation
  clip_01.mp4     10s  partner: examining the product
  clip_02.mp4     10s  ambassador: presenting / anchor fact
  clip_03.mp4     10s  partner agrees / ambassador closes

Voice tracks are synthesized fresh through ElevenLabs using the per-speaker
voice IDs from settings, then mixed under each clip's video track.
"""
from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

from loguru import logger

from app.config import settings
from app.integrations import elevenlabs

# Each entry: (clip_path, speaker, speech_text, clip_duration_sec)
SCENES = [
    (
        "scene_demo.mp4",
        "partner",
        "Слушай, Алексей. Посмотрела твою новую линейку — интересно, но цифры не радуют.",
        6,
    ),
    (
        "clip_01.mp4",
        "partner",
        "На восемнадцать процентов дороже того, что я держу сейчас. Маржа просядет, а оборот у меня стабильный.",
        10,
    ),
    (
        "clip_02.mp4",
        "ambassador",
        "Понимаю. Давайте посмотрим на цифры в чеке гостя, а не на цене закупки. У одного клиента в Москве после ротации полки средний чек вырос на двадцать два процента.",
        10,
    ),
    (
        "clip_03.mp4",
        "partner",
        "Хм. Пришли мне расчёт по чеку. Если правда — попробую тестовую партию.",
        10,
    ),
]


async def _gen_voice(text: str, voice_id: str, out_path: Path) -> None:
    audio = await elevenlabs.synthesize(text, voice_id)
    out_path.write_bytes(audio)
    logger.info("voice {}: {} bytes", out_path.name, len(audio))


def _mux_clip(video: Path, audio: Path, duration: float, out: Path) -> None:
    """Mux audio onto a single video clip, trimming both to ``duration``."""
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-i", str(video),
        "-i", str(audio),
        "-t", str(duration),
        "-map", "0:v:0",
        "-map", "1:a:0",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30",
        "-c:a", "aac", "-b:a", "192k",
        "-shortest",
        str(out),
    ]
    subprocess.run(cmd, check=True)


def _concat(parts: list[Path], out: Path) -> None:
    """Concatenate muxed clips into a single mp4 via ffmpeg concat demuxer."""
    listfile = out.parent / "concat_list.txt"
    listfile.write_text("".join(f"file '{p.resolve()}'\n" for p in parts), encoding="utf-8")
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "concat", "-safe", "0",
        "-i", str(listfile),
        "-c", "copy",
        str(out),
    ]
    subprocess.run(cmd, check=True)
    listfile.unlink(missing_ok=True)


async def main() -> None:
    base = Path("/app/test_output")
    work = base / "voiced_work"
    work.mkdir(exist_ok=True, parents=True)

    voice_paths: list[Path] = []
    for i, (_clip, speaker, text, _dur) in enumerate(SCENES):
        voice_id = settings.voice_for(speaker)
        if not voice_id:
            raise SystemExit(f"no voice for speaker={speaker!r}")
        vp = work / f"voice_{i:02d}.mp3"
        await _gen_voice(text, voice_id, vp)
        voice_paths.append(vp)

    muxed_paths: list[Path] = []
    for i, ((clip_name, _speaker, _text, dur), vp) in enumerate(zip(SCENES, voice_paths)):
        clip = base / clip_name
        if not clip.exists():
            raise SystemExit(f"missing clip {clip}")
        muxed = work / f"muxed_{i:02d}.mp4"
        _mux_clip(clip, vp, float(dur), muxed)
        muxed_paths.append(muxed)
        logger.info("muxed scene {}: {}", i, muxed.name)

    final = base / "voiced_demo.mp4"
    _concat(muxed_paths, final)
    logger.info("final demo: {} ({} bytes)", final, final.stat().st_size)


if __name__ == "__main__":
    asyncio.run(main())
