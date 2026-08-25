"""Full regenerate pipeline using Kling 2.1 i2v for stronger character consistency.

Pipeline:
  1) Generate two reference frames with strict clothing spec:
       - lounge_ref.jpg: female partner (cream silk blouse) + male ambassador
         (navy linen blazer over charcoal shirt) at premium hookah lounge counter.
       - trainer_ref.jpg: trainer-consultant alone in dark navy studio backdrop.
  2) For each avatar scene (skipping 4 if it failed before):
       - If voice > 9.5s → split into ~9s segments.
       - For each segment, generate Kling 2.1 i2v clip from appropriate reference
         (lounge for ambassador/partner, trainer studio for trainer).
       - Lipsync each (clip, voice_segment) → lipsynced clip.
       - Concat parts → multipart_NN.mp4.
       - Short scenes: single clip, single lipsync.
  3) Fade-in/out per clip, concat all, then slow 15%.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import time
from pathlib import Path

import httpx
import fal_client
from loguru import logger

from app.agents.editor import EditPlan
from app.config import settings
from app.integrations import fal
from app.storage.s3 import storage
from scripts.lipsync_and_assemble import (
    _BASE,
    _LIPSYNC_MODEL,
    _data_uri,
    _fal_submit,
    _fal_poll,
    fal_upload,
    fal_upload_path,
)

os.environ.setdefault("FAL_KEY", settings.fal_api_key)

_KLING_MODEL = "fal-ai/kling-video/v2.1/standard/image-to-video"

WORK = Path("/app/test_output/kling_full")
WORK.mkdir(parents=True, exist_ok=True)

TASK_ID = 18
CLIP_DURATION_SEC = 10  # Kling accepts 5 or 10
SEGMENT_DURATION = 9.5
FADE_DURATION = 0.4
SLOWDOWN = 1.18

LOUNGE_REF_PROMPT = (
    "Cinematic wide-medium shot inside a premium hookah lounge in Moscow at evening. "
    "Behind a polished walnut bar counter on the left stands a young female tobacco "
    "seller, age 28, with shoulder-length dark brown hair, soft natural makeup, "
    "wearing a CREAM SILK BLOUSE (no apron, no jacket, no tie). Across the counter "
    "on the right sits a male customer, age 38, neatly groomed short dark hair, light "
    "stubble, wearing a NAVY LINEN BLAZER over a CHARCOAL CREW-NECK SHIRT (business "
    "casual deluxe). A premium tobacco package, an ornate brass hookah, and a glass "
    "of tea on a tray rest on the counter between them. Warm amber tungsten lighting "
    "from low pendant lamps, dark walnut walls, brass fixtures, plush burgundy leather "
    "banquette behind the customer. Both faces clearly visible. Photorealistic, "
    "shallow depth of field. No text, no signs, no logos, no aprons, no other clothing variations."
)

TRAINER_REF_PROMPT = (
    "Medium shot of a trainer-consultant: a calm professional man in his 40s, "
    "neat short dark hair with subtle grey accents, wearing a CHARCOAL SWEATER over "
    "a WHITE SHIRT (no collar tie, no jacket), standing in a clean dark-navy studio "
    "backdrop with warm soft key light from the right and a subtle rim light, blurred "
    "bookshelves in the background. Photorealistic, soft cinematic mood. No text, no logos."
)

PARTNER_MOTIONS = [
    "the female seller speaks calmly, makes a slow gentle gesture with her hand, soft thoughtful expression",
    "the female seller picks up the tobacco package slowly, examines it with measured attention, calm posture",
    "the female seller leans slightly forward across the counter, makes eye contact, mouth moves naturally",
    "the female seller folds her arms briefly, raises one eyebrow with quiet skepticism, then relaxes",
    "the female seller's expression softens, slight smile of consideration, opens hand in offering gesture",
]
AMBASSADOR_MOTIONS = [
    "the male customer leans forward attentively, listens, then begins to speak with a small open-palm gesture",
    "the male customer points gently to the tobacco package, calm measured speaking tone",
    "the male customer takes a slow sip of tea, sets the glass down, resumes speaking warmly",
    "the male customer nods thoughtfully twice, then speaks with a quiet confident smile",
    "the male customer slides a small piece of paper across the counter, looks up calmly",
]
TRAINER_MOTIONS = [
    "he speaks calmly to camera with a soft hand gesture, measured pace, gentle nod",
    "he holds up one finger to mark a single takeaway, calm authoritative tone",
    "he tilts his head slightly, makes a small expressive gesture, continues explaining slowly",
]


def _ffmpeg(args: list[str]) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True)


def _probe_duration(p: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(p)],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    return float(out)


def _motion(speaker: str, idx: int) -> str:
    pool = {
        "partner": PARTNER_MOTIONS,
        "ambassador": AMBASSADOR_MOTIONS,
        "trainer": TRAINER_MOTIONS,
    }.get(speaker, AMBASSADOR_MOTIONS)
    return pool[idx % len(pool)]


def _scene_prompt(speaker: str, part_idx: int) -> str:
    motion = _motion(speaker, part_idx)
    if speaker == "trainer":
        return (
            "Maintain the EXACT same trainer-consultant from the reference image "
            f"(same face, same charcoal sweater, same studio backdrop). {motion}. "
            "Photorealistic, calm cinematic mood. No text, no logos."
        )
    return (
        "Maintain the EXACT same female seller (cream silk blouse, dark brown shoulder-length hair) "
        "and the same male customer (navy blazer, charcoal shirt) from the reference image. "
        f"{motion}. Same premium hookah lounge interior with warm amber light. "
        "Photorealistic, shallow depth of field. No text, no signs, no logos."
    )


async def _kling_submit(client: httpx.AsyncClient, prompt: str, image_url: str, attempts: int = 6) -> tuple[str, str]:
    headers = {
        "Authorization": f"Key {settings.fal_api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "prompt": prompt,
        "image_url": image_url,
        "duration": str(CLIP_DURATION_SEC),
        "negative_prompt": "blur, distort, low quality, text overlay, watermark, logo, sign, different face, different clothing, apron",
        "cfg_scale": 0.5,
    }
    last: Exception | None = None
    for i in range(attempts):
        try:
            r = await client.post(f"{_BASE}/{_KLING_MODEL}", headers=headers, json=payload, timeout=60.0)
            if r.status_code == 429:
                wait = float(r.headers.get("Retry-After", "10"))
                wait = min(60.0, max(2.0, wait))
                logger.warning("kling_submit 429 — sleep {:.0f}s (Retry-After)", wait)
                await asyncio.sleep(wait)
                continue
            r.raise_for_status()
            body = r.json()
            return body["status_url"], body["response_url"]
        except _TRANSIENT as e:
            last = e
            wait = min(30.0, 4.0 * (2 ** i))
            logger.warning("kling_submit transient {} — retry in {:.0f}s", type(e).__name__, wait)
            await asyncio.sleep(wait)
    raise RuntimeError(f"kling_submit failed after {attempts}: {last}")


import ssl as _ssl_mod
_TRANSIENT = (httpx.ReadTimeout, httpx.ConnectTimeout, httpx.ConnectError,
              httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError,
              _ssl_mod.SSLError, TimeoutError, OSError)


async def _download_with_retry(client: httpx.AsyncClient, url: str, label: str, attempts: int = 8) -> bytes:
    """Download bytes with retry. Handles transient TLS/connect errors,
    HTTP 429 rate limits (honors Retry-After), and uses Connection: close
    to avoid stale TLS connections that surface as 'SSL record layer failure'."""
    last: Exception | None = None
    headers = {"Connection": "close"}
    for i in range(attempts):
        try:
            r = await client.get(url, timeout=180.0, headers=headers)
            if r.status_code == 429:
                wait = float(r.headers.get("Retry-After", "10"))
                wait = min(60.0, max(2.0, wait))
                logger.warning("{}: download 429 — sleep {:.0f}s (Retry-After)", label, wait)
                await asyncio.sleep(wait)
                continue
            r.raise_for_status()
            return r.content
        except _TRANSIENT as e:
            last = e
            wait = min(30.0, 4.0 * (2 ** i))
            logger.warning("{}: download transient {} — retry in {:.0f}s", label, type(e).__name__, wait)
            await asyncio.sleep(wait)
    raise RuntimeError(f"{label}: download failed after {attempts} attempts: {last}")


async def _gen_i2v(client: httpx.AsyncClient, scene_idx: int, part_idx: int, speaker: str, ref_url: str, out: Path) -> Path | None:
    if out.exists() and out.stat().st_size > 100_000:
        logger.info("scene {} part {}: i2v cached", scene_idx, part_idx)
        return out
    prompt = _scene_prompt(speaker, part_idx)
    su, ru = await _kling_submit(client, prompt, ref_url)
    logger.info("scene {} part {}: kling submitted", scene_idx, part_idx)
    result = await _fal_poll(client, su, ru, f"s{scene_idx}p{part_idx}_i2v", timeout=900)
    url = (result.get("video") or {}).get("url")
    if not url:
        return None
    content = await _download_with_retry(client, url, f"s{scene_idx}p{part_idx}_i2v")
    out.write_bytes(content)
    logger.info("scene {} part {}: i2v saved {} bytes", scene_idx, part_idx, len(content))
    return out


async def _lipsync(client: httpx.AsyncClient, scene_idx: int, part_idx: int, clip: Path, voice: Path, out: Path) -> Path | None:
    if out.exists() and out.stat().st_size > 20_000:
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
    content = await _download_with_retry(client, url, f"s{scene_idx}p{part_idx}_ls")
    out.write_bytes(content)
    logger.info("scene {} part {}: lipsync saved {} bytes", scene_idx, part_idx, len(content))
    return out


_MIN_TAIL_SEC = 1.0


def _split_voice(voice_path: Path, scene_idx: int, voice_dur: float) -> list[Path]:
    n = max(1, int((voice_dur + SEGMENT_DURATION - 0.01) // SEGMENT_DURATION))
    # If the final tail would be shorter than _MIN_TAIL_SEC, fold it into the previous part.
    tail = voice_dur - (n - 1) * SEGMENT_DURATION if n > 1 else voice_dur
    if n > 1 and tail < _MIN_TAIL_SEC:
        n -= 1
    parts: list[Path] = []
    for i in range(n):
        out = WORK / f"voice_{scene_idx:02d}_part{i}.mp3"
        start = i * SEGMENT_DURATION
        # last part: take everything to the end so a folded tail is included
        if i == n - 1:
            _ffmpeg(["-i", str(voice_path), "-ss", str(start),
                     "-c:a", "libmp3lame", "-b:a", "192k", str(out)])
        else:
            _ffmpeg(["-i", str(voice_path), "-ss", str(start), "-t", str(SEGMENT_DURATION),
                     "-c:a", "libmp3lame", "-b:a", "192k", str(out)])
        parts.append(out)
    return parts


def _concat(parts: list[Path], out: Path) -> None:
    lst = out.parent / f"concat_{out.stem}.txt"
    lst.write_text("".join(f"file '{p.resolve()}'\n" for p in parts))
    _ffmpeg(["-f", "concat", "-safe", "0", "-i", str(lst),
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30",
             "-c:a", "aac", "-b:a", "192k", str(out)])


def _fade(src: Path, dst: Path) -> None:
    dur = _probe_duration(src)
    fo = max(0.0, dur - FADE_DURATION)
    _ffmpeg(["-i", str(src),
             "-vf", f"fade=t=in:st=0:d={FADE_DURATION},fade=t=out:st={fo}:d={FADE_DURATION}",
             "-af", f"afade=t=in:st=0:d={FADE_DURATION},afade=t=out:st={fo}:d={FADE_DURATION}",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30",
             "-c:a", "aac", "-b:a", "192k", str(dst)])


async def main() -> None:
    # 1) Reference frames (regenerate even if cached — tighter prompt)
    lounge_ref = WORK / "lounge_ref.jpg"
    trainer_ref = WORK / "trainer_ref.jpg"
    if not lounge_ref.exists() or lounge_ref.stat().st_size < 30_000:
        logger.info("generating lounge reference")
        lounge_ref.write_bytes(await fal.text_to_image(LOUNGE_REF_PROMPT, aspect="16:9"))
    if not trainer_ref.exists() or trainer_ref.stat().st_size < 30_000:
        logger.info("generating trainer reference")
        trainer_ref.write_bytes(await fal.text_to_image(TRAINER_REF_PROMPT, aspect="16:9"))

    # Upload references to fal CDN once for Kling i2v calls (with retry for TLS flakes)
    lounge_url = await fal_upload_path(str(lounge_ref))
    trainer_url = await fal_upload_path(str(trainer_ref))
    logger.info("ref URLs ready")

    plan = EditPlan.model_validate_json(
        storage.get(settings.s3_bucket_raw, f"tasks/{TASK_ID}/edit_plan.json").decode()
    )
    avatar_scenes = [es for es in plan.scenes if es.type == "avatar" and es.speech]

    final_sources: list[tuple[int, Path]] = []
    async with httpx.AsyncClient() as client:
        for es in avatar_scenes:
            if es.idx == 4:
                logger.info("scene 4: skipped (historical timeout)")
                continue
            voice_src = Path(f"/app/test_output/animated_full/voice_{es.idx:02d}.mp3")
            if not voice_src.exists():
                logger.warning("scene {}: voice missing, skip", es.idx)
                continue
            voice_dur = _probe_duration(voice_src)
            ref_url = trainer_url if es.speaker == "trainer" else lounge_url

            if voice_dur <= SEGMENT_DURATION:
                clip = WORK / f"kling_{es.idx:02d}.mp4"
                await _gen_i2v(client, es.idx, 0, es.speaker, ref_url, clip)
                ls_out = WORK / f"lipsync_{es.idx:02d}.mp4"
                if clip.exists():
                    await _lipsync(client, es.idx, 0, clip, voice_src, ls_out)
                if ls_out.exists():
                    final_sources.append((es.idx, ls_out))
            else:
                segments = _split_voice(voice_src, es.idx, voice_dur)
                logger.info("scene {} ({}): voice {:.1f}s → {} parts", es.idx, es.speaker, voice_dur, len(segments))
                parts: list[Path] = []
                for i, seg in enumerate(segments):
                    clip = WORK / f"kling_{es.idx:02d}_part{i}.mp4"
                    await _gen_i2v(client, es.idx, i, es.speaker, ref_url, clip)
                    if not clip.exists():
                        continue
                    ls = WORK / f"lipsync_{es.idx:02d}_part{i}.mp4"
                    await _lipsync(client, es.idx, i, clip, seg, ls)
                    if ls.exists():
                        parts.append(ls)
                if parts:
                    mp = WORK / f"multipart_{es.idx:02d}.mp4"
                    _concat(parts, mp)
                    final_sources.append((es.idx, mp))

    # 4) Fade each
    faded: list[Path] = []
    for idx, src in final_sources:
        dst = WORK / f"faded_{idx:02d}.mp4"
        _fade(src, dst)
        faded.append(dst)
        logger.info("faded scene {}", idx)

    # 5) Concat + slowdown
    listfile = WORK / "concat_kling.txt"
    listfile.write_text("".join(f"file '{p.resolve()}'\n" for p in faded))
    final = Path("/app/test_output/animated_kling.mp4")
    _ffmpeg(["-f", "concat", "-safe", "0", "-i", str(listfile),
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30",
             "-c:a", "aac", "-b:a", "192k", str(final)])

    calm = Path("/app/test_output/animated_kling_calm.mp4")
    _ffmpeg(["-i", str(final),
             "-vf", f"setpts={SLOWDOWN}*PTS",
             "-af", f"atempo={round(1.0/SLOWDOWN, 4)}",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30",
             "-c:a", "aac", "-b:a", "192k", str(calm)])

    print(json.dumps({
        "final": str(final), "calm": str(calm),
        "scenes": len(faded),
        "duration_final": round(_probe_duration(final), 2),
        "duration_calm": round(_probe_duration(calm), 2),
        "size_calm": calm.stat().st_size,
    }))


if __name__ == "__main__":
    asyncio.run(main())
