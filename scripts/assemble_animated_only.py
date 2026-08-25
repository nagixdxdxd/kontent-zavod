"""Assemble the final animated_full.mp4 from already-downloaded clips.

Used when fal.ai ran out of credit mid-run — we have N of M clips on disk
in /app/test_output/animated_full/anim_*.mp4 and need to assemble what we
have. Reuses task 18's voice files from S3.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

from loguru import logger

from app.agents.editor import EditPlan
from app.config import settings
from app.storage.s3 import storage


def _ffmpeg(args: list[str]) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True)


def _probe_duration(p: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(p)],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    return float(out)


async def main(task_id: int) -> None:
    work = Path("/app/test_output/animated_full")
    if not work.exists():
        raise SystemExit(f"{work} not found")

    # Load edit_plan
    plan_bytes = storage.get(settings.s3_bucket_raw, f"tasks/{task_id}/edit_plan.json")
    plan = EditPlan.model_validate_json(plan_bytes.decode("utf-8"))
    logger.info("loaded edit_plan, {} scenes", len(plan.scenes))

    avatar_scenes = [es for es in plan.scenes if es.type == "avatar" and es.speech]

    # Pull voice files (one round, sequentially — already cached in S3)
    muxed_paths: list[Path] = []
    for es in avatar_scenes:
        clip = work / f"anim_{es.idx:02d}.mp4"
        if not clip.exists():
            logger.warning("clip {} missing on disk, skipping", es.idx)
            continue
        voice_key = f"tasks/{task_id}/voice_{es.idx}.mp3"
        try:
            voice_bytes = storage.get(settings.s3_bucket_raw, voice_key)
        except Exception as exc:
            logger.warning("no voice for scene {}: {}", es.idx, exc)
            continue
        voice_path = work / f"voice_{es.idx:02d}.mp3"
        voice_path.write_bytes(voice_bytes)

        muxed = work / f"muxed_{es.idx:02d}.mp4"
        dur = max(4.0, min(float(es.duration_sec), 10.0))
        _ffmpeg([
            "-i", str(clip),
            "-i", str(voice_path),
            "-t", str(dur),
            "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30",
            "-c:a", "aac", "-b:a", "192k",
            "-shortest",
            str(muxed),
        ])
        muxed_paths.append(muxed)
        logger.info("muxed scene {}", es.idx)

    logger.info("muxed {}/{} scenes", len(muxed_paths), len(avatar_scenes))
    if not muxed_paths:
        raise SystemExit("nothing muxed")

    # Stitch with xfade transitions
    fade_dur = 0.6
    inputs: list[str] = []
    for p in muxed_paths:
        inputs += ["-i", str(p)]
    durs = [_probe_duration(p) for p in muxed_paths]

    filter_parts: list[str] = []
    offset = 0.0
    prev_v = "0:v"
    prev_a = "0:a"
    for i in range(1, len(muxed_paths)):
        offset += durs[i - 1] - fade_dur
        v_out = f"v{i}"
        a_out = f"a{i}"
        filter_parts.append(
            f"[{prev_v}][{i}:v]xfade=transition=fade:duration={fade_dur}:offset={offset}[{v_out}]"
        )
        filter_parts.append(
            f"[{prev_a}][{i}:a]acrossfade=d={fade_dur}[{a_out}]"
        )
        prev_v = v_out
        prev_a = a_out

    final = Path("/app/test_output/animated_full.mp4")
    args = inputs + [
        "-filter_complex", ";".join(filter_parts),
        "-map", f"[{prev_v}]", "-map", f"[{prev_a}]",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30",
        "-c:a", "aac", "-b:a", "192k",
        str(final),
    ]
    _ffmpeg(args)

    total = _probe_duration(final)
    print(json.dumps({
        "final": str(final),
        "scenes": len(muxed_paths),
        "duration_sec": round(total, 2),
        "size": final.stat().st_size,
    }))


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--task", type=int, default=18)
    args = p.parse_args()
    asyncio.run(main(args.task))
