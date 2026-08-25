"""Агент-сценарист формата «диалог»: задача → реплики двух героев с настроением.

Настроение планируется вместе с текстом: на нейтральном промте оживление даёт
одну и ту же улыбку в камеру независимо от того, что герой говорит.
"""
from __future__ import annotations

from dataclasses import dataclass

from loguru import logger

from app.agents._utils import load_prompt, parse_llm_json
from app.agents.context import build_for_brief
from app.agents.llm import complete
from app.config import settings
from app.refs import notes_block

_PROMPT = load_prompt("dialog")

WHO = ("owner", "manager")
_FALLBACK_MOOD = "speaks calmly and clearly, steady gaze, small natural head movement"


@dataclass(slots=True)
class Turn:
    idx: int
    who: str    # owner | manager
    text: str   # реплика, по-русски
    mood: str   # как держится в кадре, по-английски


async def make_dialog(
    brief: str, *, min_turns: int = 4, max_turns: int = 8, note: str | None = None
) -> list[Turn]:
    """`note` — замечания автора к прошлому варианту: он их и правит."""
    if note:
        brief = f"{brief.strip()}\n\nЗАМЕЧАНИЯ К ПРОШЛОМУ ВАРИАНТУ, учти их: {note.strip()}"
    prompt = _PROMPT.format(
        brief=brief.strip(),
        product_context=build_for_brief(brief) + await notes_block(),
        min_turns=min_turns,
        max_turns=max_turns,
    )
    raw = await complete(prompt, max_tokens=3000,
                         model=settings.scriptwriter_model or None)
    data = parse_llm_json(raw)
    if not isinstance(data, list):
        raise ValueError(f"сценарист вернул не список реплик: {raw[:200]}")

    turns: list[Turn] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        who = str(item.get("who") or "").strip().lower()
        if who not in WHO:
            # Чередование — единственная разумная догадка: реплики идут по очереди.
            who = WHO[len(turns) % 2]
        turns.append(
            Turn(
                idx=len(turns),
                who=who,
                text=text,
                mood=str(item.get("mood") or "").strip() or _FALLBACK_MOOD,
            )
        )
    if not turns:
        raise ValueError(f"сценарист не дал ни одной реплики: {raw[:200]}")

    turns = turns[:max_turns]
    logger.info("make_dialog: {} реплик", len(turns))
    return turns
