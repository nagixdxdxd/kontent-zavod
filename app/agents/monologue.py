"""Агент-монологист: задача сотрудника → реплики для говорящей головы.

Отличается от сценариста (`scriptwriter.py`) тем, что пишет не сценку с
несколькими персонажами, а монолог одного человека в камеру, уже разбитый на
реплики нужной длины. Резать готовую прозу постфактум хуже: разрыв попадает
не туда, где заканчивается мысль.
"""
from __future__ import annotations

from loguru import logger

from app.agents._utils import load_prompt, parse_llm_json
from app.agents.context import build_for_brief
from app.agents.llm import complete
from app.config import settings

_PROMPT = load_prompt("monologue")

# Потолок озвучки одной реплики — 15 секунд у talking-head. По замерам речь
# идёт примерно 14 знаков в секунду, отсюда и запас.
MAX_CHARS_PER_LINE = 190


def _shorten(lines: list[str]) -> list[str]:
    """Режет слишком длинные реплики по границе предложения."""
    out: list[str] = []
    for line in lines:
        if len(line) <= MAX_CHARS_PER_LINE:
            out.append(line)
            continue
        parts, buf = [], ""
        for sentence in line.replace("! ", "!|").replace("? ", "?|").replace(". ", ".|").split("|"):
            if buf and len(buf) + len(sentence) + 1 > MAX_CHARS_PER_LINE:
                parts.append(buf.strip())
                buf = sentence
            else:
                buf = f"{buf} {sentence}".strip()
        if buf:
            parts.append(buf.strip())
        logger.info("monologue: реплика {} знаков разрезана на {}", len(line), len(parts))
        out.extend(parts)
    return out


async def make_monologue(brief: str, *, min_parts: int = 3, max_parts: int = 8) -> list[str]:
    product_context = build_for_brief(brief)
    prompt = _PROMPT.format(
        brief=brief.strip(),
        product_context=product_context,
        min_parts=min_parts,
        max_parts=max_parts,
    )
    raw = await complete(prompt, max_tokens=1600,
                         model=settings.scriptwriter_model or None)
    data = parse_llm_json(raw)
    lines = [str(x).strip() for x in data if str(x).strip()] if isinstance(data, list) else []
    if not lines:
        raise ValueError(f"монологист вернул не список реплик: {raw[:200]}")

    lines = _shorten(lines)[: max_parts * 2]
    logger.info(
        "make_monologue: {} реплик, самая длинная {} знаков",
        len(lines), max(len(x) for x in lines),
    )
    return lines
