"""One-off generator for an animated scene via fal.ai text-to-video.

Used to validate the approach of replacing HeyGen avatar overlays with
fully AI-generated character scenes. Default model: MiniMax Hailuo-02
standard (good for two-character interactions, ~$0.45 per 6s clip).

Usage:
    python -m scripts.gen_animated_scene
    python -m scripts.gen_animated_scene --duration 10
"""
from __future__ import annotations

import argparse
import asyncio
import time
from pathlib import Path

import httpx
from loguru import logger

from app.config import settings

_BASE = "https://queue.fal.run"
_DEFAULT_MODEL = "fal-ai/minimax/hailuo-02/standard/text-to-video"

DEFAULT_PROMPT = (
    "Wide cinematic shot inside a premium hookah lounge in Moscow at evening. "
    "A young female tobacco seller in elegant Deluxe Casual attire stands "
    "behind a polished walnut bar counter, holding a premium tobacco package, "
    "speaking and gesturing with the package toward a male customer in his 30s "
    "in business casual sitting on a leather stool across the counter. He nods "
    "thoughtfully, takes the package, examines it. Warm amber tungsten lighting "
    "from low pendant lamps, brass fixtures, ornate hookahs on shelves in the "
    "background, soft drifting smoke catches the light. Photorealistic, "
    "shallow depth of field, slow gentle camera push-in. No text overlays."
)


async def _submit(client: httpx.AsyncClient, prompt: str, duration: int, model: str) -> tuple[str, str, str]:
    headers = {
        "Authorization": f"Key {settings.fal_api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "prompt": prompt,
        "duration": str(duration),
        "prompt_optimizer": True,
    }
    r = await client.post(
        f"{_BASE}/{model}", headers=headers, json=payload, timeout=30.0
    )
    if r.status_code >= 400:
        raise RuntimeError(f"submit {r.status_code}: {r.text[:400]}")
    body = r.json()
    request_id = body.get("request_id")
    status_url = body.get("status_url")
    response_url = body.get("response_url")
    if not (request_id and status_url and response_url):
        raise RuntimeError(f"bad submit response: {body}")
    logger.info("submitted request_id={}", request_id)
    return request_id, status_url, response_url


async def _poll(client: httpx.AsyncClient, status_url: str, response_url: str) -> dict:
    headers = {"Authorization": f"Key {settings.fal_api_key}"}
    deadline = time.time() + 900.0
    last_status: str | None = None
    last_status: str | None = None
    while time.time() < deadline:
        r = await client.get(status_url, headers=headers, timeout=20.0)
        if r.status_code >= 400:
            raise RuntimeError(f"status {r.status_code}: {r.text[:200]}")
        body = r.json()
        status = body.get("status")
        if status != last_status:
            logger.info("status={}", status)
            last_status = status
        if status == "COMPLETED":
            r2 = await client.get(response_url, headers=headers, timeout=20.0)
            r2.raise_for_status()
            return r2.json()
        if status in ("FAILED", "ERROR"):
            raise RuntimeError(f"failed: {body}")
        await asyncio.sleep(4)
    raise RuntimeError("poll timeout 900s")


async def main(prompt: str, duration: int, model: str, out_path: Path) -> None:
    if not settings.fal_api_key:
        raise SystemExit("FAL_API_KEY not set")
    logger.info("model={} duration={}s", model, duration)
    logger.info("prompt: {!r}", prompt[:120] + "...")
    async with httpx.AsyncClient() as client:
        req_id, status_url, response_url = await _submit(client, prompt, duration, model)
        logger.info("status_url={}", status_url)
        result = await _poll(client, status_url, response_url)
        video = result.get("video") or {}
        url = video.get("url") if isinstance(video, dict) else None
        if not url:
            raise RuntimeError(f"no video url in result: {result}")
        logger.info("downloading {}", url)
        r = await client.get(url, timeout=120.0)
        r.raise_for_status()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(r.content)
    logger.info("saved {} ({} bytes)", out_path, out_path.stat().st_size)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--prompt", default=DEFAULT_PROMPT)
    p.add_argument("--duration", type=int, default=6, choices=[6, 10])
    p.add_argument("--model", default=_DEFAULT_MODEL)
    p.add_argument("--out", default="/app/test_output/scene_demo.mp4")
    args = p.parse_args()
    asyncio.run(main(args.prompt, args.duration, args.model, Path(args.out)))
