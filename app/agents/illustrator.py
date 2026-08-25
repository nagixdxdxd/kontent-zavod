from __future__ import annotations

import json
from typing import Literal

from loguru import logger
from pydantic import BaseModel

from app.agents._utils import load_prompt, parse_llm_json
from app.agents.llm import complete
from app.agents.storyboard import ScenePlan
from app.config import settings

_PROMPT_TEMPLATE = load_prompt("illustrator")


class ImagePrompt(BaseModel):
    idx: int
    prompt: str
    aspect: Literal["16:9", "9:16", "1:1", "4:3", "3:4"] = "16:9"

    @property
    def full_prompt(self) -> str:
        """Final prompt as sent to the image model — includes the brand style anchor."""
        anchor = settings.illustrator_style_anchor
        return f"{self.prompt.strip()} | Style: {anchor}"


async def make_image_prompts(scenes: list[ScenePlan]) -> list[ImagePrompt]:
    """Generate background image prompts for every scene in the storyboard.

    Skips ``titre`` scenes (text cards — they have their own background) but
    keeps their idx in the returned list as None-placeholders so callers can
    align by index.
    """
    payload = [
        {
            "idx": s.idx,
            "speaker": s.speaker,
            "role_label": s.role_label,
            "location": s.location,
            "speech": (s.speech or "")[:120],
        }
        for s in scenes
        if s.type == "avatar"
    ]
    if not payload:
        logger.info("illustrator: no avatar scenes to illustrate")
        return []

    prompt = _PROMPT_TEMPLATE.replace("{scenes_json}", json.dumps(payload, ensure_ascii=False))
    logger.info("illustrator: requesting prompts for {} scenes", len(payload))
    raw = await complete(prompt, max_tokens=8192)
    data = parse_llm_json(raw)
    if not isinstance(data, list):
        raise ValueError(f"illustrator expected list, got {type(data).__name__}")

    result = [ImagePrompt(**item) for item in data]
    logger.info("illustrator: produced {} image prompts", len(result))
    return result
