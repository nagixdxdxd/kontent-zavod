from __future__ import annotations

from typing import Any

import httpx
from loguru import logger

from app.config import settings


async def render(
    scene_plans: list[dict[str, Any]],
    assets: dict[str, str],
    edit_plan: dict[str, Any] | None = None,
) -> bytes:
    payload: dict[str, Any] = {"scenePlans": scene_plans, "assets": assets}
    if edit_plan is not None:
        payload["editPlan"] = edit_plan
    logger.info("remotion.render: {} scenes → POST {}/render", len(scene_plans), settings.remotion_service_url)
    async with httpx.AsyncClient(timeout=3600) as client:
        response = await client.post(f"{settings.remotion_service_url}/render", json=payload)
        response.raise_for_status()
        return response.content
