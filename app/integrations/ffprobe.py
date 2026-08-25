"""Thin wrappers around ffprobe / ffmpeg for QC.

We avoid extra deps (ffmpeg-python, av) — just call binaries via asyncio
subprocesses. Both must be on $PATH (Dockerfile installs `ffmpeg`).
"""
from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path
from typing import Any

from loguru import logger


class FFmpegError(RuntimeError):
    pass


async def _run(*args: str, input_bytes: bytes | None = None) -> tuple[int, bytes, bytes]:
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.PIPE if input_bytes is not None else None,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate(input=input_bytes)
    return proc.returncode or 0, stdout, stderr


async def probe(video_bytes: bytes) -> dict[str, Any]:
    """Return a compact metadata dict from ffprobe.

    Keys: duration_sec (float|None), size_bytes, video {codec,width,height,fps},
    audio {codec,channels,sample_rate}. Missing streams yield None values.
    """
    with tempfile.NamedTemporaryFile(suffix=".mp4", delete=True) as tmp:
        tmp.write(video_bytes)
        tmp.flush()
        rc, out, err = await _run(
            "ffprobe",
            "-v", "error",
            "-print_format", "json",
            "-show_format",
            "-show_streams",
            tmp.name,
        )
    if rc != 0:
        raise FFmpegError(f"ffprobe failed rc={rc}: {err.decode(errors='replace')[:300]}")
    data = json.loads(out or b"{}")
    fmt = data.get("format") or {}
    streams = data.get("streams") or []

    def _first(kind: str) -> dict[str, Any] | None:
        return next((s for s in streams if s.get("codec_type") == kind), None)

    v = _first("video")
    a = _first("audio")

    def _fps(stream: dict[str, Any] | None) -> float | None:
        if not stream:
            return None
        for key in ("avg_frame_rate", "r_frame_rate"):
            raw = stream.get(key)
            if not raw or raw == "0/0":
                continue
            try:
                num, _, den = raw.partition("/")
                return float(num) / float(den) if den else float(num)
            except (ValueError, ZeroDivisionError):
                continue
        return None

    duration = fmt.get("duration")
    try:
        duration_sec = float(duration) if duration is not None else None
    except (TypeError, ValueError):
        duration_sec = None

    return {
        "duration_sec": duration_sec,
        "size_bytes": int(fmt.get("size") or len(video_bytes)),
        "video": {
            "codec": (v or {}).get("codec_name"),
            "width": (v or {}).get("width"),
            "height": (v or {}).get("height"),
            "fps": _fps(v),
        }
        if v
        else None,
        "audio": {
            "codec": (a or {}).get("codec_name"),
            "channels": (a or {}).get("channels"),
            "sample_rate": int((a or {}).get("sample_rate") or 0) or None,
        }
        if a
        else None,
    }


async def extract_frames(video_bytes: bytes, *, count: int = 5, max_height: int = 360) -> list[bytes]:
    """Extract `count` evenly-spaced JPEG frames as raw bytes.

    Frames are downscaled to `max_height` keeping aspect ratio so we don't
    blow up the prompt with megapixel images.
    """
    if count <= 0:
        return []
    with tempfile.TemporaryDirectory() as workdir:
        work = Path(workdir)
        src = work / "in.mp4"
        src.write_bytes(video_bytes)

        meta = await probe(video_bytes)
        duration = meta.get("duration_sec") or 0.0
        if duration <= 0:
            logger.warning("extract_frames: unknown duration, falling back to first frame only")
            timestamps = [0.5]
        else:
            step = duration / (count + 1)
            timestamps = [round(step * (i + 1), 2) for i in range(count)]

        frames: list[bytes] = []
        for idx, ts in enumerate(timestamps):
            out_path = work / f"f{idx:02d}.jpg"
            rc, _, err = await _run(
                "ffmpeg",
                "-y",
                "-ss", f"{ts}",
                "-i", str(src),
                "-frames:v", "1",
                "-vf", f"scale=-2:{max_height}",
                "-q:v", "4",
                str(out_path),
            )
            if rc != 0 or not out_path.exists():
                logger.warning(
                    "extract_frames: ffmpeg failed at t={}s rc={} err={}",
                    ts, rc, err.decode(errors="replace")[:200],
                )
                continue
            frames.append(out_path.read_bytes())

    logger.info("extract_frames: produced {} frames", len(frames))
    return frames
