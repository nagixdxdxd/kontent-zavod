"""Специализированный модуль для бренда «В Т О».

Почему отдельный: общий `_rule_bto` в `fixer.py` перебирает варианты в
фиксированном порядке (кавычки → ёлочки → audio tags → Вэ Тэ О) и
применяет первый найденный. Smoke-тест 19.09 показал, что ElevenLabs v3
НЕ понимает кавычки — «В" "Т" "О" читается так же плохо как «ВТО».

Этот модуль:
  1. Содержит полный список вариантов написания (14) — кавычки, ёлочки,
     audio tags с разной длиной паузы, дефисы, ударения, имена букв с
     разным форматированием, latin-варианты.
  2. На каждой попытке (1, 2, 3...) пробует НОВЫЙ вариант — не повторяется.
  3. Запоминает что уже пробовали — не качаем текст туда-сюда.
  4. Если все варианты перебраны — возвращает None (просто пересинтез).

Идея в том, что ElevenLabs v3 может реагировать на конкретные паттерны
недетерминированно — то аудио-теги работают, то имена букв, то вообще
никак. Перебор всех вариантов — это способ дать синтезу шанс.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass
class BtoFixResult:
    """Результат одной попытки исправить В Т О."""
    new_text: str
    variant: str         # что попробовали (человекочитаемое описание)
    rule: str            # машинное имя правила (для логов)


# Все варианты написания бренда, которые мы ищем в тексте.
# Если в тексте «В Т О» или «ВТО» — заменяем на указанный replacement.
_BTO_PATTERNS = [
    "В Т О", "В Т  О", "ВТО", "В.Т.О", "В. Т. О",
    "В-Т-О", "ВэТэО", "Вэ Тэ О", "Вэ-Тэ-О",
]

# Латиница — отдельный пул (синтез может прочитать по-другому).
_LATIN_PATTERNS = ["BTO", "B T O", "B.T.O"]


def _replace_first(text: str, find: str, replace: str) -> str:
    """Заменяет первое вхождение find в text на replace."""
    return text.replace(find, replace, 1)


def _regex_replace(text: str, pattern: str, replace: str) -> str:
    """Заменяет regex-паттерн в тексте."""
    return re.sub(pattern, replace, text, count=1)


# Каталог вариантов замены. Упорядочен по экспериментальному приоритету.
# Каждый вариант — кортеж (rule_name, replace, human_description).
#
# Идея перебора:  на попытке 1 используем первый вариант,
#                 на попытке 2 — второй, и т.д.
#                 Это даёт синтезу разные стимулы без повторов.
_VARIANTS: list[tuple[str, str, str]] = [
    # Приоритет 1: кавычки вокруг каждой буквы (тестировали 19.09, не сработало)
    ("bto_quoted_each", '"В" "Т" "О"', "кавычки вокруг каждой буквы"),
    # Приоритет 2: ёлочки вокруг каждой буквы
    ("bto_guillemets_each", '«В» «Т» «О»', "ёлочки вокруг каждой буквы"),
    # Приоритет 3: длинная пауза между буквами (audio tag)
    ("bto_break_05s", 'В<break time="0.5s" />Т<break time="0.5s" />О',
     "audio tag пауза 0.5с"),
    # Приоритет 4: длинная пауза 1.0с (более выраженная)
    ("bto_break_10s", 'В<break time="1.0s" />Т<break time="1.0s" />О',
     "audio tag пауза 1.0с"),
    # Приоритет 5: дефис + пробел (может помочь с паузами)
    ("bto_dash_space", "В- Т- О", "дефис с пробелом"),
    # Приоритет 6: ударение на «э» (синтез может правильно прочитать «Вэ́ Тэ́ О́»)
    ("bto_accent", "Вэ́ Тэ́ О́", "ударение U+0301 на каждой «э»"),
    # Приоритет 7: имена букв через дефис (Вэ-Тэ-О)
    ("bto_dashed_names", "Вэ-Тэ-О", "имена букв через дефис"),
    # Приоритет 8: имена букв без дефиса (Вэ Тэ О) — старый fallback
    ("bto_spaced_names", "Вэ Тэ О", "имена букв через пробел"),
    # Приоритет 9: кавычки вокруг имён букв («Вэ» «Тэ» «О»)
    ("bto_quoted_names", '«Вэ» «Тэ» «О»', "кавычки вокруг имён букв"),
    # Приоритет 10: латиница + аудио-теги (отдельный пул)
    ("bto_latin_break", 'B<break time="0.5s" />T<break time="0.5s" />O',
     "латиница с паузой 0.5с"),
    # Приоритет 11: маленькая латиница (иногда синтез читает побуквенно)
    ("bto_lower_latin", "b t o", "lowercase латиница"),
    # Приоритет 12: кавычки + пробел без закрытия
    ("bto_open_quotes", '"В Т О', "открывающая кавычка"),
    # Приоритет 13: вариант «вэ тэ о» строчными (как имена но без заглавных)
    ("bto_lower_names", "вэ тэ о", "имена букв lowercase"),
    # Приоритет 14: с числовыми индексами — надежда что синтез поймёт
    ("bto_with_index", "Вэ 1 Тэ 2 О 3", "имена с числовыми индексами"),
]


def apply_bto_specialist(text: str, attempt: int) -> BtoFixResult | None:
    """Попытка №`attempt` исправить бренд «В Т О» в тексте.

    Args:
        text: исходный текст с «В Т О» в любом варианте.
        attempt: номер попытки (1, 2, 3...). Используется как индекс в
            каталоге вариантов — каждая попытка даёт новый вариант.

    Returns:
        BtoFixResult если нашёлся и заменился паттерн, иначе None.
        None = в тексте нет «В Т О», или все варианты перебраны.
    """
    if attempt < 1 or attempt > len(_VARIANTS):
        return None

    rule_name, replace, description = _VARIANTS[attempt - 1]

    # Сначала ищем кириллические варианты написания бренда
    for find in _BTO_PATTERNS:
        if find in text:
            new_text = _replace_first(text, find, replace)
            return BtoFixResult(
                new_text=new_text, variant=description, rule=rule_name,
            )

    # Потом латиницу (отдельный пул)
    for find in _LATIN_PATTERNS:
        if find in text:
            new_text = _replace_first(text, find, replace)
            return BtoFixResult(
                new_text=new_text, variant=description, rule=rule_name,
            )

    # Regex fallback: «ВТО» как отдельное слово
    pattern = re.compile(r"\bВТО\b")
    if pattern.search(text):
        new_text = _regex_replace(text, r"\bВТО\b", replace)
        return BtoFixResult(
            new_text=new_text, variant=description, rule=rule_name,
        )

    return None


def available_variants_count() -> int:
    """Сколько всего вариантов замены мы знаем (для цикла попыток)."""
    return len(_VARIANTS)


def list_variants() -> list[str]:
    """Человекочитаемое описание всех вариантов (для логов и отчётов)."""
    return [desc for _, _, desc in _VARIANTS]
