"""Kling 2.1 i2v + fal sync-lipsync pipeline for per-scene avatar clips.

Drop-in replacement for HeyGen avatar generation. For each scene we:
  1. (once per process) generate a reference image of the speaker setting.
  2. Run Kling 2.1 image-to-video against that reference with a motion prompt.
  3. Lipsync the resulting clip to the ElevenLabs voice for the scene.
  4. If the voice is longer than ~9.5 s (Kling clip limit), split into segments
     and concat the lipsynced parts.

All intermediates are cached on disk under /app/test_output/kling_task_{task_id}/
so a worker restart resumes where it left off.
"""
from __future__ import annotations

import asyncio
import os
import ssl
import subprocess
import time
from pathlib import Path

import fal_client
import httpx
from loguru import logger

from app.config import settings
from app.integrations import fal

os.environ.setdefault("FAL_KEY", settings.fal_api_key)

_QUEUE_BASE = "https://queue.fal.run"
_KLING_MODEL = "fal-ai/kling-video/v2.1/standard/image-to-video"
_LIPSYNC_MODEL = "fal-ai/sync-lipsync"

CLIP_DURATION_SEC = 10           # Kling accepts only 5 or 10
SEGMENT_DURATION = 9.5
MIN_TAIL_SEC = 1.0

_TRANSIENT = (
    httpx.ReadTimeout, httpx.ConnectTimeout, httpx.ConnectError,
    httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError,
    ssl.SSLError, TimeoutError, OSError,
)


# --- prompts ----------------------------------------------------------------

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


# --- retry helpers ----------------------------------------------------------

def _backoff(i: int, cap: float = 30.0) -> float:
    return min(cap, 4.0 * (2 ** i))


async def fal_upload_path(path: str, attempts: int = 6) -> str:
    last: Exception | None = None
    for i in range(attempts):
        try:
            return await asyncio.to_thread(fal_client.upload_file, path)
        except _TRANSIENT as e:
            last = e
            wait = _backoff(i, 60.0)
            logger.warning("kling: fal_upload {} failed ({}), retry in {:.0f}s",
                           Path(path).name, type(e).__name__, wait)
            await asyncio.sleep(wait)
    raise RuntimeError(f"fal_upload_path failed after {attempts}: {last}")


async def _fal_upload_bytes(data: bytes, filename: str) -> str:
    import tempfile
    suffix = "." + filename.rsplit(".", 1)[-1] if "." in filename else ".bin"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(data)
        tmp_path = tmp.name
    try:
        return await fal_upload_path(tmp_path)
    finally:
        try:
            Path(tmp_path).unlink()
        except OSError:
            pass


async def _submit(client: httpx.AsyncClient, model: str, payload: dict,
                  label: str, attempts: int = 6) -> tuple[str, str]:
    headers = {"Authorization": f"Key {settings.fal_api_key}",
               "Content-Type": "application/json"}
    last: Exception | None = None
    for i in range(attempts):
        try:
            r = await client.post(f"{_QUEUE_BASE}/{model}", headers=headers,
                                  json=payload, timeout=60.0)
            if r.status_code == 429:
                wait = min(60.0, max(2.0, float(r.headers.get("Retry-After", "10"))))
                logger.warning("kling: {} 429, sleep {:.0f}s", label, wait)
                await asyncio.sleep(wait)
                continue
            r.raise_for_status()
            body = r.json()
            return body["status_url"], body["response_url"]
        except _TRANSIENT as e:
            last = e
            wait = _backoff(i)
            logger.warning("kling: {} submit transient {}, retry in {:.0f}s",
                           label, type(e).__name__, wait)
            await asyncio.sleep(wait)
    raise RuntimeError(f"{label}: submit failed after {attempts}: {last}")


async def _poll(client: httpx.AsyncClient, status_url: str, response_url: str,
                label: str, timeout: float = 900.0) -> dict:
    headers = {"Authorization": f"Key {settings.fal_api_key}"}
    deadline = time.time() + timeout
    last_status = None
    while time.time() < deadline:
        try:
            r = await client.get(status_url, headers=headers, timeout=30.0)
            if r.status_code == 429:
                wait = min(60.0, max(2.0, float(r.headers.get("Retry-After", "10"))))
                logger.warning("kling: {} status 429, sleep {:.0f}s", label, wait)
                await asyncio.sleep(wait)
                continue
            r.raise_for_status()
        except _TRANSIENT as e:
            logger.warning("kling: {} status transient {}, retry", label, type(e).__name__)
            await asyncio.sleep(6)
            continue
        st = r.json().get("status")
        if st != last_status:
            logger.info("kling: {} status={}", label, st)
            last_status = st
        if st == "COMPLETED":
            for _ in range(5):
                try:
                    rr = await client.get(response_url, headers=headers, timeout=30.0)
                    if rr.status_code == 429:
                        wait = min(60.0, max(2.0, float(rr.headers.get("Retry-After", "10"))))
                        await asyncio.sleep(wait)
                        continue
                    rr.raise_for_status()
                    return rr.json()
                except _TRANSIENT as e:
                    logger.warning("kling: {} response transient {}", label, type(e).__name__)
                    await asyncio.sleep(4)
            raise RuntimeError(f"{label}: cannot fetch response after retries")
        if st in ("FAILED", "ERROR"):
            raise RuntimeError(f"{label}: failed {r.text[:200]}")
        await asyncio.sleep(4)
    raise RuntimeError(f"{label}: timeout {timeout}s")


async def _download(client: httpx.AsyncClient, url: str, label: str,
                    attempts: int = 8) -> bytes:
    headers = {"Connection": "close"}
    last: Exception | None = None
    for i in range(attempts):
        try:
            r = await client.get(url, timeout=180.0, headers=headers)
            if r.status_code == 429:
                wait = min(60.0, max(2.0, float(r.headers.get("Retry-After", "10"))))
                logger.warning("kling: {} download 429, sleep {:.0f}s", label, wait)
                await asyncio.sleep(wait)
                continue
            r.raise_for_status()
            return r.content
        except _TRANSIENT as e:
            last = e
            wait = _backoff(i)
            logger.warning("kling: {} download transient {}, retry in {:.0f}s",
                           label, type(e).__name__, wait)
            await asyncio.sleep(wait)
    raise RuntimeError(f"{label}: download failed after {attempts}: {last}")


# --- reference image cache --------------------------------------------------

_REF_URLS: dict[str, str] = {}
_REF_LOCK = asyncio.Lock()


def _ref_key(speaker: str) -> str:
    return "trainer" if speaker == "trainer" else "lounge"


async def get_ref_url(speaker: str, work_dir: Path) -> str:
    key = _ref_key(speaker)
    async with _REF_LOCK:
        if key in _REF_URLS:
            return _REF_URLS[key]
        ref_path = work_dir / f"{key}_ref.jpg"
        if not ref_path.exists() or ref_path.stat().st_size < 30_000:
            work_dir.mkdir(parents=True, exist_ok=True)
            prompt = TRAINER_REF_PROMPT if key == "trainer" else LOUNGE_REF_PROMPT
            logger.info("kling: generating {} reference image", key)
            img_bytes = await fal.text_to_image(prompt, aspect="16:9")
            ref_path.write_bytes(img_bytes)
        url = await fal_upload_path(str(ref_path))
        _REF_URLS[key] = url
        logger.info("kling: {} ref ready", key)
        return url


# --- ffmpeg helpers ---------------------------------------------------------

def _ffmpeg(args: list[str]) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True)


def _probe_duration(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(path)],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    return float(out)


def _split_voice(voice_path: Path, dst_dir: Path, voice_dur: float) -> list[Path]:
    n = max(1, int((voice_dur + SEGMENT_DURATION - 0.01) // SEGMENT_DURATION))
    tail = voice_dur - (n - 1) * SEGMENT_DURATION if n > 1 else voice_dur
    if n > 1 and tail < MIN_TAIL_SEC:
        n -= 1
    parts: list[Path] = []
    for i in range(n):
        out = dst_dir / f"{voice_path.stem}_part{i}.mp3"
        start = i * SEGMENT_DURATION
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


def _extract_last_frame(video_path: Path, out_path: Path) -> None:
    """Extract a still ~0.1 s before the end of the clip as a JPG anchor."""
    dur = _probe_duration(video_path)
    seek = max(0.0, dur - 0.15)
    _ffmpeg(["-ss", f"{seek:.3f}", "-i", str(video_path),
             "-vframes", "1", "-q:v", "2", str(out_path)])


# --- motions / prompts ------------------------------------------------------

def _motion(speaker: str, idx: int) -> str:
    pool = {"partner": PARTNER_MOTIONS,
            "ambassador": AMBASSADOR_MOTIONS,
            "trainer": TRAINER_MOTIONS}.get(speaker, AMBASSADOR_MOTIONS)
    return pool[idx % len(pool)]


def _kling_prompt(speaker: str, part_idx: int) -> str:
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


# --- per-clip ---------------------------------------------------------------

async def _i2v(client: httpx.AsyncClient, speaker: str, part_idx: int,
               ref_url: str, out: Path, label: str) -> Path | None:
    if out.exists() and out.stat().st_size > 100_000:
        logger.info("kling: {} i2v cached", label)
        return out
    prompt = _kling_prompt(speaker, part_idx)
    payload = {
        "prompt": prompt, "image_url": ref_url,
        "duration": str(CLIP_DURATION_SEC),
        "negative_prompt": "blur, distort, low quality, text overlay, watermark, "
                           "logo, sign, different face, different clothing, apron",
        "cfg_scale": 0.5,
    }
    su, ru = await _submit(client, _KLING_MODEL, payload, f"{label}_i2v")
    result = await _poll(client, su, ru, f"{label}_i2v")
    url = (result.get("video") or {}).get("url")
    if not url:
        return None
    data = await _download(client, url, f"{label}_i2v")
    out.write_bytes(data)
    logger.info("kling: {} i2v saved {} bytes", label, len(data))
    return out


async def _lipsync(client: httpx.AsyncClient, clip: Path, voice: Path,
                   out: Path, label: str) -> Path | None:
    if out.exists() and out.stat().st_size > 20_000:
        logger.info("kling: {} lipsync cached", label)
        return out
    vu = await _fal_upload_bytes(clip.read_bytes(), clip.name)
    au = await _fal_upload_bytes(voice.read_bytes(), voice.name)
    payload = {
        "video_url": vu, "audio_url": au,
        "model": "lipsync-1.9.0-beta", "sync_mode": "cut_off",
    }
    su, ru = await _submit(client, _LIPSYNC_MODEL, payload, f"{label}_ls")
    result = await _poll(client, su, ru, f"{label}_ls")
    url = (result.get("video") or {}).get("url")
    if not url:
        return None
    data = await _download(client, url, f"{label}_ls")
    out.write_bytes(data)
    logger.info("kling: {} lipsync saved {} bytes", label, len(data))
    return out


# --- public entry point -----------------------------------------------------

def work_dir_for(task_id: int) -> Path:
    return Path(f"/app/test_output/kling_task_{task_id}")


async def generate_avatar_clip(task_id: int, scene_idx: int, speaker: str,
                               voice_bytes: bytes) -> bytes:
    """Generate avatar mp4 for one scene: Kling i2v + lipsync, multi-part if needed."""
    work = work_dir_for(task_id)
    work.mkdir(parents=True, exist_ok=True)
    voice_path = work / f"voice_{scene_idx:02d}.mp3"
    voice_path.write_bytes(voice_bytes)
    voice_dur = _probe_duration(voice_path)

    async with httpx.AsyncClient() as client:
        ref_url = await get_ref_url(speaker, work)

        if voice_dur <= SEGMENT_DURATION:
            clip = work / f"kling_{scene_idx:02d}.mp4"
            await _i2v(client, speaker, 0, ref_url, clip, f"s{scene_idx}")
            ls = work / f"lipsync_{scene_idx:02d}.mp4"
            res = await _lipsync(client, clip, voice_path, ls, f"s{scene_idx}")
            if res is None:
                raise RuntimeError(f"scene {scene_idx}: lipsync produced no result")
            return ls.read_bytes()

        parts = _split_voice(voice_path, work, voice_dur)
        logger.info("kling: scene {} voice {:.1f}s -> {} parts",
                    scene_idx, voice_dur, len(parts))
        ls_parts: list[Path] = []
        # For multi-part scenes, anchor each subsequent i2v to the last frame of
        # the previous lipsynced clip. This pins the speaker's face/clothing so
        # they don't drift between segments. Part 0 still uses the clean ref.
        current_ref = ref_url
        for i, seg in enumerate(parts):
            clip = work / f"kling_{scene_idx:02d}_part{i}.mp4"
            await _i2v(client, speaker, i, current_ref, clip, f"s{scene_idx}p{i}")
            ls = work / f"lipsync_{scene_idx:02d}_part{i}.mp4"
            res = await _lipsync(client, clip, seg, ls, f"s{scene_idx}p{i}")
            if res is None:
                raise RuntimeError(f"scene {scene_idx} part {i}: lipsync produced no result")
            ls_parts.append(ls)
            if i < len(parts) - 1:
                anchor = work / f"anchor_{scene_idx:02d}_part{i}.jpg"
                if not anchor.exists() or anchor.stat().st_size < 5_000:
                    _extract_last_frame(ls, anchor)
                current_ref = await fal_upload_path(str(anchor))
                logger.info("kling: scene {} anchored to last frame of part {}",
                            scene_idx, i)

        merged = work / f"avatar_{scene_idx:02d}.mp4"
        _concat(ls_parts, merged)
        return merged.read_bytes()
