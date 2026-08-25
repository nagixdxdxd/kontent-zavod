"""Higgsfield Cloud API wrapper for text-to-image generation.

Uses the ``bytedance/seedream/v4/text-to-image`` application via the public
Cloud API. Auth is the custom scheme ``Authorization: Key {uuid}:{hex64}`` —
NOT HTTP Basic, despite what older docs claim.

Higgsfield jobs are async: submit → poll. Returns final image bytes (jpg/png)
or raises ``HiggsfieldError``.
"""
from __future__ import annotations

import asyncio
from typing import Any

import httpx
from loguru import logger
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from app.config import settings

_POLL_INTERVAL_SEC = 3.0
_POLL_TIMEOUT_SEC = 240.0
_DEFAULT_ASPECT = "16:9"


class HiggsfieldError(RuntimeError):
    pass


def _headers() -> dict[str, str]:
    if not settings.higgsfield_api_key:
        raise HiggsfieldError("higgsfield_api_key not set")
    return {
        "Authorization": f"Key {settings.higgsfield_api_key}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }


@retry(
    reraise=True,
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    retry=retry_if_exception_type(httpx.TransportError),
)
async def _submit_job(client: httpx.AsyncClient, prompt: str, *, aspect: str) -> str:
    payload: dict[str, Any] = {
        "application": settings.higgsfield_image_model,
        "arguments": {
            "prompt": prompt,
            "aspect_ratio": aspect,
        },
    }
    r = await client.post(
        f"{settings.higgsfield_base_url}/v1/jobs",
        headers=_headers(),
        json=payload,
        timeout=30.0,
    )
    if r.status_code >= 400:
        raise HiggsfieldError(f"submit {r.status_code}: {r.text[:300]}")
    body = r.json()
    job_id = (body.get("data") or body).get("id") or body.get("job_id")
    if not job_id:
        raise HiggsfieldError(f"no job id in response: {body}")
    return job_id


async def _poll_job(client: httpx.AsyncClient, job_id: str) -> str:
    """Poll the job until it reports a completed image URL."""
    deadline = asyncio.get_event_loop().time() + _POLL_TIMEOUT_SEC
    last_status: str | None = None
    while True:
        r = await client.get(
            f"{settings.higgsfield_base_url}/v1/jobs/{job_id}",
            headers=_headers(),
            timeout=20.0,
        )
        if r.status_code >= 400:
            raise HiggsfieldError(f"poll {r.status_code}: {r.text[:300]}")
        body = r.json()
        data = body.get("data") or body
        status = (data.get("status") or "").lower()
        if status != last_status:
            logger.debug("higgsfield poll: job_id={} status={}", job_id, status)
            last_status = status
        if status in ("completed", "succeeded", "success"):
            output = data.get("output") or data.get("result") or {}
            # Higgsfield outputs are commonly under output.images[0].url or output.url
            url: str | None = None
            if isinstance(output, dict):
                imgs = output.get("images")
                if isinstance(imgs, list) and imgs:
                    first = imgs[0]
                    if isinstance(first, dict):
                        url = first.get("url") or first.get("image_url")
                    elif isinstance(first, str):
                        url = first
                url = url or output.get("url") or output.get("image_url")
            elif isinstance(output, str):
                url = output
            if not url:
                raise HiggsfieldError(f"completed without image url: {body}")
            return url
        if status in ("failed", "error", "errored"):
            raise HiggsfieldError(f"job failed: {data.get('error') or data}")
        if asyncio.get_event_loop().time() > deadline:
            raise HiggsfieldError(f"poll timeout {_POLL_TIMEOUT_SEC}s, last_status={status}")
        await asyncio.sleep(_POLL_INTERVAL_SEC)


async def _download(client: httpx.AsyncClient, url: str) -> bytes:
    r = await client.get(url, timeout=60.0)
    if r.status_code >= 400:
        raise HiggsfieldError(f"download {r.status_code} for {url!r}")
    return r.content


_ASPECT_TO_WH = {
    "16:9": "2048x1152",
    "9:16": "1152x2048",
    "1:1": "1536x1536",
    "4:3": "1792x1344",
    "3:4": "1344x1792",
}


async def text_to_image(prompt: str, *, aspect: str = _DEFAULT_ASPECT) -> bytes:
    """Generate a single image via Higgsfield Soul (text2image). Returns raw bytes.

    Uses the working ``/v1/text2image/soul`` job-set API (the old ``/v1/jobs``
    path never existed on the platform). Auth needs api-key + secret.
    """
    wh = _ASPECT_TO_WH.get(aspect, "2048x1152")
    logger.info("higgsfield.text_to_image: {} chars, aspect={} ({})", len(prompt), aspect, wh)
    body = {
        "params": {
            "prompt": prompt,
            "width_and_height": wh,
            "quality": "1080p",
            "batch_size": 1,
            "enhance_prompt": False,
        }
    }
    async with httpx.AsyncClient() as client:
        r = await client.post(
            f"{settings.higgsfield_base_url}/v1/text2image/soul",
            headers=_vheaders(),
            json=body,
            timeout=60.0,
        )
        if r.status_code >= 400:
            raise HiggsfieldError(f"soul submit {r.status_code}: {r.text[:300]}")
        job_set_id = r.json().get("id")
        if not job_set_id:
            raise HiggsfieldError(f"soul: no job_set id in {r.json()}")
        url = await _poll_job_set(client, job_set_id, "img")
        data = await _download_url(client, url)
    logger.info("higgsfield.text_to_image: done, {} bytes", len(data))
    return data


# ── Talking-head avatar (Speak v2) ──────────────────────────────────────────
# Replaces the fal Kling i2v + fal sync-lipsync flow: one /v1/speak/higgsfield
# call turns a portrait + WAV voice into a lip-synced clip. Auth needs BOTH the
# api-key and the secret (the old text2image path above sent only the key).

import subprocess  # noqa: E402
from pathlib import Path  # noqa: E402

from app.integrations import fal  # noqa: E402
from app.integrations.kling import (  # noqa: E402
    LOUNGE_REF_PROMPT,
    TRAINER_REF_PROMPT,
    _concat,
    _probe_duration,
    _ref_key,
)

_SPEAK_SEGMENT_SEC = 15.0          # talking-head max duration per call
# Десяти минут не хватает: очередь Higgsfield регулярно длиннее самой генерации,
# а один talking-head идёт 7-8 минут. Значение берётся из настроек, чтобы не
# править код при следующем изменении их пропускной способности.
_SPEAK_POLL_TIMEOUT_SEC = settings.talkinghead_poll_timeout_sec
_SPEAK_PROMPTS = {
    "trainer": "A calm professional trainer-consultant in a charcoal sweater speaks "
               "to camera in a dark studio. Natural lip sync, subtle head movement, photorealistic.",
    "partner": "A young female tobacco seller in a cream silk blouse speaks calmly behind a "
               "premium lounge bar counter. Natural lip sync, subtle expression, photorealistic.",
    "ambassador": "A male customer in a navy blazer speaks calmly in a premium hookah lounge. "
                  "Natural lip sync, subtle head movement, photorealistic.",
}

_HF_REF_URLS: dict[str, str] = {}
_HF_REF_LOCK = asyncio.Lock()


def _key_secret() -> tuple[str, str]:
    """Resolve (uuid, secret). HIGGSFIELD_API_KEY may be the bare UUID or the
    combined ``uuid:secret`` form; HIGGSFIELD_SECRET is the fallback secret."""
    raw = settings.higgsfield_api_key or ""
    if ":" in raw:
        key_uuid, secret = raw.split(":", 1)
    else:
        key_uuid, secret = raw, settings.higgsfield_secret
    if not key_uuid or not secret:
        raise HiggsfieldError("higgsfield api key/secret not set")
    return key_uuid, secret


def _vheaders() -> dict[str, str]:
    key_uuid, secret = _key_secret()
    return {
        "hf-api-key": key_uuid,
        "hf-secret": secret,
        "Authorization": f"Key {key_uuid}:{secret}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def _work_dir(task_id: int) -> Path:
    return Path(f"/app/test_output/hf_task_{task_id}")


_UPLOAD_ATTEMPTS = 3


async def _upload_bytes(client: httpx.AsyncClient, data: bytes, content_type: str) -> str:
    """Two-phase Higgsfield upload: presign → PUT raw bytes → public_url.

    S3 периодически отдаёт на PUT ``SignatureDoesNotMatch``. Подпись привязана к
    конкретной выданной ссылке, поэтому повтор делаем с нуля — с новым presign,
    а не тем же upload_url. В конвейере аплоад идёт на каждую реплику, и один
    такой отказ иначе роняет всю задачу на середине.
    """
    last = ""
    for attempt in range(1, _UPLOAD_ATTEMPTS + 1):
        r = await client.post(
            f"{settings.higgsfield_base_url}/files/generate-upload-url",
            headers=_vheaders(),
            json={"content_type": content_type},
            timeout=30.0,
        )
        if r.status_code >= 400:
            raise HiggsfieldError(f"presign {r.status_code}: {r.text[:200]}")
        body = r.json()
        public_url, upload_url = body["public_url"], body["upload_url"]
        # Заголовки берём из ответа presign: подпись покрывает не только
        # content-type, но и x-amz-tagging. Пошлёшь не тот набор — S3 ответит
        # SignatureDoesNotMatch, и повторять бесполезно, подпись не сойдётся.
        upload_headers = body.get("upload_headers") or {"Content-Type": content_type}
        pr = await client.put(
            upload_url, content=data, headers=upload_headers, timeout=120.0
        )
        if pr.status_code < 400:
            return public_url
        last = f"{pr.status_code}: {pr.text[:160]}"
        logger.warning(
            "higgsfield upload: попытка {}/{} не прошла — {}", attempt, _UPLOAD_ATTEMPTS, last
        )
        await asyncio.sleep(2.0 * attempt)
    raise HiggsfieldError(f"upload PUT после {_UPLOAD_ATTEMPTS} попыток — {last}")


async def _speak_submit(
    client: httpx.AsyncClient, image_url: str, audio_url: str, prompt: str, duration: int
) -> str:
    body = {
        "params": {
            "input_image": {"type": "image_url", "image_url": image_url},
            "input_audio": {"type": "audio_url", "audio_url": audio_url},
            "prompt": prompt,
            "quality": "high",
            "duration": duration,
            "enhance_prompt": False,
            "seed": 42,
        }
    }
    r = await client.post(
        f"{settings.higgsfield_base_url}/v1/speak/higgsfield",
        headers=_vheaders(),
        json=body,
        timeout=60.0,
    )
    if r.status_code >= 400:
        raise HiggsfieldError(f"speak submit {r.status_code}: {r.text[:300]}")
    job_set_id = r.json().get("id")
    if not job_set_id:
        raise HiggsfieldError(f"speak: no job_set id in {r.json()}")
    return job_set_id


async def _poll_job_set(client: httpx.AsyncClient, job_set_id: str, label: str) -> str:
    """Poll /v1/job-sets/{id} until all jobs complete; return full-quality video URL."""
    deadline = asyncio.get_event_loop().time() + _SPEAK_POLL_TIMEOUT_SEC
    last: str | None = None
    while True:
        r = await client.get(
            f"{settings.higgsfield_base_url}/v1/job-sets/{job_set_id}",
            headers=_vheaders(),
            timeout=30.0,
        )
        if r.status_code >= 400:
            raise HiggsfieldError(f"job-set {r.status_code}: {r.text[:200]}")
        jobs = r.json().get("jobs") or []
        statuses = [(j.get("status") or "").lower() for j in jobs]
        snap = ",".join(statuses)
        if snap != last:
            logger.info("higgsfield speak {} status={}", label, snap)
            last = snap
        if jobs and all(s == "completed" for s in statuses):
            res = jobs[0].get("results") or {}
            url = (res.get("raw") or {}).get("url") or (res.get("min") or {}).get("url")
            if not url:
                raise HiggsfieldError(f"speak {label} completed without url: {jobs[0]}")
            return url
        if any(s in ("failed", "error", "nsfw") for s in statuses):
            raise HiggsfieldError(f"speak {label} failed: {statuses}")
        if asyncio.get_event_loop().time() > deadline:
            raise HiggsfieldError(f"speak {label} poll timeout, last={last}")
        await asyncio.sleep(5.0)


async def _download_url(client: httpx.AsyncClient, url: str) -> bytes:
    r = await client.get(url, timeout=180.0, headers={"Connection": "close"})
    if r.status_code >= 400:
        raise HiggsfieldError(f"download {r.status_code} for {url!r}")
    return r.content


async def _ref_url(client: httpx.AsyncClient, speaker: str, work: Path) -> str:
    """Reference portrait, generated via fal image-gen then uploaded to Higgsfield."""
    key = _ref_key(speaker)
    async with _HF_REF_LOCK:
        if key in _HF_REF_URLS:
            return _HF_REF_URLS[key]
        ref_path = work / f"{key}_ref.jpg"
        if not ref_path.exists() or ref_path.stat().st_size < 30_000:
            prompt = TRAINER_REF_PROMPT if key == "trainer" else LOUNGE_REF_PROMPT
            logger.info("higgsfield: generating {} reference image", key)
            ref_path.write_bytes(await text_to_image(prompt, aspect="16:9"))
        url = await _upload_bytes(client, ref_path.read_bytes(), "image/jpeg")
        _HF_REF_URLS[key] = url
        logger.info("higgsfield: {} ref uploaded", key)
        return url


def _round_duration(seconds: float) -> int:
    return 5 if seconds <= 5 else 10 if seconds <= 10 else 15


def _wav_chunks(voice_mp3: Path, work: Path, total: float) -> list[tuple[Path, int]]:
    """Split mp3 voice into <=15s WAV chunks; pair each with its rounded 5/10/15 duration."""
    n = max(1, int((total + _SPEAK_SEGMENT_SEC - 0.01) // _SPEAK_SEGMENT_SEC))
    out: list[tuple[Path, int]] = []
    for i in range(n):
        start = i * _SPEAK_SEGMENT_SEC
        wav = work / f"{voice_mp3.stem}_p{i}.wav"
        args = ["-y", "-loglevel", "error", "-i", str(voice_mp3), "-ss", str(start)]
        if i < n - 1:
            args += ["-t", str(_SPEAK_SEGMENT_SEC)]
            seg_dur = _SPEAK_SEGMENT_SEC
        else:
            seg_dur = total - start
        args += ["-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)]
        subprocess.run(["ffmpeg", *args], check=True)
        out.append((wav, _round_duration(seg_dur)))
    return out


async def generate_avatar_clip(
    task_id: int, scene_idx: int, speaker: str, voice_bytes: bytes
) -> bytes:
    """Per-scene talking-head avatar via Higgsfield Speak v2. Same contract as kling."""
    work = _work_dir(task_id)
    work.mkdir(parents=True, exist_ok=True)
    voice_mp3 = work / f"voice_{scene_idx:02d}.mp3"
    voice_mp3.write_bytes(voice_bytes)
    total = _probe_duration(voice_mp3)
    prompt = _SPEAK_PROMPTS.get(speaker, _SPEAK_PROMPTS["ambassador"])

    async with httpx.AsyncClient() as client:
        image_url = await _ref_url(client, speaker, work)
        chunks = _wav_chunks(voice_mp3, work, total)
        logger.info(
            "higgsfield: scene {} voice {:.1f}s -> {} talking-head part(s)",
            scene_idx, total, len(chunks),
        )
        parts: list[Path] = []
        for i, (wav, duration) in enumerate(chunks):
            label = f"s{scene_idx}p{i}"
            out = work / f"hf_{scene_idx:02d}_p{i}.mp4"
            if out.exists() and out.stat().st_size > 100_000:
                logger.info("higgsfield: {} cached", label)
                parts.append(out)
                continue
            audio_url = await _upload_bytes(client, wav.read_bytes(), "audio/x-wav")
            job_set_id = await _speak_submit(client, image_url, audio_url, prompt, duration)
            url = await _poll_job_set(client, job_set_id, label)
            out.write_bytes(await _download_url(client, url))
            logger.info("higgsfield: {} saved {} bytes", label, out.stat().st_size)
            parts.append(out)

    if len(parts) == 1:
        return parts[0].read_bytes()
    merged = work / f"avatar_{scene_idx:02d}.mp4"
    _concat(parts, merged)
    return merged.read_bytes()
