"""Ударения там, где словарь молчит: омографы и незнакомые слова — по смыслу фразы.

Заказчик 11.09: «очень сильно страдают ударения… чтобы все слова были правильно
озвучены». Словарь (`app/stress.py`) размечает 94% слов уроков, но оставляет без
метки омографы — мастера, стоит, полках, цены, уже, потом, начало: у них два
чтения, и без смысла фразы выбрать нельзя. Синтез выбирал сам и ошибался —
проверка на слух 11.09: без метки прошлая модель читала «полкАх».

Здесь такие слова размечает языковая модель по контексту. Словарные метки не
трогаем, а каждый ответ проверяем: буквы те же (допускается только е → ё) и ровно
одна метка на гласной. Не прошло — слово остаётся как было. Сбой модели — текст
уходит без изменений: озвучка важнее разметки.
"""
from __future__ import annotations

import hashlib
import re

from loguru import logger

from app import stress
from app.agents._utils import parse_llm_json
from app.agents.llm import complete
from app.config import settings

ACC = stress.ACCENT
_VOWELS = "аеёиоуыэюя"
_WORD = re.compile(r"(?:[А-Яа-яЁё]́?)+")
# Результат по тексту: дубли озвучки и повторы сборки не должны звать модель снова.
_cache: dict[str, str] = {}

_PROMPT = """Ты ставишь ударения в тексте для русского диктора. В тексте отмечены слова
в скобках ⟦номер:слово⟧: у них ударение зависит от смысла фразы, или словарь их не
знает. Для каждого отмеченного слова напиши его с ударением — знак U+0301 сразу
после ударной гласной, — так, как оно звучит именно в этой фразе. Если по смыслу
нужна буква «ё», напиши «ё», знак тогда не нужен. Других букв не меняй.

Текст:
{text}

Ответ — только JSON-объект {{"номер": "сло́во", ...}} для всех отмеченных слов."""


def _candidates(text: str) -> list[re.Match[str]]:
    """Слова без словарной метки: многосложные без «ё», плюс «все» (все/всё)."""
    out = []
    for m in _WORD.finditer(text):
        word = m.group(0)
        low = word.lower()
        if ACC in word or "ё" in low:
            continue
        if sum(ch in _VOWELS for ch in low) < 2 and low != "все":
            continue
        out.append(m)
    return out


def _valid(bare: str, got: str) -> bool:
    plain = got.replace(ACC, "")
    if plain.lower().replace("ё", "е") != bare.lower().replace("ё", "е"):
        return False
    if "ё" in plain.lower():
        return ACC not in got
    if got.count(ACC) != 1:
        return False
    at = got.index(ACC)
    return at > 0 and got[at - 1].lower() in _VOWELS


def _apply_case(orig: str, got: str) -> str:
    """Регистр — как в исходном слове: модель любит писать с маленькой буквы."""
    res = []
    i = 0
    for ch in got:
        if ch == ACC:
            res.append(ch)
            continue
        o = orig[i]
        i += 1
        res.append(ch.upper() if o.isupper() else ch.lower())
    return "".join(res)


async def fill(text: str) -> str:
    """Текст, где омографы и незнакомые слова получили метку по смыслу фразы."""
    if not settings.voice_stress_context:
        return text
    cands = _candidates(text)
    if not cands:
        return text
    key = hashlib.md5(text.encode("utf-8")).hexdigest()
    if key in _cache:
        return _cache[key]

    marked, last = [], 0
    for n, m in enumerate(cands, 1):
        marked.append(text[last:m.start()])
        marked.append(f"⟦{n}:{m.group(0)}⟧")
        last = m.end()
    marked.append(text[last:])
    try:
        data = parse_llm_json(await complete(
            _PROMPT.format(text="".join(marked)), max_tokens=4000,
            model=settings.openrouter_model or None))
    except Exception as exc:  # noqa: BLE001 — озвучка важнее разметки
        logger.warning("stress_context: модель не ответила — {}", str(exc)[:160])
        return text
    if not isinstance(data, dict):
        return text

    out, last, done = [], 0, 0
    for n, m in enumerate(cands, 1):
        out.append(text[last:m.start()])
        word = m.group(0)
        got = str(data.get(str(n)) or "").strip()
        if got and _valid(word, got):
            out.append(_apply_case(word, got))
            done += 1
        else:
            out.append(word)
        last = m.end()
    out.append(text[last:])
    result = "".join(out)
    logger.info("stress_context: по смыслу размечено {} из {} слов", done, len(cands))
    _cache[key] = result
    return result
