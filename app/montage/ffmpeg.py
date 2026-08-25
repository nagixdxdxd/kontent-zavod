"""Низкоуровневые обёртки над ffmpeg для монтажа.

В отличие от ``app/integrations/ffprobe.py`` (работает с байтами, для QC),
здесь всё работает с файлами на диске: исходники бывают на сотни мегабайт,
гонять их через память смысла нет.
"""
from __future__ import annotations

import asyncio
import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from loguru import logger


class MontageError(RuntimeError):
    pass


@dataclass
class MediaInfo:
    duration_sec: float
    width: int
    height: int
    fps: float
    has_audio: bool


_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)")
_SIZE_RE = re.compile(r"Video:.*?(\d{2,5})x(\d{2,5})")
_FPS_RE = re.compile(r"(\d+\.?\d*)\s*fps")
_SILENCE_START_RE = re.compile(r"silence_start:\s*(-?\d+\.?\d*)")
_SILENCE_END_RE = re.compile(r"silence_end:\s*(-?\d+\.?\d*)")


async def run(*args: str, quiet: bool = False) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await proc.communicate()
    code = proc.returncode or 0
    if code != 0 and not quiet:
        logger.error("ffmpeg failed ({}): {}", code, err.decode(errors="replace")[-1500:])
    return code, out.decode(errors="replace"), err.decode(errors="replace")


async def run_bytes(*args: str) -> bytes:
    """Вывод ffmpeg как есть, без декодирования — для сырых кадров."""
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out, err = await proc.communicate()
    if proc.returncode:
        raise MontageError(f"{args[0]} exited {proc.returncode}: "
                           f"{err.decode(errors='replace')[-500:]}")
    return out


async def run_checked(*args: str) -> str:
    code, out, err = await run(*args)
    if code != 0:
        raise MontageError(f"{args[0]} exited {code}: {err[-800:]}")
    return out


async def probe(path: Path) -> MediaInfo:
    """Метаданные файла. ffprobe если есть, иначе парсинг вывода ffmpeg."""
    if shutil.which("ffprobe"):
        out = await run_checked(
            "ffprobe", "-v", "error", "-print_format", "json",
            "-show_format", "-show_streams", str(path),
        )
        data = json.loads(out)
        streams = data.get("streams") or []
        video = next((s for s in streams if s.get("codec_type") == "video"), {})
        has_audio = any(s.get("codec_type") == "audio" for s in streams)
        num, _, den = str(video.get("avg_frame_rate", "30/1")).partition("/")
        try:
            fps = float(num) / float(den or 1)
        except (ValueError, ZeroDivisionError):
            fps = 30.0
        return MediaInfo(
            duration_sec=float((data.get("format") or {}).get("duration") or 0.0),
            width=int(video.get("width") or 0),
            height=int(video.get("height") or 0),
            fps=round(fps, 3) or 30.0,
            has_audio=has_audio,
        )

    _, _, err = await run("ffmpeg", "-i", str(path), quiet=True)
    duration = 0.0
    if m := _DURATION_RE.search(err):
        h, mnt, s = m.groups()
        duration = int(h) * 3600 + int(mnt) * 60 + float(s)
    width = height = 0
    if m := _SIZE_RE.search(err):
        width, height = int(m.group(1)), int(m.group(2))
    fps = float(m.group(1)) if (m := _FPS_RE.search(err)) else 30.0
    return MediaInfo(duration, width, height, fps, "Audio:" in err)


async def extract_audio(video: Path, out_path: Path) -> Path:
    """Моно 16 кГц mp3 — компактно и достаточно для Whisper."""
    await run_checked(
        "ffmpeg", "-y", "-i", str(video),
        "-vn", "-ac", "1", "-ar", "16000", "-b:a", "64k",
        str(out_path),
    )
    return out_path


async def detect_silences(
    audio: Path, *, noise_db: int, min_sec: float
) -> list[tuple[float, float]]:
    """Интервалы тишины [start, end] по silencedetect."""
    _, _, err = await run(
        "ffmpeg", "-i", str(audio),
        "-af", f"silencedetect=noise={noise_db}dB:d={min_sec}",
        "-f", "null", "-",
        quiet=True,
    )
    starts = [float(x) for x in _SILENCE_START_RE.findall(err)]
    ends = [float(x) for x in _SILENCE_END_RE.findall(err)]
    spans = [(s, e) for s, e in zip(starts, ends, strict=False) if e > s]
    if len(starts) > len(ends):  # тишина до конца файла
        spans.append((starts[-1], float("inf")))
    logger.info("detect_silences: {} spans (noise={}dB, min={}s)", len(spans), noise_db, min_sec)
    return spans


async def extract_frames(video: Path, out_dir: Path, *, interval_sec: int) -> list[Path]:
    """Раскадровка каждые N секунд — «глаза» агента (скилл Watch)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    await run_checked(
        "ffmpeg", "-y", "-i", str(video),
        "-vf", f"fps=1/{interval_sec},scale=640:-2",
        "-q:v", "4",
        str(out_dir / "frame_%04d.jpg"),
    )
    return sorted(out_dir.glob("frame_*.jpg"))
