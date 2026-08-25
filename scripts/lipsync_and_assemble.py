"""Lipsync 22 Hailuo clips with their voices, then assemble with smooth fades.

Pipeline:
  1) Regenerate clip 20 (image-to-video) if missing.
  2) For each scene's anim_NN.mp4 + voice_NN.mp3:
     - Base64 both, submit to fal-ai/sync-lipsync (model lipsync-1.9.0-beta).
     - Download lipsynced mp4 (10s, with matching mouth movement + voice baked).
  3) Mux each lipsynced clip: no -shortest, output is exactly 10s, audio padded
     with silence if voice was shorter.
  4) Add fade-in/fade-out 0.4s per clip during the mux step.
  5) Concat all faded clips via concat demuxer (no xfade, no deadlock).
"""
from __future__ import annotations

import asyncio
import base64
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

# fal-client uses FAL_KEY env var
import os as _os
_os.environ.setdefault("FAL_KEY", settings.fal_api_key)

_BASE = "https://queue.fal.run"
_I2V_MODEL = "fal-ai/minimax/hailuo-02/standard/image-to-video"
_LIPSYNC_MODEL = "fal-ai/sync-lipsync"

CLIP_DURATION = 10.0
FADE_DURATION = 0.4


def _data_uri(data: bytes, mime: str) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


_FAL_UPLOAD_TOKEN: dict[str, str] = {"token": "", "base_url": ""}


async def _ensure_fal_upload_token(client: httpx.AsyncClient) -> tuple[str, str]:
    if _FAL_UPLOAD_TOKEN["token"]:
        return _FAL_UPLOAD_TOKEN["token"], _FAL_UPLOAD_TOKEN["base_url"]
    r = await client.post(
        "https://rest.alpha.fal.ai/storage/auth/token?storage_type=fal-cdn-v3",
        headers={
            "Authorization": f"Key {settings.fal_api_key}",
            "Content-Type": "application/json",
        },
        json={},
        timeout=15.0,
    )
    r.raise_for_status()
    body = r.json()
    _FAL_UPLOAD_TOKEN["token"] = body["token"]
    _FAL_UPLOAD_TOKEN["base_url"] = body["base_url"]
    logger.info("fal upload token acquired ({})", body["base_url"])
    return body["token"], body["base_url"]


async def fal_upload_path(path: str, attempts: int = 6) -> str:
    """Upload a local file via fal_client SDK with retry on TLS/connection flakes."""
    import ssl
    last: Exception | None = None
    for i in range(attempts):
        try:
            return await asyncio.to_thread(fal_client.upload_file, path)
        except (TimeoutError, ssl.SSLError, OSError, httpx.HTTPError) as e:
            last = e
            wait = min(60.0, 4.0 * (2 ** i))
            logger.warning("fal upload {} failed ({}): retry in {:.0f}s",
                           Path(path).name, type(e).__name__, wait)
            await asyncio.sleep(wait)
    raise RuntimeError(f"fal_upload_path failed after {attempts}: {last}")


async def fal_upload(client: httpx.AsyncClient, data: bytes, filename: str, content_type: str) -> str:
    """Upload via fal-client SDK (preserves filename so .mp4/.mp3 stay in the URL,
    which sync-lipsync requires to detect content type)."""
    import tempfile
    suffix = "." + filename.rsplit(".", 1)[-1] if "." in filename else ".bin"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(data)
        tmp_path = tmp.name
    try:
        url = await fal_upload_path(tmp_path)
    finally:
        try:
            Path(tmp_path).unlink()
        except OSError:
            pass
    return url


def _ffmpeg(args: list[str]) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True)


def _probe_duration(p: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(p)],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    return float(out)


# ---------- fal helpers ----------


import ssl as _ssl
_FAL_TRANSIENT = (httpx.ReadTimeout, httpx.ConnectTimeout, httpx.ConnectError,
                  httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError,
                  _ssl.SSLError, TimeoutError, OSError)


async def _fal_submit(client: httpx.AsyncClient, model: str, payload: dict, attempts: int = 6) -> tuple[str, str]:
    headers = {
        "Authorization": f"Key {settings.fal_api_key}",
        "Content-Type": "application/json",
    }
    last: Exception | None = None
    for i in range(attempts):
        try:
            r = await client.post(f"{_BASE}/{model}", headers=headers, json=payload, timeout=60.0)
            if r.status_code == 429:
                wait = float(r.headers.get("Retry-After", "10"))
                wait = min(60.0, max(2.0, wait))
                logger.warning("fal_submit {} 429 — sleep {:.0f}s (Retry-After)", model, wait)
                await asyncio.sleep(wait)
                continue
            r.raise_for_status()
            body = r.json()
            return body["status_url"], body["response_url"]
        except _FAL_TRANSIENT as e:
            last = e
            wait = min(30.0, 4.0 * (2 ** i))
            logger.warning("fal_submit {} transient {} — retry in {:.0f}s", model, type(e).__name__, wait)
            await asyncio.sleep(wait)
    raise RuntimeError(f"fal_submit {model} failed after {attempts}: {last}")


async def _fal_poll(client: httpx.AsyncClient, status_url: str, response_url: str, idx: str, timeout: float = 900.0) -> dict:
    headers = {"Authorization": f"Key {settings.fal_api_key}"}
    deadline = time.time() + timeout
    last = None
    transient = _FAL_TRANSIENT
    while time.time() < deadline:
        try:
            r = await client.get(status_url, headers=headers, timeout=30.0)
            if r.status_code == 429:
                wait = float(r.headers.get("Retry-After", "10"))
                wait = min(60.0, max(2.0, wait))
                logger.warning("{}: status 429 — sleep {:.0f}s (Retry-After)", idx, wait)
                await asyncio.sleep(wait)
                continue
            r.raise_for_status()
        except transient as e:
            logger.warning("{}: status transient {} — retry in 6s", idx, type(e).__name__)
            await asyncio.sleep(6)
            continue
        st = r.json().get("status")
        if st != last:
            logger.info("{}: {}", idx, st)
            last = st
        if st == "COMPLETED":
            for _ in range(5):
                try:
                    rr = await client.get(response_url, headers=headers, timeout=30.0)
                    if rr.status_code == 429:
                        wait = float(rr.headers.get("Retry-After", "10"))
                        wait = min(60.0, max(2.0, wait))
                        logger.warning("{}: response 429 — sleep {:.0f}s", idx, wait)
                        await asyncio.sleep(wait)
                        continue
                    rr.raise_for_status()
                    return rr.json()
                except transient as e:
                    logger.warning("{}: response transient {} — retry", idx, type(e).__name__)
                    await asyncio.sleep(4)
            raise RuntimeError(f"{idx}: cannot fetch response_url after retries")
        if st in ("FAILED", "ERROR"):
            raise RuntimeError(f"{idx}: failed - {r.text[:200]}")
        await asyncio.sleep(4)
    raise RuntimeError(f"{idx}: timeout {timeout}s")


# ---------- pipeline steps ----------


async def regen_clip_20(client: httpx.AsyncClient, ref_data_uri: str, work: Path) -> Path | None:
    out = work / "anim_20.mp4"
    if out.exists() and out.stat().st_size > 0:
        logger.info("clip 20 already exists, skipping regen")
        return out
    prompt = (
        "Continue the cinematic scene in the premium hookah lounge. "
        "the male customer leans forward attentively, listens, then begins to speak, "
        "calm confident posture, opens palms in a measured offering gesture, warm tone. "
        "Lighting and locations stay consistent with the reference frame. "
        "Photorealistic, shallow depth of field, no text overlays."
    )
    logger.info("regen clip 20: submitting...")
    status_url, response_url = await _fal_submit(client, _I2V_MODEL, {
        "prompt": prompt,
        "image_url": ref_data_uri,
        "duration": "10",
        "prompt_optimizer": True,
    })
    result = await _fal_poll(client, status_url, response_url, "clip20")
    url = (result.get("video") or {}).get("url")
    if not url:
        raise RuntimeError(f"clip 20: no url - {result}")
    r = await client.get(url, timeout=180.0)
    r.raise_for_status()
    out.write_bytes(r.content)
    logger.info("clip 20: saved {} bytes", len(r.content))
    return out


async def lipsync_one(
    sem: asyncio.Semaphore,
    client: httpx.AsyncClient,
    idx: int,
    clip_path: Path,
    voice_path: Path,
    out_dir: Path,
) -> Path | None:
    out = out_dir / f"lipsync_{idx:02d}.mp4"
    if out.exists() and out.stat().st_size > 0:
        logger.info("lipsync {} already exists", idx)
        return out
    async with sem:
        try:
            video_bytes = clip_path.read_bytes()
            audio_bytes = voice_path.read_bytes()
            logger.info("lipsync {}: uploading (video={}KB, audio={}KB)",
                        idx, len(video_bytes) // 1024, len(audio_bytes) // 1024)
            video_url = await fal_upload(client, video_bytes, clip_path.name, "video/mp4")
            audio_url = await fal_upload(client, audio_bytes, voice_path.name, "audio/mpeg")
            logger.info("lipsync {}: submitting", idx)
            status_url, response_url = await _fal_submit(client, _LIPSYNC_MODEL, {
                "video_url": video_url,
                "audio_url": audio_url,
                "model": "lipsync-1.9.0-beta",
                "sync_mode": "cut_off",
            })
            result = await _fal_poll(client, status_url, response_url, f"ls{idx}", timeout=900.0)
            url = (result.get("video") or {}).get("url")
            if not url:
                raise RuntimeError(f"lipsync {idx}: no url - {result}")
            r = await client.get(url, timeout=180.0)
            r.raise_for_status()
            out.write_bytes(r.content)
            logger.info("lipsync {}: saved {} bytes", idx, len(r.content))
            return out
        except Exception as exc:
            logger.warning("lipsync {} failed: {}", idx, exc)
            return None


def fade_clip(src: Path, dst: Path, dur: float = CLIP_DURATION) -> None:
    """Re-encode with fade-in/out and ensure exact duration with silence pad."""
    fade_out_start = max(0.0, dur - FADE_DURATION)
    _ffmpeg([
        "-i", str(src),
        "-t", str(dur),
        "-vf", f"fade=t=in:st=0:d={FADE_DURATION},fade=t=out:st={fade_out_start}:d={FADE_DURATION}",
        "-af", f"afade=t=in:st=0:d={FADE_DURATION},afade=t=out:st={fade_out_start}:d={FADE_DURATION},apad",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30",
        "-c:a", "aac", "-b:a", "192k",
        "-shortest",  # OK here because apad makes audio infinite, video limits
        str(dst),
    ])


def concat_clips(faded: list[Path], out: Path) -> None:
    listfile = out.parent / "concat_lipsync.txt"
    listfile.write_text("".join(f"file '{p.resolve()}'\n" for p in faded))
    # Use concat with re-encode (different containers/timestamps), safe path
    _ffmpeg([
        "-f", "concat", "-safe", "0", "-i", str(listfile),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30",
        "-c:a", "aac", "-b:a", "192k",
        str(out),
    ])


async def main(task_id: int) -> None:
    work = Path("/app/test_output/animated_full")
    if not work.exists():
        raise SystemExit(f"missing {work}")

    # Load reference
    ref_path = work / "reference.jpg"
    ref_data_uri = _data_uri(ref_path.read_bytes(), "image/jpeg")

    # Load edit_plan
    plan_bytes = storage.get(settings.s3_bucket_raw, f"tasks/{task_id}/edit_plan.json")
    plan = EditPlan.model_validate_json(plan_bytes.decode("utf-8"))
    avatar_scenes = [es for es in plan.scenes if es.type == "avatar" and es.speech]
    logger.info("avatar scenes: {}", len(avatar_scenes))

    sem = asyncio.Semaphore(5)
    async with httpx.AsyncClient() as client:
        # Step 1: regen clip 20
        await regen_clip_20(client, ref_data_uri, work)

        # Step 2: ensure all voices on disk
        for es in avatar_scenes:
            vp = work / f"voice_{es.idx:02d}.mp3"
            if not vp.exists():
                vp.write_bytes(storage.get(settings.s3_bucket_raw, f"tasks/{task_id}/voice_{es.idx}.mp3"))

        # Step 3: lipsync each clip in parallel
        async def _do_lipsync(es):
            clip = work / f"anim_{es.idx:02d}.mp4"
            voice = work / f"voice_{es.idx:02d}.mp3"
            if not clip.exists():
                logger.warning("clip {} missing", es.idx)
                return None
            return await lipsync_one(sem, client, es.idx, clip, voice, work)

        lipsync_results = await asyncio.gather(*(_do_lipsync(es) for es in avatar_scenes))

    have = [(es.idx, p) for es, p in zip(avatar_scenes, lipsync_results) if p]
    logger.info("lipsynced {}/{} clips", len(have), len(avatar_scenes))

    # Step 4: fade each clip
    faded: list[Path] = []
    for idx, src in have:
        dst = work / f"faded_{idx:02d}.mp4"
        fade_clip(src, dst, dur=CLIP_DURATION)
        faded.append(dst)
        logger.info("faded {}", idx)

    # Step 5: concat all
    final = Path("/app/test_output/animated_lipsync.mp4")
    concat_clips(faded, final)
    total = _probe_duration(final)
    print(json.dumps({
        "final": str(final),
        "scenes": len(faded),
        "duration_sec": round(total, 2),
        "size": final.stat().st_size,
    }))


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--task", type=int, default=18)
    args = p.parse_args()
    asyncio.run(main(args.task))
