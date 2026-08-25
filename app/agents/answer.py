"""Ответ сотруднику по продукту — быстрее, чем снимать ролик.

Заказчик на созвоне: сотрудник должен уметь спросить в ответ. Часто ему нужен
не ролик на тридцать минут, а одна фраза: где производят, сколько ферментаций,
что сказать клиенту. Отвечаем по базе знаний и честно признаёмся, если чего-то
в материалах нет.
"""
from __future__ import annotations

import re

from loguru import logger

from app.agents._utils import load_prompt, parse_llm_json
from app.agents.context import build_for_brief
from app.agents.llm import complete

_PROMPT = load_prompt("answer")
_TRIAGE = load_prompt("triage")

# Запасное распознавание вопроса — на случай, если модель недоступна. Ловим
# вопросительные слова в любом падеже и в любом месте фразы: живой сотрудник
# пишет «а к кому обычно надо подходить» — без знака вопроса и не с начала.
_ASK_WORDS = (
    "кто", "кого", "кому", "кем", "ком",
    "какой", "какая", "какое", "какие", "какого", "какому", "каким", "каком",
    "чей", "чья", "чьё", "чье",
    "где", "куда", "откуда", "когда", "почему", "зачем", "сколько", "чем",
    "подскажи", "подскажите", "объясни", "объясните", "расскажи", "расскажите",
    "напомни", "напомните",
)
# Эти слова слишком часто встречаются в обычном ответе («сказал, что дорого»),
# поэтому считаем их вопросом только в начале фразы.
_ASK_STARTERS = ("как", "что", "можно", "правда", "стоит", "надо", "нужно")
_PARTICLES = {"а", "и", "но", "ну", "вот", "слушай", "скажи", "скажите", "кстати"}
_WORD = re.compile(r"[а-яёa-z]+", re.IGNORECASE)


def looks_like_question(text: str) -> bool:
    """Сотрудник спрашивает сам, а не отвечает на наши вопросы."""
    low = (text or "").strip().lower()
    if not low:
        return False
    if "?" in low:
        return True
    words = _WORD.findall(low)
    while words and words[0] in _PARTICLES:      # «а к кому…», «ну и что…»
        words.pop(0)
    if not words:
        return False
    return words[0] in _ASK_STARTERS or any(w in _ASK_WORDS for w in words[:6])


async def triage_reply(questions: list[str], message: str) -> str | None:
    """Ответ сотруднику, если он сам задал вопрос. Иначе None — это ответ нам.

    Списком слов такое не ловится: «а к кому обычно надо подходить чтобы
    продать» — без знака вопроса и не с вопросительного слова (поймали на
    живом прогоне, бот принял вопрос за ответ и завёл задачу). Решает модель,
    список слов остался запасным вариантом.
    """
    message = (message or "").strip()
    if not message:
        return None
    prompt = _TRIAGE.format(
        questions="\n".join(f"- {q}" for q in questions) or "- (вопросов не было)",
        message=message, product_context=build_for_brief(message),
    )
    try:
        data = parse_llm_json(await complete(prompt, max_tokens=800))
        kind = str(data.get("kind", "")).strip().lower()
        reply = str(data.get("reply", "")).strip()
    except Exception as exc:  # noqa: BLE001 — разбор задания важнее болтовни
        logger.warning("triage: не разобрал ответ ({}), падаю на словарь", str(exc)[:120])
        return await answer_question(message) if looks_like_question(message) else None

    logger.info("triage: «{}» → {}", message[:50], kind or "?")
    if kind == "question":
        return reply or await answer_question(message)
    return None


async def answer_question(question: str) -> str:
    prompt = _PROMPT.format(question=question.strip(),
                            product_context=build_for_brief(question))
    text = await complete(prompt, max_tokens=700)
    logger.info("answer: вопрос {} знаков → ответ {} знаков", len(question), len(text))
    return text.strip()
