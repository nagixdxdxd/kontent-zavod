"""Full animated demo: reference image + 22 image-to-video clips + voices + cross-fades.

Pipeline:
  1) Generate ONE reference frame via Flux 1.1 Pro (two characters at bar counter
     in premium hookah lounge). All scene clips start from this frame so the
     same people appear across the whole video.
  2) For each scene in task 18's edit_plan, derive a motion prompt and submit
     to Hailuo-02 image-to-video. Run in parallel (concurrency 5).
  3) Reuse task 18's voice files (already in S3 as tasks/18/voice_{idx}.mp3).
  4) Mux voice over each clip, trim each clip to scene's `duration_sec`.
  5) Stitch with ffmpeg + xfade transitions (0.6s cross-fade between scenes).
  6) Save final mp4 to test_output/animated_full.mp4.
"""
from __future__ import annotations

import asyncio
import base64
import json
import subprocess
import time
from pathlib import Path

import httpx
from loguru import logger

from app.agents.editor import EditPlan
from app.config import settings
from app.integrations import fal
from app.storage.s3 import storage


def _to_data_uri(img_bytes: bytes, mime: str = "image/jpeg") -> str:
    """Embed image bytes as a base64 data URI Hailuo can accept directly."""
    b64 = base64.b64encode(img_bytes).decode("ascii")
    return f"data:{mime};base64,{b64}"

_BASE = "https://queue.fal.run"
_I2V_MODEL = "fal-ai/minimax/hailuo-02/standard/image-to-video"

REFERENCE_PROMPT = (
    "Cinematic wide shot inside a premium hookah lounge in Moscow at evening. "
    "Behind a polished walnut bar counter on the left stands a young female "
    "tobacco seller, age 28, with shoulder-length dark brown hair, soft "
    "natural makeup, wearing an elegant cream silk blouse and dark slim "
    "trousers (Deluxe Casual style). Across the bar counter on the right sits "
    "a male customer, age 38, neatly groomed short dark hair, light stubble, "
    "wearing a charcoal grey crew-neck shirt and a navy linen blazer (business "
    "casual). A premium tobacco package, an ornate brass hookah, and a glass "
    "of tea on a tray rest on the counter between them. Warm amber tungsten "
    "lighting from low pendant lamps, dark walnut walls and shelves with "
    "more hookahs in soft bokeh, brass fixtures catching the light, "
    "atmospheric drifting smoke, plush burgundy leather banquette behind the "
    "customer. Photorealistic, shallow depth of field, slow gentle composition. "
    "Both faces clearly visible. No text overlays."
)

# Motion prompts per speaker — short, action-based, all start from the same frame.
PARTNER_MOTIONS = [
    "the female seller gestures expressively while speaking, calm authoritative posture, slow gentle camera push-in",
    "the female seller picks up the tobacco package, turns it slowly in her hands, examines the label",
    "the female seller leans slightly forward across the counter, makes eye contact, mouth moves naturally as if mid-sentence",
    "the female seller taps her finger on the counter to emphasize a point, subtle reaction frown",
    "the female seller folds her arms briefly, nods skeptically, raises an eyebrow",
    "the female seller sets the package down carefully, looks at the customer, mouth moves as she speaks",
    "the female seller's expression softens, slight smile of consideration, hand gestures opening up",
]

AMBASSADOR_MOTIONS = [
    "the male customer leans forward attentively, listens, then begins to speak, calm confident posture",
    "the male customer points to the tobacco package on the counter, makes a measured gesture with his hand while explaining",
    "the male customer opens his palms in a measured offering gesture while speaking, warm and confident",
    "the male customer picks up the tobacco package, turns it to show the back to the seller while speaking",
    "the male customer nods thoughtfully, takes a sip of tea, sets it down, resumes speaking",
    "the male customer slides a piece of paper across the counter toward the seller, speaks calmly",
    "the male customer smiles warmly, extends a hand for a handshake at the end of his sentence",
]

TRAINER_PROMPT_BASE = (
    "Medium shot of a trainer-consultant: a calm professional man in his 40s, "
    "neat short dark hair with light grey streaks, wearing a charcoal sweater "
    "over a white shirt, standing in a clean dark-navy studio backdrop with "
    "warm soft key light from the right and a subtle rim light, blurred bookshelves "
    "in the background. He speaks directly to camera with measured gestures."
)
TRAINER_MOTIONS = [
    "he makes a subtle hand gesture to emphasize a key point, talking calmly to camera",
    "he tilts his head slightly, gives a faint nod, continues explaining with a confident look",
    "he holds up an index finger to mark a single takeaway, speaks evenly",
]


def _pick_motion(speaker: str, idx: int) -> str:
    if speaker == "partner":
        return PARTNER_MOTIONS[idx % len(PARTNER_MOTIONS)]
    if speaker == "ambassador":
        return AMBASSADOR_MOTIONS[idx % len(AMBASSADOR_MOTIONS)]
    if speaker == "trainer":
        return TRAINER_MOTIONS[idx % len(TRAINER_MOTIONS)]
    return AMBASSADOR_MOTIONS[idx % len(AMBASSADOR_MOTIONS)]


def _build_prompt(speaker: str, idx: int) -> str:
    motion = _pick_motion(speaker, idx)
    if speaker == "trainer":
        return f"{TRAINER_PROMPT_BASE} Action: {motion}. Photorealistic, soft cinematic mood, slow subtle camera."
    # Lounge scene — motion only (the reference frame already contains the setting).
    return (
        f"Continue the cinematic scene in the premium hookah lounge. {motion}. "
        "Lighting and locations stay consistent with the reference frame. "
        "Photorealistic, shallow depth of field, no text overlays."
    )


async def _submit_i2v(
    client: httpx.AsyncClient, image_url: str, prompt: str, idx: int
) -> tuple[str, str, str]:
    headers = {
        "Authorization": f"Key {settings.fal_api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "prompt": prompt,
        "image_url": image_url,
        "duration": "10",
        "prompt_optimizer": True,
    }
    r = await client.post(f"{_BASE}/{_I2V_MODEL}", headers=headers, json=payload, timeout=30.0)
    r.raise_for_status()
    body = r.json()
    return body["request_id"], body["status_url"], body["response_url"]


async def _poll_i2v(client: httpx.AsyncClient, status_url: str, response_url: str, idx: int) -> str:
    headers = {"Authorization": f"Key {settings.fal_api_key}"}
    deadline = time.time() + 900.0
    last = None
    while time.time() < deadline:
        r = await client.get(status_url, headers=headers, timeout=20.0)
        r.raise_for_status()
        st = r.json().get("status")
        if st != last:
            logger.info("clip {}: {}", idx, st)
            last = st
        if st == "COMPLETED":
            rr = await client.get(response_url, headers=headers, timeout=20.0)
            rr.raise_for_status()
            video = rr.json().get("video") or {}
            url = video.get("url")
            if not url:
                raise RuntimeError(f"no url for clip {idx}")
            return url
        if st in ("FAILED", "ERROR"):
            raise RuntimeError(f"clip {idx} failed: {r.text[:200]}")
        await asyncio.sleep(4)
    raise RuntimeError(f"clip {idx} timeout")


async def _gen_clip(
    sem: asyncio.Semaphore,
    client: httpx.AsyncClient,
    idx: int,
    speaker: str,
    image_url: str,
    out_dir: Path,
) -> Path | None:
    async with sem:
        try:
            prompt = _build_prompt(speaker, idx)
            req_id, status_url, response_url = await _submit_i2v(
                client, image_url, prompt, idx
            )
            logger.info("clip {} ({}): submitted {}", idx, speaker, req_id)
            video_url = await _poll_i2v(client, status_url, response_url, idx)
            r = await client.get(video_url, timeout=120.0)
            r.raise_for_status()
            out_path = out_dir / f"anim_{idx:02d}.mp4"
            out_path.write_bytes(r.content)
            logger.info("clip {}: saved {} ({} bytes)", idx, out_path.name, len(r.content))
            return out_path
        except Exception as exc:
            logger.warning("clip {} failed: {}", idx, exc)
            return None


def _ffmpeg(args: list[str]) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True)


async def main(task_id: int) -> None:
    work = Path("/app/test_output/animated_full")
    work.mkdir(parents=True, exist_ok=True)

    # 1) Reference frame.
    logger.info("step 1: generating reference frame")
    ref_bytes = await fal.text_to_image(REFERENCE_PROMPT, aspect="16:9")
    ref_path = work / "reference.jpg"
    ref_path.write_bytes(ref_bytes)
    logger.info("reference saved {} bytes", len(ref_bytes))

    # Hailuo on fal.ai cannot reach the internal MinIO URL — use base64 data URI.
    image_url = _to_data_uri(ref_bytes)
    # Keep S3 copy for our own reference / future reuse.
    ref_s3_key = f"tasks/{task_id}/reference_demo.jpg"
    storage.put(settings.s3_bucket_raw, ref_s3_key, ref_bytes, "image/jpeg")
    logger.info("reference data URI ready ({} chars)", len(image_url))

    # Trainer reference is generated separately (different setting).
    trainer_ref_bytes = await fal.text_to_image(
        TRAINER_PROMPT_BASE + " Wide cinematic studio framing, photorealistic.",
        aspect="16:9",
    )
    trainer_path = work / "trainer_reference.jpg"
    trainer_path.write_bytes(trainer_ref_bytes)
    trainer_s3_key = f"tasks/{task_id}/trainer_reference_demo.jpg"
    storage.put(settings.s3_bucket_raw, trainer_s3_key, trainer_ref_bytes, "image/jpeg")
    trainer_image_url = _to_data_uri(trainer_ref_bytes)
    logger.info("trainer reference data URI ready ({} chars)", len(trainer_image_url))

    # 2) Load task 18 edit_plan + voices.
    plan_bytes = storage.get(settings.s3_bucket_raw, f"tasks/{task_id}/edit_plan.json")
    plan = EditPlan.model_validate_json(plan_bytes.decode("utf-8"))
    logger.info("loaded edit_plan, {} scenes", len(plan.scenes))

    avatar_scenes = [es for es in plan.scenes if es.type == "avatar" and es.speech]

    # 3) Submit all clips in parallel (concurrency 5 to stay polite).
    sem = asyncio.Semaphore(5)
    async with httpx.AsyncClient() as client:
        tasks = [
            _gen_clip(
                sem,
                client,
                es.idx,
                es.speaker,
                trainer_image_url if es.speaker == "trainer" else image_url,
                work,
            )
            for es in avatar_scenes
        ]
        results = await asyncio.gather(*tasks)

    clips_by_idx = {avatar_scenes[i].idx: results[i] for i in range(len(results)) if results[i]}
    logger.info("clips ready: {}/{}", len(clips_by_idx), len(avatar_scenes))

    # 4) Pull voice files from S3 + mux each scene.
    muxed_paths: list[Path] = []
    for es in avatar_scenes:
        clip = clips_by_idx.get(es.idx)
        if clip is None:
            continue
        voice_key = f"tasks/{task_id}/voice_{es.idx}.mp3"
        try:
            voice_bytes = storage.get(settings.s3_bucket_raw, voice_key)
        except Exception:
            logger.warning("no voice for scene {}, skipping", es.idx)
            continue
        voice_path = work / f"voice_{es.idx:02d}.mp3"
        voice_path.write_bytes(voice_bytes)

        # Mux: trim to scene duration, video from clip, audio from voice.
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

    logger.info("muxed {} scenes", len(muxed_paths))

    # 5) Stitch with xfade transitions (0.6s).
    # Build a filter_complex graph: progressively xfade pairs.
    if not muxed_paths:
        raise SystemExit("no muxed clips to stitch")
    fade_dur = 0.6
    inputs: list[str] = []
    for p in muxed_paths:
        inputs += ["-i", str(p)]
    filter_parts: list[str] = []
    offset = 0.0
    prev_v = "0:v"
    prev_a = "0:a"
    durs = []
    for p in muxed_paths:
        # Probe duration of each muxed clip.
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(p)],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
        durs.append(float(out))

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

    total = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(final)],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    logger.info("FINAL {} ({:.1f}s, {} bytes)", final, float(total), final.stat().st_size)
    print(json.dumps({"final": str(final), "duration_sec": float(total), "size": final.stat().st_size}))


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--task", type=int, default=18)
    args = p.parse_args()
    asyncio.run(main(args.task))
