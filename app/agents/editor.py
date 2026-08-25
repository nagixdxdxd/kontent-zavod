from __future__ import annotations

import json
from typing import Literal

from loguru import logger
from pydantic import BaseModel, Field

from app.agents._utils import load_prompt, parse_llm_json
from app.agents.llm import complete
from app.agents.storyboard import LocationKey, ScenePlan, SpeakerRole

_PROMPT_TEMPLATE = load_prompt("editor")


class Caption(BaseModel):
    text: str
    from_sec: float
    to_sec: float


class LowerThird(BaseModel):
    name: str
    title: str = ""


class KeyPoint(BaseModel):
    """Bullet thesis surfaced as overlay text during the scene."""
    text: str
    from_sec: float = 0.0
    to_sec: float = 0.0


class NumberCallout(BaseModel):
    """A specific number/calc the speaker references — rendered marker-board
    style as a separate visual emphasis during the speech."""
    label: str
    value: str
    from_sec: float
    to_sec: float


class EditedScene(BaseModel):
    idx: int
    type: Literal["avatar", "titre"]
    speech: str = ""
    visual_prompt: str = ""
    duration_sec: float = 10.0
    transition_in: Literal["cut", "fade"] = "fade"
    transition_duration_sec: float = 0.4
    captions: list[Caption] = Field(default_factory=list)
    key_points: list[KeyPoint] = Field(default_factory=list)
    number_callouts: list[NumberCallout] = Field(default_factory=list)
    lower_third: LowerThird | None = None
    emphasis_color: str | None = None
    speaker: SpeakerRole = "ambassador"
    role_label: str = ""
    location: LocationKey = "premium_lounge"
    background_image_key: str | None = None
    trainer_cutin: bool = False  # visually frame as didactic insert
    chapter_idx: int = 0  # publish-time grouping: scenes with same idx → one short video


class BGM(BaseModel):
    track: str
    volume: float = 0.15


class Chapter(BaseModel):
    idx: int
    title: str
    summary: str = ""


class EditPlan(BaseModel):
    scenes: list[EditedScene]
    intro_title: str = "Контент-завод"
    outro_cta: str = "Пройди тест по ссылке"
    bgm: BGM | None = None
    chapters: list[Chapter] = Field(default_factory=list)


async def make_edit_plan(script: str, scenes: list[ScenePlan]) -> EditPlan:
    scenes_json = json.dumps([s.model_dump() for s in scenes], ensure_ascii=False)
    prompt = (
        _PROMPT_TEMPLATE
        .replace("{script}", script)
        .replace("{scenes_json}", scenes_json)
    )
    logger.info("editor: enriching {} scenes", len(scenes))
    raw = await complete(prompt, max_tokens=32000)
    logger.debug("editor: raw len={}", len(raw))
    data = parse_llm_json(raw)
    plan = EditPlan(**data)
    logger.info(
        "editor: done, {} scenes, bgm={}, intro={!r}",
        len(plan.scenes),
        plan.bgm.track if plan.bgm else None,
        plan.intro_title[:40],
    )
    return plan
