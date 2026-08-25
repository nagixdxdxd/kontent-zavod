"""Generate additional Hailuo clips + lipsync for scenes whose voice >10s.

For each long scene:
  1) Split voice mp3 into N segments of ≤9.5s each (no overlap, ffmpeg copy).
  2) Reuse existing anim_NN.mp4 for segment 0; generate (N-1) new i2v clips
     for segments 1..N-1 using the same reference frame + varied motion.
  3) Lipsync each (segment_clip, segment_voice) pair via fal-ai/sync-lipsync.
  4) Concat the lipsync parts into a single multipart_NN.mp4 (no fade between
     parts — they're the same scene).
  5) Re-fade + re-concat the whole 21-scene timeline using multipart files
     where present.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import time
from pathlib import Path

import httpx
import fal_client
from loguru import logger

from app.agents.editor import EditPlan
from app.config import settings
from app.storage.s3 import storage
from scripts.lipsync_and_assemble import (
    _BASE,
    _I2V_MODEL,
    _LIPSYNC_MODEL,
    _data_uri,
    _fal_submit,
    _fal_poll,
    fal_upload,
    PARTNER_MOTIONS,
    AMBASSADOR_MOTIONS,
    TRAINER_MOTIONS,
    TRAINER_PROMPT_BASE,
)

import os as _os
_os.environ.setdefault("FAL_KEY", settings.fal_api_key)

CLIP_DURATION = 10.0
FADE_DURATION = 0.4
SEGMENT_DURATION = 9.5  # voice segment size; gives 0.5s tail for natural cut
TASK_ID = 18

WORK = Path("/app/test_output/animated_full")


def _ffmpeg(args: list[str]) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True)


def _probe_duration(p: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(p)],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    return float(out)


def _motion_for(speaker: str, part_idx: int) -> str:
    pool = {
        "partner": PARTNER_MOTIONS,
        "ambassador": AMBASSADOR_MOTIONS,
        "trainer": TRAINER_MOTIONS,
    }.get(speaker, AMBASSADOR_MOTIONS)
    return pool[part_idx % len(pool)]


def _build_prompt(speaker: str, part_idx: int) -> str:
    motion = _motion_for(speaker, part_idx + 3)  # offset to vary from first clip
    if speaker == "trainer":
        return f"{TRAINER_PROMPT_BASE} Action: {motion}. Photorealistic, soft cinematic mood, slow subtle camera."
    return (
        f"Continue the cinematic scene in the premium hookah lounge. {motion}. "
        "Lighting and locations stay consistent with the reference frame. "
        "Photorealistic, shallow depth of field, no text overlays."
    )


async def _gen_i2v(client: httpx.AsyncClient, scene_idx: int, part_idx: int, speaker: str, ref_data_uri: str, out: Path) -> Path | None:
    if out.exists() and out.stat().st_size > 100_000:
        logger.info("scene {} part {} clip exists, skip", scene_idx, part_idx)
        return out
    prompt = _build_prompt(speaker, part_idx)
    logger.info("scene {} part {}: submit i2v", scene_idx, part_idx)
    su, ru = await _fal_submit(client, _I2V_MODEL, {
        "prompt": prompt,
        "image_url": ref_data_uri,
        "duration": "10",
        "prompt_optimizer": True,
    })
    result = await _fal_poll(client, su, ru, f"s{scene_idx}p{part_idx}_i2v", timeout=900)
    url = (result.get("video") or {}).get("url")
    if not url:
        return None
    r = await client.get(url, timeout=180.0)
    r.raise_for_status()
    out.write_bytes(r.content)
    logger.info("scene {} part {}: i2v saved {} bytes", scene_idx, part_idx, len(r.content))
    return out


async def _lipsync_part(client: httpx.AsyncClient, scene_idx: int, part_idx: int, clip: Path, voice: Path, out: Path) -> Path | None:
    if out.exists() and out.stat().st_size > 50_000:
        logger.info("scene {} part {} lipsync exists, skip", scene_idx, part_idx)
        return out
    logger.info("scene {} part {}: upload + lipsync", scene_idx, part_idx)
    vu = await fal_upload(client, clip.read_bytes(), clip.name, "video/mp4")
    au = await fal_upload(client, voice.read_bytes(), voice.name, "audio/mpeg")
    su, ru = await _fal_submit(client, _LIPSYNC_MODEL, {
        "video_url": vu, "audio_url": au,
        "model": "lipsync-1.9.0-beta", "sync_mode": "cut_off",
    })
    result = await _fal_poll(client, su, ru, f"s{scene_idx}p{part_idx}_ls", timeout=900)
    url = (result.get("video") or {}).get("url")
    if not url:
        return None
    r = await client.get(url, timeout=180.0)
    r.raise_for_status()
    out.write_bytes(r.content)
    logger.info("scene {} part {}: lipsync saved {} bytes", scene_idx, part_idx, len(r.content))
    return out


def _split_voice(voice_path: Path, scene_idx: int, voice_dur: float) -> list[Path]:
    """Split voice mp3 into ≤SEGMENT_DURATION pieces."""
    n_parts = max(1, int((voice_dur + SEGMENT_DURATION - 0.01) // SEGMENT_DURATION))
    parts: list[Path] = []
    for i in range(n_parts):
        start = i * SEGMENT_DURATION
        out = WORK / f"voice_{scene_idx:02d}_part{i}.mp3"
        _ffmpeg([
            "-i", str(voice_path),
            "-ss", str(start),
            "-t", str(SEGMENT_DURATION),
            "-c:a", "libmp3lame", "-b:a", "192k",
            str(out),
        ])
        parts.append(out)
    return parts


def _concat_parts(parts: list[Path], out: Path) -> None:
    listfile = out.parent / f"concat_{out.stem}.txt"
    listfile.write_text("".join(f"file '{p.resolve()}'\n" for p in parts))
    _ffmpeg([
        "-f", "concat", "-safe", "0", "-i", str(listfile),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30",
        "-c:a", "aac", "-b:a", "192k",
        str(out),
    ])


def _fade_clip(src: Path, dst: Path) -> None:
    dur = _probe_duration(src)
    fade_out_start = max(0.0, dur - FADE_DURATION)
    _ffmpeg([
        "-i", str(src),
        "-vf", f"fade=t=in:st=0:d={FADE_DURATION},fade=t=out:st={fade_out_start}:d={FADE_DURATION}",
        "-af", f"afade=t=in:st=0:d={FADE_DURATION},afade=t=out:st={fade_out_start}:d={FADE_DURATION}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30",
        "-c:a", "aac", "-b:a", "192k",
        str(dst),
    ])


async def main() -> None:
    ref_data_uri = _data_uri((WORK / "reference.jpg").read_bytes(), "image/jpeg")

    plan_bytes = storage.get(settings.s3_bucket_raw, f"tasks/{TASK_ID}/edit_plan.json")
    plan = EditPlan.model_validate_json(plan_bytes.decode("utf-8"))
    avatar_scenes = [es for es in plan.scenes if es.type == "avatar" and es.speech]

    async with httpx.AsyncClient() as client:
        for es in avatar_scenes:
            voice_path = WORK / f"voice_{es.idx:02d}.mp3"
            if not voice_path.exists():
                continue
            voice_dur = _probe_duration(voice_path)
            if voice_dur <= 10.0:
                continue  # short scenes already handled by lipsync_NN.mp4
            logger.info("scene {} ({}): voice {:.1f}s — needs splitting", es.idx, es.speaker, voice_dur)
            segments = _split_voice(voice_path, es.idx, voice_dur)
            logger.info("scene {}: {} segments", es.idx, len(segments))

            # Get/generate clips for each part
            part_lipsyncs: list[Path] = []
            for i, seg in enumerate(segments):
                if i == 0:
                    clip = WORK / f"anim_{es.idx:02d}.mp4"  # reuse existing
                else:
                    clip = WORK / f"anim_{es.idx:02d}_part{i}.mp4"
                    if not clip.exists() or clip.stat().st_size < 100_000:
                        await _gen_i2v(client, es.idx, i, es.speaker, ref_data_uri, clip)
                ls_out = WORK / f"lipsync_{es.idx:02d}_part{i}.mp4"
                if i == 0 and (WORK / f"lipsync_{es.idx:02d}.mp4").exists():
                    # Reuse existing first-part lipsync only if the voice segment matches.
                    # Original was cut to 10s, our segment 0 is also 0-9.5s — close enough,
                    # but to be safe regenerate so each part uses matching voice segment.
                    pass
                await _lipsync_part(client, es.idx, i, clip, seg, ls_out)
                part_lipsyncs.append(ls_out)

            # Concat parts into one
            multipart = WORK / f"multipart_{es.idx:02d}.mp4"
            _concat_parts(part_lipsyncs, multipart)
            logger.info("scene {}: multipart assembled", es.idx)

    # Now: for each avatar scene, build the final lipsynced source
    # (multipart_NN.mp4 if present, else lipsync_NN.mp4)
    final_sources: list[tuple[int, Path]] = []
    for es in avatar_scenes:
        multipart = WORK / f"multipart_{es.idx:02d}.mp4"
        lipsync = WORK / f"lipsync_{es.idx:02d}.mp4"
        if multipart.exists():
            final_sources.append((es.idx, multipart))
        elif lipsync.exists():
            final_sources.append((es.idx, lipsync))

    # Re-fade each
    faded: list[Path] = []
    for idx, src in final_sources:
        dst = WORK / f"refaded_{idx:02d}.mp4"
        _fade_clip(src, dst)
        faded.append(dst)
        logger.info("refaded scene {}", idx)

    # Final concat
    listfile = WORK / "final_concat.txt"
    listfile.write_text("".join(f"file '{p.resolve()}'\n" for p in faded))
    final = Path("/app/test_output/animated_fixed.mp4")
    _ffmpeg([
        "-f", "concat", "-safe", "0", "-i", str(listfile),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30",
        "-c:a", "aac", "-b:a", "192k",
        str(final),
    ])
    total = _probe_duration(final)
    print(json.dumps({
        "final": str(final),
        "scenes": len(faded),
        "duration_sec": round(total, 2),
        "size": final.stat().st_size,
    }))


if __name__ == "__main__":
    asyncio.run(main())
