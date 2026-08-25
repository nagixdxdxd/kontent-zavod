"""Higgsfield two-shot dialogue generator (app-integrated).

Ports the proven standalone pipeline (``scripts/produce_twoshot_dialog.py``) into
a reusable module the bot worker can call. Both interlocutors share ONE locked
two-shot frame (Higgsfield Soul). Higgsfield Speak is a SINGLE-face talking-head:
fed the full two-shot frame it ignores any "left/right speaks" prompt and always
animates the same one face. So each turn instead CROPS the current speaker's half
of the frame, animates that single face via Speak, then composites the animated
crop back over the static full frame (the listener half stays perfectly still).
Turns are hard-cut concatenated — identical background means no visible seam.

Why the OLD ``/v1/text2image/soul`` + ``/v1/speak/higgsfield`` endpoints (not the
``bytedance/seedream`` path in ``higgsfield.py``): the new unified API returns
``404 Model not found`` on this account; only the v1 endpoints work.

Why ``minterpolate`` to 50 fps: Speak renders at 16 fps; a plain ``-r`` just
duplicates frames unevenly → juddery "speed-up". Motion-compensated interpolation
synthesises real in-between frames. (Kling, the old avatar path, did NOT need
this — Speak does.)
"""
from __future__ import annotations

import asyncio
import math
import subprocess
import tempfile
import wave
from pathlib import Path

import httpx
from loguru import logger

from app.config import settings

BASE = settings.higgsfield_base_url.rstrip("/")
_UA = {"User-Agent": "Mozilla/5.0"}
_TARGET_FPS = 50  # matches the approved office-roller; de-judders Speak's 16 fps
_MAX_SPEAK_SEC = 14.5  # Higgsfield Speak hard-caps a single call at 15s


class TwoShotError(RuntimeError):
    pass


def _split_key() -> tuple[str, str]:
    """settings.higgsfield_api_key is the combined ``{uuid}:{hex64}``."""
    key = settings.higgsfield_api_key
    if not key or ":" not in key:
        raise TwoShotError("higgsfield_api_key missing or not in 'uuid:secret' form")
    uuid, secret = key.split(":", 1)
    return uuid, secret


def _headers() -> dict[str, str]:
    uuid, secret = _split_key()
    return {
        "hf-api-key": uuid,
        "hf-secret": secret,
        "Authorization": f"Key {uuid}:{secret}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


async def _retry(fn, what: str):
    last: Exception | None = None
    for attempt in range(6):
        try:
            return await fn()
        except (httpx.TransportError, httpx.HTTPStatusError) as e:
            # transient 403 ("Not enough credits" resolves after top-up) / 429 /
            # 5xx / transport — retry. Other 4xx are real errors.
            if (isinstance(e, httpx.HTTPStatusError)
                    and e.response.status_code < 500
                    and e.response.status_code not in (403, 429)):
                raise
            last = e
            await asyncio.sleep(2 + attempt * 2)
    raise TwoShotError(f"{what} failed after retries :: {last}")


async def _api_post(path: str, body: dict) -> dict:
    async def _():
        async with httpx.AsyncClient(timeout=60.0) as c:
            r = await c.post(f"{BASE}{path}", headers=_headers(), json=body)
            r.raise_for_status()
            return r.json()
    return await _retry(_, f"POST {path}")


async def _api_get(path: str) -> dict:
    async def _():
        async with httpx.AsyncClient(timeout=30.0) as c:
            r = await c.get(f"{BASE}{path}", headers=_headers())
            r.raise_for_status()
            return r.json()
    return await _retry(_, f"GET {path}")


async def _fetch(url: str, timeout: float = 180.0) -> bytes:
    async def _():
        async with httpx.AsyncClient(timeout=timeout, headers=_UA) as c:
            r = await c.get(url)
            r.raise_for_status()
            return r.content
    return await _retry(_, "fetch")


async def _upload(data: bytes, ctype: str) -> str:
    j = await _api_post("/files/generate-upload-url", {"content_type": ctype})

    # Presign подписывает x-amz-tagging; без него S3 отдаёт 403 SignatureDoesNotMatch.
    headers = j.get("upload_headers") or {"Content-Type": ctype}

    async def _():
        async with httpx.AsyncClient(timeout=120.0) as c:
            r = await c.put(j["upload_url"], content=data, headers=headers)
            r.raise_for_status()
    await _retry(_, "upload PUT")
    return j["public_url"]


async def _poll(job_set_id: str, kind: str) -> str:
    for _ in range(400):
        jobs = (await _api_get(f"/v1/job-sets/{job_set_id}")).get("jobs", [])
        statuses = [j.get("status") for j in jobs]
        if jobs and all(s == "completed" for s in statuses):
            res = jobs[0].get("results") or {}
            return (res.get("raw") or {}).get("url") or (res.get("min") or {}).get("url")
        if any(s in ("failed", "nsfw", "error") for s in statuses):
            raise TwoShotError(f"{kind} failed: {jobs}")
        await asyncio.sleep(3)
    raise TwoShotError(f"{kind} timeout")


# --- generation primitives --------------------------------------------------

async def soul_image(prompt: str, size: str = "2048x1152") -> bytes:
    """One locked two-shot frame (16:9). Returns JPEG bytes."""
    js = (await _api_post("/v1/text2image/soul", {"params": {
        "prompt": prompt, "width_and_height": size,
        "enhance_prompt": True, "quality": "1080p", "batch_size": 1}}))["id"]
    return await _fetch(await _poll(js, "soul image"))


async def speak(image_url: str, audio_url: str, prompt: str, audio_sec: float) -> bytes:
    """Animate the prompted speaker on the shared frame. Returns raw mp4 bytes.

    Higgsfield Speak jobs occasionally come back ``status=failed`` server-side.
    A single flaky job would otherwise abort the whole video, so resubmit a few
    times (varying the seed to dodge a deterministic failure)."""
    tier = 5 if audio_sec <= 4.6 else (10 if audio_sec <= 9.6 else 15)
    last: Exception | None = None
    for attempt in range(3):
        js = (await _api_post("/v1/speak/higgsfield", {"params": {
            "input_image": {"type": "image_url", "image_url": image_url},
            "input_audio": {"type": "audio_url", "audio_url": audio_url},
            "prompt": prompt, "quality": "high", "duration": tier,
            "enhance_prompt": False, "seed": 42 + attempt,
        }}))["id"]
        try:
            return await _fetch(await _poll(js, "speak"))
        except TwoShotError as e:
            last = e
            logger.warning("twoshot.speak: job failed (attempt {}/3), resubmitting: {}",
                           attempt + 1, e)
            await asyncio.sleep(3)
    raise TwoShotError(f"speak failed after 3 attempts :: {last}")


# --- prompts ----------------------------------------------------------------

# WTO product placement — injected into every generated frame so the brand's
# hookah tobacco is always on screen WITH the readable "WTO" label. The brand is
# rendered from text (3 uppercase letters render most reliably); no photo
# reference yet, so the jar shape is generic-premium — only the WTO wordmark is
# pinned. For exact packaging we'd still need reference-image conditioning.
_WTO_PRODUCT = (
    "Prominently on the table/counter in the foreground: a neat row of premium round hookah "
    "tobacco jars/tins, each with a clean matte premium label showing the bold uppercase brand "
    'text "WTO" — exactly the three capital letters W, T, O — large, centered, sharp and clearly '
    "legible, correctly spelled, plus a polished hookah bowl with moist shisha tobacco. The WTO "
    "product is in the foreground, well-lit and in crisp focus, naturally part of the scene"
)


def two_shot_prompt(setting: str, left_desc: str, right_desc: str) -> str:
    return (
        "Photorealistic cinematic WIDE 16:9 two-shot, locked static camera, both people seated "
        "FACING EACH OTHER in three-quarter profile, making direct eye contact, engaged in a "
        f"focused conversation. LEFT person: {left_desc}, turned to their right toward the partner. "
        f"RIGHT person: {right_desc}, turned to their left toward the partner. Both faces clearly "
        f"visible in three-quarter view, their eyes meeting. {setting}. {_WTO_PRODUCT}"
    )


def _solo_frame_prompt(person_desc: str, facing: str, setting: str) -> str:
    """Single-person medium shot for shot-reverse-shot. `facing`='R' → person
    turned to screen-right looking at an off-screen partner; 'L' → screen-left.
    Cutting an R-facing and an L-facing shot together reads as a face-to-face talk."""
    look = (
        "turned three-quarter toward their RIGHT, looking off-screen to the right at an unseen "
        "conversation partner" if facing == "R" else
        "turned three-quarter toward their LEFT, looking off-screen to the left at an unseen "
        "conversation partner"
    )
    return (
        "Photorealistic cinematic MEDIUM shot, waist-up, a SINGLE person alone in the frame, "
        f"{person_desc}, {look}, natural relaxed posture, attentive conversational expression. "
        "Locked static camera, shallow depth of field, 50mm lens, ultra-detailed, photorealistic, 8k. "
        f"{setting}. {_WTO_PRODUCT}"
    )


def solo_speak_prompt() -> str:
    """Speak only ever sees ONE face (a cropped half), so no left/right steering
    is needed — just ask for clean lip sync on a locked frame.

    Camera MUST stay locked and the background still: the animated crop is
    composited back onto a static full frame, so any camera move / zoom would
    misalign the overlay. Liveliness therefore comes from the PERSON (gestures,
    upper-body motion), not the camera. Real camera movement needs the
    full-frame i2v path, not this crop→speak→composite one."""
    return (
        "The person speaks naturally and expressively with full, accurate lip sync, "
        "looking to the side toward their conversation partner. Lively, engaged delivery: "
        "natural hand and arm gestures while talking, expressive upper-body movement, "
        "occasional nods, head turns and shoulder shifts, animated eyebrows and micro-"
        "expressions — like a real person making a point in a conversation. Keep hands and "
        "gestures within the frame. Camera locked and static, no camera movement, no zoom, "
        "no transitions; background completely still."
    )


# --- ffmpeg assembly --------------------------------------------------------

def _wav_sec(p: Path) -> float:
    with wave.open(str(p)) as w:
        return w.getnframes() / w.getframerate()


def _fit_turn(raw: Path, wav: Path, out: Path) -> None:
    """Trim raw Speak clip to its phrase, normalise to 1920x1080 @ _TARGET_FPS
    with motion-compensated interpolation (de-judders Speak's native 16 fps)."""
    alen = _wav_sec(wav)
    subprocess.run([
        "ffmpeg", "-y", "-loglevel", "error", "-i", str(raw), "-t", f"{alen + 0.10:.3f}",
        "-vf", "scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080,setsar=1,"
               f"minterpolate=fps={_TARGET_FPS}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1",
        "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", str(out)], check=True, capture_output=True)


def _slice_wav(src: Path, start: float, dur: float, out: Path) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
         "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-c", "copy", str(out)],
        check=True, capture_output=True,
    )


def _concat_raw(parts: list[Path], cw: int, ch: int, out: Path) -> None:
    """Join Speak sub-clips of ONE phrase into a single crop video, normalised
    to cw×ch @16fps (Speak's native rate). Used when a long phrase was split to
    stay under Speak's 15s/call cap."""
    fc = []
    n = len(parts)
    for i in range(n):
        fc.append(f"[{i}:v]scale={cw}:{ch},settb=AVTB,fps=16,format=yuv420p[v{i}]")
    fc.append("".join(f"[v{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0[vout]")
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    for p in parts:
        cmd += ["-i", str(p)]
    cmd += ["-filter_complex", ";".join(fc), "-map", "[vout]",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", str(out)]
    subprocess.run(cmd, check=True, capture_output=True)


def _img_size(p: Path) -> tuple[int, int]:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", str(p)],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    w, h = out.split("x")[:2]
    return int(w), int(h)


def _video_dur(p: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nk=1:nw=1", str(p)],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    return float(out)


def _concat_xfade(fits: list[Path], wavs: list[Path], out: Path, fade: float = 0.3) -> None:
    """Join per-turn clips with a short cross-dissolve between speakers (no hard
    cuts) — video via xfade, audio via acrossfade, kept in lockstep. Each fit is
    video-only (1920x1080@_TARGET_FPS); audio comes from the matching wav.

    xfade offsets MUST use each clip's ACTUAL video duration (probed), not the
    wav length: if a Speak clip comes back shorter than its audio, a wav-based
    offset lands past the clip's end and the whole xfade chain collapses to the
    first clip (observed: 9s video vs 40s audio). Probing the real length keeps
    every offset inside its clip."""
    n = len(fits)
    durs = [_video_dur(f) for f in fits]
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    for f in fits:
        cmd += ["-i", str(f)]
    for w in wavs:
        cmd += ["-i", str(w)]
    fc = []
    for i in range(n):
        fc.append(f"[{i}:v]settb=AVTB,fps={_TARGET_FPS},format=yuv420p[v{i}]")
    for i in range(n):
        fc.append(f"[{n + i}:a]aresample=44100[a{i}]")
    if n == 1:
        vlast, alast = "v0", "a0"
    else:
        prev, acc = "v0", durs[0]
        for i in range(1, n):
            off = acc - fade
            fc.append(f"[{prev}][v{i}]xfade=transition=fade:duration={fade}:offset={off:.3f}[vx{i}]")
            prev, acc = f"vx{i}", acc + durs[i] - fade
        vlast = prev
        prevA = "a0"
        for i in range(1, n):
            fc.append(f"[{prevA}][a{i}]acrossfade=d={fade}[ax{i}]")
            prevA = f"ax{i}"
        alast = prevA
    cmd += ["-filter_complex", ";".join(fc), "-map", f"[{vlast}]", "-map", f"[{alast}]",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", "-r", str(_TARGET_FPS),
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out)]
    subprocess.run(cmd, check=True, capture_output=True)


def _crop_image(src: Path, cx: int, cw: int, ch: int, out: Path) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
         "-vf", f"crop={cw}:{ch}:{cx}:0", str(out)],
        check=True, capture_output=True,
    )


def _compose_turn(full_jpg: Path, speak_mp4: Path, cx: int, cw: int, ch: int, out: Path) -> None:
    """Overlay the animated speaker crop back onto the static full frame at its
    original position. The listener half comes from the still frame, so only the
    speaking face moves. Output length follows the Speak clip (shortest=1)."""
    fc = (f"[1:v]scale={cw}:{ch}[ov];"
          f"[0:v][ov]overlay=x={cx}:y=0:shortest=1[v]")
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error",
         "-loop", "1", "-i", str(full_jpg),
         "-i", str(speak_mp4),
         "-filter_complex", fc,
         "-map", "[v]", "-r", "16", "-pix_fmt", "yuv420p", "-an", str(out)],
        check=True, capture_output=True,
    )


def _concat(fits: list[Path], wavs: list[Path], out: Path) -> None:
    """Hard-cut concat: identical locked background → no visible seam."""
    fc = []
    n = len(fits)
    for i in range(n):
        fc.append(f"[{i}:v]settb=AVTB,fps={_TARGET_FPS},format=yuv420p[v{i}]")
        fc.append(f"[{n + i}:a]aresample=44100[a{i}]")
    fc.append("".join(f"[v{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0[vout]")
    fc.append("".join(f"[a{i}]" for i in range(n)) + f"concat=n={n}:v=0:a=1[aout]")
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    for f in fits:
        cmd += ["-i", str(f)]
    for w in wavs:
        cmd += ["-i", str(w)]
    cmd += ["-filter_complex", ";".join(fc), "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", "-r", str(_TARGET_FPS),
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out)]
    subprocess.run(cmd, check=True, capture_output=True)


# --- public entry point -----------------------------------------------------

async def _speak_full(crop_url: str, wav: Path, alen: float, cw: int, ch: int,
                      tdp: Path, tag: str) -> Path:
    """Animate the speaker crop for the FULL phrase. Higgsfield Speak caps a
    single call at 15s, so a phrase longer than _MAX_SPEAK_SEC is split into
    near-equal sub-clips, each animated on the same crop, then concatenated —
    otherwise a long turn yields a 15s video against longer audio (lips drift
    out of sync and the video ends ~tens of seconds before the voice)."""
    if alen <= _MAX_SPEAK_SEC:
        aud_url = await _upload(wav.read_bytes(), "audio/x-wav")
        raw = tdp / f"{tag}_raw.mp4"
        raw.write_bytes(await speak(crop_url, aud_url, solo_speak_prompt(), alen))
        return raw

    n = math.ceil(alen / _MAX_SPEAK_SEC)
    seg = alen / n
    logger.info("twoshot: {} long phrase {:.1f}s → {} Speak chunks of ~{:.1f}s",
                tag, alen, n, seg)
    parts: list[Path] = []
    for k in range(n):
        cwav = tdp / f"{tag}_c{k}.wav"
        _slice_wav(wav, k * seg, seg, cwav)
        clen = _wav_sec(cwav)
        aud_url = await _upload(cwav.read_bytes(), "audio/x-wav")
        praw = tdp / f"{tag}_c{k}_raw.mp4"
        praw.write_bytes(await speak(crop_url, aud_url, solo_speak_prompt(), clen))
        parts.append(praw)
    out = tdp / f"{tag}_raw.mp4"
    _concat_raw(parts, cw, ch, out)
    return out


async def generate_twoshot(
    turns: list[tuple[str, bytes]],
    setting: str,
    left_desc: str,
    right_desc: str,
) -> bytes:
    """Produce a single locked two-shot dialogue video.

    turns: list of (side, wav_bytes) where side is "L" or "R" (who speaks).
    Returns final mp4 bytes (1920x1080 @ _TARGET_FPS, hard-cut, audio embedded).
    """
    if not turns:
        raise TwoShotError("no turns given")

    logger.info("twoshot: generating shared frame ({} turns)", len(turns))
    full_img = await soul_image(two_shot_prompt(setting, left_desc, right_desc))

    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        full = tdp / "full.jpg"
        full.write_bytes(full_img)
        fw, fh = _img_size(full)
        lw = fw // 2
        rw = fw - lw
        # Per-side crop geometry on the locked frame: (cx, cw, ch).
        region = {"L": (0, lw, fh), "R": (lw, rw, fh)}
        crop_path = {"L": tdp / "crop_L.jpg", "R": tdp / "crop_R.jpg"}
        for side, (cx, cw, ch) in region.items():
            _crop_image(full, cx, cw, ch, crop_path[side])

        crop_url: dict[str, str] = {}
        fits: list[Path] = []
        wavs: list[Path] = []
        for i, (side, wav_bytes) in enumerate(turns):
            wav = tdp / f"t{i}.wav"
            wav.write_bytes(wav_bytes)
            alen = _wav_sec(wav)
            if side not in crop_url:
                crop_url[side] = await _upload(crop_path[side].read_bytes(), "image/jpeg")
            cx, cw, ch = region[side]
            logger.info("twoshot: turn {} ({}) speak, audio {:.2f}s", i, side, alen)
            # Animate the speaker's cropped half (single face → reliable lip sync).
            # Long phrases are chunked under Speak's 15s cap and rejoined so the
            # animated video spans the full audio (no lip/voice drift).
            raw = await _speak_full(crop_url[side], wav, alen, cw, ch, tdp, f"t{i}")
            # Composite the animated crop back onto the static full frame.
            comp = tdp / f"t{i}_comp.mp4"
            _compose_turn(full, raw, cx, cw, ch, comp)
            fit = tdp / f"t{i}.mp4"
            _fit_turn(comp, wav, fit)
            fits.append(fit)
            wavs.append(wav)

        out = tdp / "final.mp4"
        _concat(fits, wavs, out)
        logger.info("twoshot: done, {} bytes", out.stat().st_size)
        return out.read_bytes()


async def generate_revshot(
    turns: list[tuple[str, bytes]],
    setting: str,
    left_desc: str,
    right_desc: str,
    fade: float = 0.3,
) -> bytes:
    """Shot-reverse-shot dialogue: ONE speaker per frame, cross-dissolve on
    speaker change (no hard cuts). Two single-person frames are generated once
    and reused for every turn of that speaker (so each character stays identical
    throughout). Speak animates a single full face natively (no crop/composite).

    turns: list of (side, wav_bytes), side "L"=ambassador (looks right),
    "R"=partner (looks left). Returns final mp4 (1920x1080 @ _TARGET_FPS).
    """
    if not turns:
        raise TwoShotError("no turns given")

    # side → (person description, facing). L faces right, R faces left → cut together = face-to-face.
    specs = {"L": (left_desc, "R"), "R": (right_desc, "L")}
    logger.info("revshot: generating single-speaker frames ({} turns)", len(turns))

    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        frame_url: dict[str, str] = {}
        frame_dim: dict[str, tuple[int, int]] = {}
        for side, (desc, facing) in specs.items():
            if not any(s == side for s, _ in turns):
                continue  # don't pay for a frame nobody speaks from
            img = await soul_image(_solo_frame_prompt(desc, facing, setting))
            fp = tdp / f"frame_{side}.jpg"
            fp.write_bytes(img)
            frame_dim[side] = _img_size(fp)
            frame_url[side] = await _upload(img, "image/jpeg")

        fits: list[Path] = []
        wavs: list[Path] = []
        for i, (side, wav_bytes) in enumerate(turns):
            wav = tdp / f"t{i}.wav"
            wav.write_bytes(wav_bytes)
            alen = _wav_sec(wav)
            fw, fh = frame_dim[side]
            logger.info("revshot: turn {} ({}) speak, audio {:.2f}s", i, side, alen)
            # Single full face → Speak animates it natively (long phrases chunked).
            raw = await _speak_full(frame_url[side], wav, alen, fw, fh, tdp, f"t{i}")
            fit = tdp / f"t{i}.mp4"
            _fit_turn(raw, wav, fit)
            fits.append(fit)
            wavs.append(wav)

        out = tdp / "final.mp4"
        _concat_xfade(fits, wavs, out, fade)
        # Guard against a silent xfade collapse (observed: 9s video over 40s
        # audio). If the cross-dissolve assembly came out far short, fall back to
        # the proven hard-cut concat reusing the SAME rendered clips — zero extra
        # Speak cost. A hard-cut full video beats a broken one; we only lose the
        # dissolves on this render.
        want = sum(_wav_sec(w) for w in wavs) - fade * (len(wavs) - 1)
        if _video_dur(out) < 0.9 * want:
            logger.warning(
                "revshot: xfade collapsed (video {:.1f}s < ~{:.1f}s), "
                "falling back to hard-cut concat", _video_dur(out), want,
            )
            out = tdp / "final_hardcut.mp4"
            _concat(fits, wavs, out)
        logger.info("revshot: done, {} bytes, video {:.1f}s",
                    out.stat().st_size, _video_dur(out))
        return out.read_bytes()
