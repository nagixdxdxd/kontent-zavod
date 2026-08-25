"""Стоковые биролы: Pexels + Pixabay.

Бесплатная альтернатива генерации: перебивка со стока стоит 0 ₽ против
~20 ₽ за сгенерированную. Higgsfield остаётся для кадров, которых на
стоках нет в принципе (продукт, бренд, конкретная сцена).
"""
from __future__ import annotations

from dataclasses import dataclass

import httpx
from loguru import logger

from app.config import settings

_TIMEOUT = httpx.Timeout(30.0, connect=10.0)


@dataclass
class StockClip:
    url: str
    width: int
    height: int
    duration_sec: float
    source: str
    query: str = ""


def available() -> bool:
    return bool(settings.pexels_api_key or settings.pixabay_api_key)


async def _pexels(query: str, *, limit: int) -> list[StockClip]:
    if not settings.pexels_api_key:
        return []
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        resp = await client.get(
            "https://api.pexels.com/videos/search",
            params={"query": query, "per_page": limit, "orientation": "landscape", "size": "medium"},
            headers={"Authorization": settings.pexels_api_key},
        )
        resp.raise_for_status()
        data = resp.json()

    clips: list[StockClip] = []
    for video in data.get("videos") or []:
        files = [f for f in video.get("video_files") or [] if f.get("link")]
        if not files:
            continue
        # Ближайший к 1080p по высоте — крупнее качать незачем.
        best = min(files, key=lambda f: abs((f.get("height") or 0) - 1080))
        clips.append(
            StockClip(
                url=best["link"],
                width=int(best.get("width") or 0),
                height=int(best.get("height") or 0),
                duration_sec=float(video.get("duration") or 0),
                source="pexels",
                query=query,
            )
        )
    return clips


async def _pixabay(query: str, *, limit: int) -> list[StockClip]:
    if not settings.pixabay_api_key:
        return []
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        resp = await client.get(
            "https://pixabay.com/api/videos/",
            params={"key": settings.pixabay_api_key, "q": query, "per_page": limit},
        )
        resp.raise_for_status()
        data = resp.json()

    clips: list[StockClip] = []
    for hit in data.get("hits") or []:
        variant = (hit.get("videos") or {}).get("large") or (hit.get("videos") or {}).get("medium")
        if not variant or not variant.get("url"):
            continue
        clips.append(
            StockClip(
                url=variant["url"],
                width=int(variant.get("width") or 0),
                height=int(variant.get("height") or 0),
                duration_sec=float(hit.get("duration") or 0),
                source="pixabay",
                query=query,
            )
        )
    return clips


async def search(query: str, *, limit: int = 5) -> list[StockClip]:
    """Ищем в Pexels, при пустом результате — в Pixabay."""
    for provider in (_pexels, _pixabay):
        try:
            clips = await provider(query, limit=limit)
        except Exception as exc:
            logger.warning("stock: {} failed for {!r}: {}", provider.__name__, query, exc)
            continue
        if clips:
            logger.info("stock: {!r} → {} клипов ({})", query, len(clips), clips[0].source)
            return clips
    logger.info("stock: ничего не найдено по {!r}", query)
    return []


async def download(clip: StockClip) -> bytes:
    async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=10.0), follow_redirects=True) as client:
        resp = await client.get(clip.url)
        resp.raise_for_status()
        return resp.content
