from __future__ import annotations

import asyncio
from typing import Any

import httpx
from loguru import logger
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from app.config import settings

_BASE = "https://api.heygen.com"
_POLL_INTERVAL_SEC = 4.0
_POLL_TIMEOUT_SEC = 600.0
_DEFAULT_DIMENSION = {"width": 1280, "height": 720}


class HeyGenError(RuntimeError):
    pass


def _headers() -> dict[str, str]:
    return {"X-Api-Key": settings.heygen_api_key, "Accept": "application/json"}


@retry(
    reraise=True,
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    retry=retry_if_exception_type(httpx.TransportError),
)
async def _submit(
    client: httpx.AsyncClient,
    text: str,
    audio_asset_id: str | None = None,
    avatar_id: str | None = None,
) -> str:
    if audio_asset_id:
        voice_block: dict[str, Any] = {
            "type": "audio",
            "audio_asset_id": audio_asset_id,
        }
    else:
        voice_block = {
            "type": "text",
            "input_text": text,
            "voice_id": settings.heygen_voice_id,
        }
    payload: dict[str, Any] = {
        "video_inputs": [
            {
                "character": {
                    "type": "talking_photo",
                    "talking_photo_id": avatar_id or settings.heygen_avatar_id,
                },
                "voice": voice_block,
            }
        ],
        "dimension": _DEFAULT_DIMENSION,
    }
    r = await client.post(
        f"{_BASE}/v2/video/generate", headers=_headers(), json=payload, timeout=30.0
    )
    if r.status_code >= 400:
        raise HeyGenError(f"submit {r.status_code}: {r.text}")
    body = r.json()
    if body.get("error"):
        raise HeyGenError(f"submit error: {body['error']}")
    video_id = (body.get("data") or {}).get("video_id")
    if not video_id:
        raise HeyGenError(f"no video_id in response: {body}")
    return video_id


async def _poll(client: httpx.AsyncClient, video_id: str) -> str:
    deadline = asyncio.get_event_loop().time() + _POLL_TIMEOUT_SEC
    last_status: str | None = None
    while True:
        r = await client.get(
            f"{_BASE}/v1/video_status.get",
            params={"video_id": video_id},
            headers=_headers(),
            timeout=20.0,
        )
        if r.status_code >= 400:
            raise HeyGenError(f"status {r.status_code}: {r.text}")
        body = r.json()
        if body.get("code") not in (100, None):
            raise HeyGenError(f"status code {body.get('code')}: {body.get('message')}")
        data = body.get("data") or {}
        status = data.get("status")
        if status != last_status:
            logger.debug("heygen poll: video_id={} status={}", video_id, status)
            last_status = status
        if status == "completed":
            url = data.get("video_url")
            if not url:
                raise HeyGenError(f"completed without video_url: {body}")
            return url
        if status == "failed":
            raise HeyGenError(f"render failed: {data.get('error')}")
        if asyncio.get_event_loop().time() > deadline:
            raise HeyGenError(f"poll timeout {_POLL_TIMEOUT_SEC}s, last_status={status}")
        await asyncio.sleep(_POLL_INTERVAL_SEC)


async def _download(client: httpx.AsyncClient, url: str) -> bytes:
    r = await client.get(url, timeout=120.0)
    if r.status_code >= 400:
        raise HeyGenError(f"download {r.status_code}")
    return r.content


_UPLOAD_BASE = "https://upload.heygen.com"


@retry(
    reraise=True,
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    retry=retry_if_exception_type(httpx.TransportError),
)
async def upload_audio(audio_bytes: bytes, content_type: str = "audio/mpeg") -> str:
    if not settings.heygen_api_key:
        raise HeyGenError("heygen_api_key not set")
    headers = {
        "X-Api-Key": settings.heygen_api_key,
        "Content-Type": content_type,
    }
    async with httpx.AsyncClient(timeout=120.0) as client:
        r = await client.post(
            f"{_UPLOAD_BASE}/v1/asset",
            headers=headers,
            content=audio_bytes,
        )
        if r.status_code >= 400:
            raise HeyGenError(f"upload_audio {r.status_code}: {r.text[:300]}")
        body = r.json()
    data = body.get("data") or {}
    asset_id = data.get("id")
    if not asset_id:
        raise HeyGenError(f"no asset id in response: {body}")
    logger.info("heygen.upload_audio: {} bytes → asset_id={}", len(audio_bytes), asset_id)
    return asset_id


async def generate_avatar(
    text: str,
    voice_id: str | None = None,
    audio_asset_id: str | None = None,
    avatar_id: str | None = None,
) -> bytes:
    resolved_avatar = avatar_id or settings.heygen_avatar_id
    if not settings.heygen_api_key or not resolved_avatar:
        raise HeyGenError("heygen_api_key or avatar_id not set")
    if audio_asset_id:
        logger.info(
            "heygen.generate_avatar: avatar={}, mode=audio_asset_id={}",
            resolved_avatar,
            audio_asset_id,
        )
    else:
        if voice_id and voice_id != settings.heygen_voice_id:
            logger.debug("heygen: ignoring caller voice_id={!r}", voice_id)
        logger.info(
            "heygen.generate_avatar: {} chars, avatar={}, mode=text",
            len(text),
            resolved_avatar,
        )
    async with httpx.AsyncClient() as client:
        video_id = await _submit(
            client, text, audio_asset_id=audio_asset_id, avatar_id=resolved_avatar
        )
        logger.info("heygen.generate_avatar: submitted, video_id={}", video_id)
        url = await _poll(client, video_id)
        data = await _download(client, url)
    logger.info("heygen.generate_avatar: done, {} bytes", len(data))
    return data
