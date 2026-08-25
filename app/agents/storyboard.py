from __future__ import annotations

from typing import Literal, Optional

from loguru import logger
from pydantic import BaseModel

from app.agents._utils import load_prompt, parse_llm_json
from app.agents.llm import complete

_PROMPT_TEMPLATE = load_prompt("storyboard")


SpeakerRole = Literal["ambassador", "partner", "trainer", "narrator"]
LocationKey = Literal[
    "premium_lounge",
    "tobacco_boutique",
    "specialty_tobacco_shop",
    "trainer_studio",
    "neutral",
]


class ScenePlan(BaseModel):
    idx: int
    type: Literal["avatar", "broll", "titre"]
    speech: str = ""
    visual_prompt: str = ""
    duration_sec: float = 10.0
    speaker: SpeakerRole = "ambassador"
    role_label: str = ""  # e.g. "Управляющий лаунжа", "Амбассадор WTO"
    location: LocationKey = "premium_lounge"
    background_image_key: Optional[str] = None  # S3 key set by step_generate_backgrounds


async def make_storyboard(script: str) -> list[ScenePlan]:
    prompt = _PROMPT_TEMPLATE.replace("{script}", script)
    logger.info("storyboard: generating scene plan, script={} chars", len(script))
    raw = await complete(prompt, max_tokens=8192)
    logger.debug("storyboard: raw len={}", len(raw))
    data = parse_llm_json(raw)
    scenes = [ScenePlan(**item) for item in data]
    logger.info("storyboard: {} scenes, total {:.0f}s", len(scenes), sum(s.duration_sec for s in scenes))
    return scenes
