"""Фильтр false-positive issues на бренд «В Т О».

Почему нужен: smoke-тест 19.09 на 14 вариантах показал — какой бы
вариант написания ни был в тексте, Gemini ругается, что синтез сказал
«не по тексту». Например:
  - В тексте «В Т О», синтез говорит «ВТО» → wrong_word
  - В тексте «Вэ Тэ О», синтез говорит «Вэ Тэ О» → wrong_word

Gemini сравнивает «то, что слышит» с «то, что в expected_text», и для
любого варианта бренда находит расхождение. Это LLM-классификатор не
понимает, что «В Т О», «ВТО», «Вэ Тэ О» — это всё валидные формы
произношения бренда.

Решение: фильтруем issues где слово из whitelist (любой вариант бренда)
встречается в `word` или `heard`. Оставляем только `number` (там В Т О
как число может быть реальной проблемой) и `pace` (темп — не про бренд).

В Т О как число — отдельный кейс (В Т О = «воде тонн общая» или что-то
такое, не бренд). Для нашего проекта такого нет, поэтому whitelist.
"""
from __future__ import annotations

import re

from app.voice_check.issues import Issue


# Whitelist: все варианты произношения бренда «В Т О». Если в issue
# фигурирует любой из них — это false positive от Gemini-классификатора.
_BTO_PATTERNS = [
    "В Т О", "ВТО", "В.Т.О", "В. Т. О",
    "Вэ Тэ О", "Вэ-Тэ-О", "ВэТэО",
    "Вэ 1 Тэ 2 О 3",
    "BTO", "B T O", "B.T.O",  # латиница
    "b t o",  # lowercase латиница
]


def _normalize_bto(text: str) -> str:
    """Нормализуем для сравнения: убираем кавычки, лишние пробелы."""
    if not text:
        return ""
    s = text.strip()
    s = s.replace("«", "").replace("»", "")
    s = s.replace('"', "").replace("'", "")
    s = re.sub(r"\s+", " ", s)
    return s


def _is_bto_reference(text: str) -> bool:
    """Содержит ли text вариант бренда В Т О?"""
    if not text:
        return False
    norm = _normalize_bto(text).upper()
    for pattern in _BTO_PATTERNS:
        if pattern.upper() in norm:
            return True
    return False


def filter_bto_false_positives(issues: list[Issue]) -> list[Issue]:
    """Убираем issues про бренд В Т О — это false positive от Gemini.

    Фильтруем если:
      - issue.kind in {wrong_word, missing, extra, break}
      - issue.word или issue.heard содержит вариант бренда

    Контекстное правило: если в любом issue из списка есть бренд-вариант
    в word/heard, то missing/extra с ОДНОЙ буквой (В, Т, О) тоже считаем
    false positive — Gemini часто разбивает бренд на три отдельных
    «missing В», «missing Т», «missing О» в одном цикле аудита.

    НЕ фильтруем kind=stress (может быть реальная проблема с ударением
    в именах букв «Вэ Тэ О»), kind=number (В Т О как число — другая
    семантика), kind=pace (темп — не про бренд).
    """
    DROP_KINDS = {"wrong_word", "missing", "extra", "break"}
    # Сначала проверяем — есть ли в списке хоть один явный брендовый issue.
    has_bto_context = any(
        _is_bto_reference(i.word) or _is_bto_reference(i.heard)
        for i in issues
    )
    # Одиночные буквы В/Т/О — кандидаты на дроп ТОЛЬКО если в контексте
    # есть брендовый issue. Иначе это реальный пропуск буквы.
    SINGLE_LETTERS = {"В", "Т", "О", "в", "т", "о"}

    filtered = []
    for issue in issues:
        if issue.kind not in DROP_KINDS:
            filtered.append(issue)
            continue
        if _is_bto_reference(issue.word) or _is_bto_reference(issue.heard):
            continue  # явный false positive
        # Контекстное правило: missing/extra одной буквы В/Т/О при наличии
        # бренда в списке — это false positive.
        if has_bto_context and issue.word in SINGLE_LETTERS:
            continue
        filtered.append(issue)
    return filtered


def is_bto_in_text(text: str) -> bool:
    """Есть ли в тексте любой вариант бренда В Т О? Для логов/тестов."""
    return _is_bto_reference(text)
