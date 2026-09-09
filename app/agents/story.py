"""Агент-режиссёр формата «история»: задача → закадровый текст + кадры под него.

Отличается от сториборда обычного пайплайна тем, что в кадре никто не говорит:
план описывается как самостоятельная картинка с одним физическим действием, а
речь идёт поверх. Поэтому текст и картинка планируются вместе, одним проходом —
иначе кадр перестаёт попадать в смысловой блок.
"""
from __future__ import annotations

from dataclasses import dataclass

from loguru import logger

from app.agents._utils import load_prompt, parse_llm_json
from app.agents.context import build_for_brief
from app.agents.llm import complete
from app.config import settings
from app.refs import notes_block

_PROMPT = load_prompt("story")


@dataclass(slots=True)
class Shot:
    idx: int
    text: str            # закадровый текст этого плана, по-русски
    image: str           # промт кадра, по-английски
    motion: str          # промт оживления, по-английски
    product: bool = False  # в кадре настоящая продукция → подкладываем фото-референсы


async def make_story(
    brief: str, *, min_shots: int = 6, max_shots: int = 12, note: str | None = None
) -> list[Shot]:
    """`note` — замечания автора к прошлому варианту: он их и правит."""
    if note:
        brief = f"{brief.strip()}\n\nЗАМЕЧАНИЯ К ПРОШЛОМУ ВАРИАНТУ, учти их: {note.strip()}"
    prompt = _PROMPT.format(
        brief=brief.strip(),
        product_context=build_for_brief(brief) + await notes_block(),
        min_shots=min_shots,
        max_shots=max_shots,
    )
    raw = await complete(prompt, max_tokens=16000,
                         model=settings.scriptwriter_model or None)
    data = parse_llm_json(raw)
    if not isinstance(data, list):
        raise ValueError(f"режиссёр вернул не список планов: {raw[:200]}")

    shots: list[Shot] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        image = str(item.get("image") or "").strip()
        if not text or not image:
            continue
        shots.append(
            Shot(
                idx=len(shots),
                text=text,
                image=image,
                motion=str(item.get("motion") or "").strip()
                or "Small natural movement in the frame, slow push-in, one continuous take.",
                product=bool(item.get("product")),
            )
        )
    if not shots:
        raise ValueError(f"режиссёр не дал ни одного пригодного плана: {raw[:200]}")

    shots = shots[:max_shots]
    logger.info(
        "make_story: {} планов, закадровый текст {} знаков",
        len(shots), sum(len(s.text) for s in shots),
    )
    return shots
