"""Final upgrade: new Brian voice for ambassador + long scenes split + lipsync.

Algorithm:
  1) For each ambassador scene → regenerate voice_NN.mp3 with new voice_id from settings.
  2) For ALL scenes — check voice duration:
       voice_dur ≤ 9.5s → SHORT scene
         - If voice was regenerated (ambassador) → re-lipsync existing anim_NN.mp4
           with new voice → lipsync_NN.mp4 (overwrites old).
         - Else → reuse existing lipsync_NN.mp4
       voice_dur >  9.5s → LONG scene (multipart)
         - Split voice into N parts of ≤9.5s each.
         - Reuse anim_NN.mp4 for part 0, generate new Hailuo i2v for parts 1..N-1.
         - Lipsync each (clip, voice_part) → lipsync_NN_partI.mp4
         - Concat all parts → multipart_NN.mp4
  3) Fade each final source (multipart_NN or lipsync_NN) → refaded_NN.mp4
  4) Concat all faded → animated_v2.mp4
  5) Slow 15% (audio+video synced) → animated_v2_calm.mp4

Skips scene 4 (its lipsync timed out in previous run).
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path

import httpx
from loguru import logger

from app.agents.editor import EditPlan
from app.config import settings
from app.integrations import elevenlabs
from app.storage.s3 import storage
from scripts.lipsync_and_assemble import (
    _BASE,
    _I2V_MODEL,
    _LIPSYNC_MODEL,
    _data_uri,
    _fal_submit,
    _fal_poll,
    fal_upload,
)
from scripts.gen_animated_full import (
    AMBASSADOR_MOTIONS,
    PARTNER_MOTIONS,
    TRAINER_MOTIONS,
    TRAINER_PROMPT_BASE,
)

os.environ.setdefault("FAL_KEY", settings.fal_api_key)

WORK = Path("/app/test_output/animated_full")
TASK_ID = 18
SEGMENT_DURATION = 9.5
FADE_DURATION = 0.4
SLOWDOWN = 1.18  # 15% slower playback (atempo = 1/SLOWDOWN)


def _ffmpeg(args: list[str]) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True)


def _probe_duration(p: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(p)],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    return float(out)


# --- calmer motion variants override ---
CALM_PARTNER = [
    "the female seller speaks calmly, makes a slow gentle gesture, soft thoughtful expression, slow camera push-in",
    "the female seller picks up the tobacco package slowly, examines it with measured attention, calm posture",
    "the female seller leans slightly forward, makes a small nod, mouth moves naturally as she speaks, calm",
    "the female seller crosses her arms briefly with a quiet skeptical expression, then relaxes",
    "the female seller looks down at the counter thoughtfully, then up to make eye contact, calm",
]
CALM_AMBASSADOR = [
    "the male customer listens calmly, then begins to speak softly with a small open-palm gesture",
    "the male customer points gently to the tobacco package, speaks with measured calm tone",
    "the male customer takes a slow sip of tea, sets it down, resumes speaking warmly",
    "the male customer nods thoughtfully twice, then speaks with a quiet confident smile",
    "the male customer slides a paper across the counter slowly, looks up calmly",
]
CALM_TRAINER = [
    "he speaks calmly to camera with a soft hand gesture, measured pace, gentle nod",
    "he holds up one finger to mark a single takeaway, calm authoritative tone",
    "he tilts his head slightly, makes a small gesture, continues explaining slowly",
]


def _motion(speaker: str, part_idx: int) -> str:
    pool = {
        "partner": CALM_PARTNER,
        "ambassador": CALM_AMBASSADOR,
        "trainer": CALM_TRAINER,
    }.get(speaker, CALM_AMBASSADOR)
    return pool[part_idx % len(pool)]


def _build_prompt(speaker: str, part_idx: int) -> str:
    motion = _motion(speaker, part_idx)
    if speaker == "trainer":
        return f"{TRAINER_PROMPT_BASE} Action: {motion}. Photorealistic, calm cinematic mood, slow subtle camera."
    return (
        f"Continue the cinematic scene in the premium hookah lounge calmly. {motion}. "
        "Lighting and locations stay consistent with the reference frame. "
        "Photorealistic, shallow depth of field, calm pacing, no text overlays."
    )


# --- fal helpers ---


async def _gen_i2v(client: httpx.AsyncClient, scene_idx: int, part_idx: int, speaker: str, ref_data_uri: str, out: Path) -> Path | None:
    if out.exists() and out.stat().st_size > 100_000:
        logger.info("scene {} part {}: i2v cached", scene_idx, part_idx)
        return out
    prompt = _build_prompt(speaker, part_idx)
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


async def _lipsync(client: httpx.AsyncClient, scene_idx: int, part_idx: int, clip: Path, voice: Path, out: Path, force: bool = False) -> Path | None:
    if not force and out.exists() and out.stat().st_size > 50_000:
        logger.info("scene {} part {}: lipsync cached", scene_idx, part_idx)
        return out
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
    n_parts = max(1, int((voice_dur + SEGMENT_DURATION - 0.01) // SEGMENT_DURATION))
    parts: list[Path] = []
    for i in range(n_parts):
        start = i * SEGMENT_DURATION
        out = WORK / f"voice_{scene_idx:02d}_part{i}.mp3"
        _ffmpeg([
            "-i", str(voice_path),
            "-ss", str(start), "-t", str(SEGMENT_DURATION),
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


def _fade(src: Path, dst: Path) -> None:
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
    logger.info("avatar scenes: {}", len(avatar_scenes))

    # Step 1: regenerate ambassador voices with new Brian voice
    new_ambassador_voice = settings.voice_for("ambassador")
    logger.info("ambassador voice (Brian): {}", new_ambassador_voice)
    for es in avatar_scenes:
        if es.speaker != "ambassador":
            continue
        out_voice = WORK / f"voice_{es.idx:02d}.mp3"
        audio = await elevenlabs.synthesize(es.speech, new_ambassador_voice)
        out_voice.write_bytes(audio)
        # Also upload back to S3 for future resume runs
        storage.put(settings.s3_bucket_raw, f"tasks/{TASK_ID}/voice_{es.idx}.mp3", audio, "audio/mpeg")
        logger.info("regen voice scene {}: {} bytes", es.idx, len(audio))

    final_sources: list[tuple[int, Path]] = []
    async with httpx.AsyncClient() as client:
        for es in avatar_scenes:
            if es.idx == 4:
                logger.info("scene 4: skipped (lipsync timed out previously)")
                continue
            voice_path = WORK / f"voice_{es.idx:02d}.mp3"
            if not voice_path.exists():
                continue
            voice_dur = _probe_duration(voice_path)
            is_ambassador = es.speaker == "ambassador"

            if voice_dur <= SEGMENT_DURATION:
                # SHORT scene
                clip = WORK / f"anim_{es.idx:02d}.mp4"
                if not clip.exists():
                    logger.warning("scene {}: anim missing, skip", es.idx)
                    continue
                ls_out = WORK / f"lipsync_{es.idx:02d}.mp4"
                # Use cache; scenes 0-19 already done from previous interrupted run
                await _lipsync(client, es.idx, 0, clip, voice_path, ls_out, force=False)
                final_sources.append((es.idx, ls_out))
            else:
                # LONG scene — split + multipart
                segments = _split_voice(voice_path, es.idx, voice_dur)
                logger.info("scene {} ({}): voice {:.1f}s → {} parts", es.idx, es.speaker, voice_dur, len(segments))
                part_paths: list[Path] = []
                for i, seg in enumerate(segments):
                    if i == 0:
                        clip = WORK / f"anim_{es.idx:02d}.mp4"
                    else:
                        clip = WORK / f"anim_{es.idx:02d}_part{i}.mp4"
                        if not clip.exists():
                            await _gen_i2v(client, es.idx, i, es.speaker, ref_data_uri, clip)
                    ls_part = WORK / f"lipsync_{es.idx:02d}_part{i}.mp4"
                    # Long scenes always force re-lipsync because voice segments are new files
                    await _lipsync(client, es.idx, i, clip, seg, ls_part, force=False)
                    part_paths.append(ls_part)
                mp = WORK / f"multipart_{es.idx:02d}.mp4"
                _concat_parts(part_paths, mp)
                final_sources.append((es.idx, mp))

    # Fade each final source
    faded: list[Path] = []
    for idx, src in final_sources:
        dst = WORK / f"refaded_{idx:02d}.mp4"
        _fade(src, dst)
        faded.append(dst)
        logger.info("faded scene {}", idx)

    # Concat all
    listfile = WORK / "concat_v2.txt"
    listfile.write_text("".join(f"file '{p.resolve()}'\n" for p in faded))
    final = Path("/app/test_output/animated_v2.mp4")
    _ffmpeg([
        "-f", "concat", "-safe", "0", "-i", str(listfile),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30",
        "-c:a", "aac", "-b:a", "192k",
        str(final),
    ])

    # Slowdown 15%
    calm = Path("/app/test_output/animated_v2_calm.mp4")
    _ffmpeg([
        "-i", str(final),
        "-vf", f"setpts={SLOWDOWN}*PTS",
        "-af", f"atempo={round(1.0/SLOWDOWN, 4)}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30",
        "-c:a", "aac", "-b:a", "192k",
        str(calm),
    ])

    print(json.dumps({
        "final": str(final),
        "calm": str(calm),
        "scenes": len(faded),
        "duration_final": round(_probe_duration(final), 2),
        "duration_calm": round(_probe_duration(calm), 2),
        "size_calm": calm.stat().st_size,
    }))


if __name__ == "__main__":
    asyncio.run(main())
