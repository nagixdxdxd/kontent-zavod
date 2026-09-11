"""Автоматические ударения в тексте для озвучки.

Заказчик 20.08: «нужно поработать с ударениями, например маржинальность».
До этого ударения чинили ручным словариком на полтора десятка слов — так язык
не покрыть: синтез спотыкается на любом слове со «сдвинутым» ударением
(катего́рия, фла́гманы, догово́ры, листа́).

Механика проверена ещё 29.05 (scripts/stress_test.py): ElevenLabs ставит
ударение по метке U+0301 после ударной гласной — «ма́ржа» читается правильно.
Здесь метки расставляет код по словарю словоформ, а не человек.

Данные: `app/data/stress_ru.tsv.gz` — 526 тыс. словоформ из дампа OpenRussian
(CC BY-SA 4.0, см. `app/data/README.md`), собирается `scripts/build_stress_dict.py`.
Плюс `app/data/stress_extra.tsv` — предметные слова, которых в дампе нет
(маржа, забивка, лаундж).

Чего модуль сознательно НЕ делает:
  · не гадает по омографам (за́мок/замо́к, сто́ит/стои́т): формы с двумя
    ударениями исключены из словаря ещё на сборке — неверная метка хуже
    отсутствия, синтез разберёт их по контексту сам. Отдельные случаи,
    на которых его поймали, закрываем правилами _OMOGRAPH_RULES;
  · не трогает слова с «ё» и односложные — там ударение очевидно;
  · не роняет озвучку: любая поломка разметки = отдать текст как есть.
"""
from __future__ import annotations

import gzip
import re
from pathlib import Path

from loguru import logger

ACCENT = "́"  # U+0301 — combining acute accent, идёт ПОСЛЕ ударной гласной
VOWELS = "аеёиоуыэюя"

_DATA_DIR = Path(__file__).resolve().parent / "data"
_MAIN_DICT = _DATA_DIR / "stress_ru.tsv.gz"
_EXTRA_DICT = _DATA_DIR / "stress_extra.tsv"

# Метка U+0301 — часть токена: без неё «стола́» режется на «стола» + метку,
# и повторный прогон поставил бы вторую метку поверх первой.
_TOKEN = re.compile(r"(?:[А-Яа-яЁё]́?)+(?:-(?:[А-Яа-яЁё]́?)+)*")

# Контекстные правила для омографов — слов, которым словарь ударение не ставит
# принципиально (у формы два чтения). Пополняем только по факту брака из
# приёмки: услышали ошибку → правило с контекстом → тест на него.
_OMOGRAPH_RULES: list[tuple[re.Pattern[str], str]] = [
    # «баночка стоит шестьсот двадцать шесть рублей» — стОит (цена), а не
    # стоИт (стоит на полке — без цены рядом правило молчит). Цена словами
    # длинная: «две тысячи четыреста восемьдесят пять рублей» — пять слов.
    # Между «стоит» и «рублями» только чистые слова: препинание («Стоит
    # запомнить: триста рублей») разрывает цепочку, и правило молчит.
    (re.compile(r"\bстоит(?=(?:\s+[а-яё0-9]+){0,5}\s+\S*рубл)", re.IGNORECASE), "сто́ит"),
    # «сколько стоит сырьё в чаше» — вопрос о цене без слова «рублей» рядом
    # (урок «Работа с возражениями», 09.09): без метки читалось «стои́т».
    (re.compile(r"(?<=\bсколько\s)стоит\b", re.IGNORECASE), "сто́ит"),
    (re.compile(r"(?<=\bсколько\s)стоят\b", re.IGNORECASE), "сто́ят"),
    # «я плачу за заказ» — плачУ (деньги), а не плАчу (слёзы).
    (re.compile(r"(?<=\bя\s)плачу\b", re.IGNORECASE), "плачу́"),
    (re.compile(r"\bплачу(?=\s+за\s)", re.IGNORECASE), "плачу́"),
]

# словоформа (нижний регистр) → индекс ударной гласной в ней
_dict: dict[str, int] | None = None


def _load() -> dict[str, int]:
    global _dict
    if _dict is not None:
        return _dict
    d: dict[str, int] = {}
    with gzip.open(_MAIN_DICT, "rt", encoding="utf-8") as f:
        for line in f:
            bare, stressed = line.rstrip("\n").split("\t")
            d[bare] = stressed.index(ACCENT) - 1
    if _EXTRA_DICT.exists():
        for line in _EXTRA_DICT.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            # Одна кривая строка не должна отключать все ударения: 11.09 строка
            # без знака ударения роняла загрузку, и mark() отдавал текст без
            # единой пометки во всех роликах.
            if len(parts) != 2 or ACCENT not in parts[1]:
                logger.warning("stress: пропускаю строку добавки без ударения: {!r}", line)
                continue
            bare, stressed = parts
            d[bare] = stressed.index(ACCENT) - 1
    _dict = d
    return d


def _mark_part(part: str, d: dict[str, int]) -> str:
    """Одно слово без дефисов. Метка вставляется по индексу из словаря:
    регистр исходного слова роли не играет — буквы те же, совпадают позиции."""
    if ACCENT in part or "ё" in part.lower():
        return part
    pos = d.get(part.lower())
    if pos is None:
        return part
    return part[: pos + 1] + ACCENT + part[pos + 1 :]


def _keep_case(matched: str, stressed: str) -> str:
    """Случай «Стоит» в начале предложения: метка из правила строчная."""
    if matched[:1].isupper():
        return stressed[:1].upper() + stressed[1:]
    return stressed


def mark(text: str) -> str:
    """Текст с метками ударений U+0301. Неразборчивое остаётся как было."""
    try:
        out = text
        for pattern, stressed in _OMOGRAPH_RULES:
            out = pattern.sub(lambda m, s=stressed: _keep_case(m.group(0), s), out)
        d = _load()
        return _TOKEN.sub(
            lambda m: "-".join(_mark_part(p, d) for p in m.group(0).split("-")),
            out,
        )
    except Exception as exc:  # noqa: BLE001 — озвучка важнее разметки
        logger.warning("stress: разметка не удалась ({}), отдаю текст как есть",
                       str(exc)[:120])
        return text


def loaded_forms() -> int:
    """Сколько форм в словаре — для диагностики и тестов."""
    return len(_load())
