"""fal.ai sync API wrapper for text-to-image generation.

Hits the synchronous endpoint ``https://fal.run/{model}`` which blocks until
generation is finished — Flux 1.1 Pro typically returns in 5–15 s, well within
HTTP timeouts. Auth header: ``Authorization: Key {FAL_KEY}``.
"""
from __future__ import annotations

import httpx
from loguru import logger
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from app.config import settings

_BASE = "https://fal.run"
_DEFAULT_TIMEOUT = 90.0

# fal image_size presets — map aspect ratio strings into preset names.
_ASPECT_TO_SIZE = {
    "16:9": "landscape_16_9",
    "4:3": "landscape_4_3",
    "1:1": "square_hd",
    "3:4": "portrait_4_3",
    "9:16": "portrait_16_9",
}


class FalError(RuntimeError):
    pass


def _headers() -> dict[str, str]:
    if not settings.fal_api_key:
        raise FalError("fal_api_key not set")
    return {
        "Authorization": f"Key {settings.fal_api_key}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }


@retry(
    reraise=True,
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    retry=retry_if_exception_type(httpx.TransportError),
)
async def _submit_sync(
    client: httpx.AsyncClient, prompt: str, *, image_size: str, model: str
) -> str:
    payload = {
        "prompt": prompt,
        "image_size": image_size,
        "num_images": 1,
        "output_format": "jpeg",
        "enable_safety_checker": True,
    }
    r = await client.post(
        f"{_BASE}/{model}",
        headers=_headers(),
        json=payload,
        timeout=_DEFAULT_TIMEOUT,
    )
    if r.status_code >= 400:
        raise FalError(f"submit {r.status_code}: {r.text[:300]}")
    body = r.json()
    images = body.get("images") or []
    if not images:
        raise FalError(f"no images in response: {body}")
    first = images[0]
    url = first.get("url") if isinstance(first, dict) else None
    if not url:
        raise FalError(f"no image url in response: {body}")
    return url


async def _download(client: httpx.AsyncClient, url: str) -> bytes:
    r = await client.get(url, timeout=60.0)
    if r.status_code >= 400:
        raise FalError(f"download {r.status_code} for {url!r}")
    return r.content


async def text_to_image(prompt: str, *, aspect: str = "16:9") -> bytes:
    """Generate a single image from a text prompt. Returns raw bytes (jpg)."""
    if not settings.fal_api_key:
        raise FalError("fal_api_key not set")
    image_size = _ASPECT_TO_SIZE.get(aspect, "landscape_16_9")
    logger.info(
        "fal.text_to_image: model={} {} chars aspect={}",
        settings.fal_image_model, len(prompt), aspect,
    )
    async with httpx.AsyncClient() as client:
        url = await _submit_sync(
            client, prompt, image_size=image_size, model=settings.fal_image_model
        )
        data = await _download(client, url)
    logger.info("fal.text_to_image: done, {} bytes", len(data))
    return data
