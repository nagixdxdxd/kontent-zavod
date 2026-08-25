"""Batch generator: produce several variation clips of the same scene.

Reads a list of prompts, fans them out in parallel through fal.ai Hailuo-02
standard, saves each as clip_NN.mp4 in test_output. For demo / preview.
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
_MODEL = "fal-ai/minimax/hailuo-02/standard/text-to-video"

PROMPTS = [
    # Clip 1: partner examining the product close-up
    "Medium shot inside a premium hookah lounge in Moscow at evening, focus on a young female tobacco manager in elegant Deluxe Casual attire holding a premium tobacco package, examining it closely with focused attention, turning it in her hands, soft warm amber tungsten lighting on her face, dark walnut bar counter foreground, ornate brass hookah blurred in background, photorealistic, shallow depth of field, slow gentle camera push-in.",
    # Clip 2: ambassador presenting, gesturing
    "Medium shot inside a premium hookah lounge at evening, a male tobacco ambassador in his thirties in business casual leans forward across a polished walnut bar counter, gesturing expressively with his hand while explaining, calm confident posture, partner's hands and the tobacco package visible in foreground, warm amber light, brass fixtures, dark wood, photorealistic, shallow depth of field, subtle camera dolly left to right.",
    # Clip 3: handshake / agreement moment
    "Wide cinematic shot inside a premium hookah lounge at evening, a young female tobacco manager and a male ambassador in his thirties shaking hands warmly across a polished walnut bar counter, both smiling slightly, premium tobacco package sitting on the counter between them, ornate hookahs on shelves in soft bokeh background, warm amber tungsten lighting, brass details catch the light, photorealistic, slow gentle pull-back camera.",
]


async def _generate_one(client: httpx.AsyncClient, idx: int, prompt: str, out_dir: Path) -> Path:
    headers = {
        "Authorization": f"Key {settings.fal_api_key}",
        "Content-Type": "application/json",
    }
    payload = {"prompt": prompt, "duration": "10", "prompt_optimizer": True}
    r = await client.post(f"{_BASE}/{_MODEL}", headers=headers, json=payload, timeout=30.0)
    r.raise_for_status()
    body = r.json()
    request_id = body["request_id"]
    status_url = body["status_url"]
    response_url = body["response_url"]
    logger.info("clip {}: submitted request_id={}", idx, request_id)

    deadline = time.time() + 900.0
    last_status = None
    while time.time() < deadline:
        rr = await client.get(status_url, headers=headers, timeout=20.0)
        rr.raise_for_status()
        st = rr.json().get("status")
        if st != last_status:
            logger.info("clip {}: status={}", idx, st)
            last_status = st
        if st == "COMPLETED":
            break
        if st in ("FAILED", "ERROR"):
            raise RuntimeError(f"clip {idx} failed: {rr.text[:200]}")
        await asyncio.sleep(4)

    rr = await client.get(response_url, headers=headers, timeout=20.0)
    rr.raise_for_status()
    video = rr.json().get("video") or {}
    url = video.get("url")
    if not url:
        raise RuntimeError(f"clip {idx}: no video url")
    rrr = await client.get(url, timeout=120.0)
    rrr.raise_for_status()
    out_path = out_dir / f"clip_{idx:02d}.mp4"
    out_path.write_bytes(rrr.content)
    logger.info("clip {}: saved {} ({} bytes)", idx, out_path, len(rrr.content))
    return out_path


async def main(out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    async with httpx.AsyncClient() as client:
        results = await asyncio.gather(
            *(_generate_one(client, i, p, out_dir) for i, p in enumerate(PROMPTS, start=1)),
            return_exceptions=True,
        )
    for i, r in enumerate(results, start=1):
        if isinstance(r, Exception):
            logger.error("clip {} failed: {}", i, r)
        else:
            print(f"clip_{i:02d}.mp4 ready")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--out", default="/app/test_output")
    args = p.parse_args()
    asyncio.run(main(Path(args.out)))
