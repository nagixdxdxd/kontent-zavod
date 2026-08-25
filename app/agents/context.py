from __future__ import annotations

import csv
import re
from pathlib import Path

from loguru import logger

_REPO_ROOT = Path(__file__).resolve().parents[2]
_KB_DIR = _REPO_ROOT / "notes" / "sales-knowledge-base"
_CASES_DIR = _KB_DIR / "cases"

_BRAND_FILE = "12-brand-wto.md"
_MODULE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "01-kvalifikatsiya-zavedeniy.md": ("квалификац", "категори", "abc", "сегмент"),
    "02-znakomstvo-doverie.md": ("знаком", "довер", "первый визит", "первое касан"),
    "03-razvedka.md": ("разведк", "досье", "вопрос-крюч", "невербальн"),
    "04-vyyavlenie-boli.md": ("боль", "потребност", "провокац", "выявлен"),
    "05-rabota-s-vozrazheniyami.md": ("возражен", "дорого", "у других", "крепко", "специфич"),
    "06-spetsialnye-usloviya.md": ("спец", "скидк", "лояльн", "фиксация цены", "сет"),
    "07-otkrytye-smeny.md": ("открыт", "смен", "амбассадор"),
    "08-snyatie-finalnyh-vozrazheniy.md": ("закрыт", "финальн", "призыв"),
    "09-priem-zakaza.md": ("заказ", "бланк", "эдо", "счет", "сбис"),
    "10-logistika.md": ("логистик", "доставк", "сдэк", "упаковк"),
    "11-razvitie-klienta.md": ("апселл", "развит", "повторн", "увеличенн"),
}

_MAX_RECENT_CASES = 3
_MAX_CONTEXT_CHARS = 20_000
_MAX_PER_FILE_CHARS = 7_000
# Продуктовый бриф режется отдельно и целиком: заказчик ловил сценариста на
# неверных цифрах, а таблица маржинальности лежит в нём.
_BRAND_MAX_CHARS = 10_000
# Таблица отработок — 72 пары на 37 тысяч знаков, целиком в промпт не влезет.
# Кладём только те возражения, что близки заданию.
_PHRASES_FILE = "otrabotki.csv"
_MAX_PHRASES = 4
_MAX_PHRASE_CHARS = 1_400
# Порог отсечки: у задания «про это же возражение» счёт 8–18, у чужого —
# три и ниже. Без порога в контекст лезут случайные фразы.
_MIN_PHRASE_SCORE = 4


def _read(path: Path, max_chars: int | None = None) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    if max_chars and len(text) > max_chars:
        return text[:max_chars] + "\n[...truncated]"
    return text


def _pick_module(brief: str) -> str | None:
    text = brief.lower()
    best: tuple[str, int] | None = None
    for module, kws in _MODULE_KEYWORDS.items():
        hits = sum(1 for kw in kws if kw in text)
        if hits and (best is None or hits > best[1]):
            best = (module, hits)
    return best[0] if best else None


def _stems(text: str) -> set[str]:
    """Огрубляет слова до основы: русские окончания нам мешают сравнивать."""
    return {w[:6] for w in re.findall(r"[а-яёa-z0-9]+", text.lower()) if len(w) > 4}


def _objections(brief: str) -> list[tuple[str, str]]:
    """Подбирает отработки, близкие заданию, — дословные фразы для реплик.

    Заказчик 18.08: «мне не хватает прям отработки, что нужно сказать». Общий
    модуль про возражения объясняет причину, а сценаристу нужны сами реплики.
    Совпадение считаем по основам слов: в возражении они весят втрое, потому что
    заголовок описывает ситуацию точнее, чем длинный текст ответа.
    """
    path = _KB_DIR / _PHRASES_FILE
    if not path.exists():
        return []
    want = _stems(brief)
    if not want:
        return []
    scored: list[tuple[int, str, str]] = []
    with path.open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            objection, answer = row["возражение"].strip(), row["отработка"].strip()
            if not objection or not answer:
                continue
            score = 3 * len(want & _stems(objection)) + len(want & _stems(answer))
            if score >= _MIN_PHRASE_SCORE:
                scored.append((score, objection, answer))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [(o, a[:_MAX_PHRASE_CHARS]) for _, o, a in scored[:_MAX_PHRASES]]


def _recent_cases(picked_module: str | None) -> list[Path]:
    if not _CASES_DIR.exists():
        return []
    pattern = re.compile(r"^\d{4}-\d{2}-\d{2}-")
    files = sorted(
        (p for p in _CASES_DIR.glob("*.md") if pattern.match(p.name)),
        key=lambda p: p.name,
        reverse=True,
    )
    if picked_module:
        ranked = sorted(
            files,
            key=lambda p: (picked_module not in _read(p), p.name),
            reverse=False,
        )
        ranked.sort(key=lambda p: p.name, reverse=True)
        return ranked[:_MAX_RECENT_CASES]
    return files[:_MAX_RECENT_CASES]


def build_for_brief(brief: str) -> str:
    """Compose product_context for the scriptwriter from local knowledge base.

    Pulls product facts (12-brand-wto.md), the most relevant lesson module
    detected by simple keyword match, and up to 3 recent cases.
    Trims to _MAX_CONTEXT_CHARS to keep prompt under control.
    """
    chunks: list[str] = []

    brand = _read(_KB_DIR / _BRAND_FILE, max_chars=_BRAND_MAX_CHARS)
    if brand:
        chunks.append(f"# Продуктовая база WTO\n\n{brand}")

    module = _pick_module(brief)
    if module:
        body = _read(_KB_DIR / module, max_chars=_MAX_PER_FILE_CHARS)
        if body:
            chunks.append(f"# Релевантный модуль: {module}\n\n{body}")
            logger.info("context: picked module={}", module)
    else:
        logger.info("context: no module match for brief")

    phrases = _objections(brief)
    if phrases:
        blob = "\n\n".join(f"## Возражение: «{o}»\n\n{a}" for o, a in phrases)
        chunks.append(
            "# Готовые отработки — говорить дословно, это фразы отдела продаж\n\n"
            + blob)
        logger.info("context: attached {} objection phrases", len(phrases))

    cases = _recent_cases(module)
    if cases:
        case_blob = "\n\n---\n\n".join(
            _read(p, max_chars=_MAX_PER_FILE_CHARS // 2) for p in cases
        )
        chunks.append(f"# Недавние кейсы из полей\n\n{case_blob}")
        logger.info("context: attached {} cases", len(cases))

    joined = "\n\n".join(chunks)
    if len(joined) > _MAX_CONTEXT_CHARS:
        joined = joined[:_MAX_CONTEXT_CHARS] + "\n\n[...truncated]"
        logger.info("context: truncated to {} chars", _MAX_CONTEXT_CHARS)
    return joined
