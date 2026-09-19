"""Auto-fix: правит текст перед пересинтезом на основе issues от voice_check.

Зачем: Gemini нашёл баг (например, «В Т О» → «ВТО»). Простой пересинтез
может не помочь — это детерминированная ошибка ElevenLabs на конкретном
написании. Меняем текст → синтез произносит иначе → баг уходит.

Правила консервативные: применяем ТОЛЬКО когда уверены, что правка не
сломает остальное. Если фикс не помог — не пробуем второй раз тот же
приём (детерминированно), пересинтезируем с тем же исправленным текстом
и надеемся на недетерминированность.

Примеры (19.09, аудит minute_v10):
  • В Т О → ВТО  (wrong_word × 3 раза)
      fix: «В Т О» → «Вэ Тэ О» (имена букв через дефис — для v3 работает)
  • «полутора» — ударение неверное
      fix: убрать метку ударения, дать синтезу самому решить
  • «шестьсот» → «600» (number)
      fix: «шестьсот» → «шестьсот» (нормализация, попробуем с другим написанием)
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from app.voice_check.issues import Issue


@dataclass
class FixApplied:
    """Одно применённое исправление — для лога и метрик."""
    kind: str            # stress | break | wrong_word | number
    word: str            # что было
    replacement: str     # на что заменили
    rule: str            # имя правила (для отладки)


# Метка ударения U+0301 (combining acute accent). Синтез её понимает —
# ставит ударение на гласную с меткой.
_ACCENT = "\u0301"
_VOWELS = "аеёиоуыэюяАЕЁИОУЫЭЮЯ"


def _strip_accent(word: str) -> str:
    """Снимает метку ударения с любой гласной в слове.

    Сначала нормализуем в NFKD — это разворачивает precomposed символы типа
    «é» (U+00E9) в «e» + U+0301. Без этого «прéмиального» (precomposed)
    не распознаётся как слово с ударением.
    """
    normalized = unicodedata.normalize("NFKD", word)
    return normalized.replace(_ACCENT, "")


def _strip_combining(text: str) -> str:
    """Убирает ВСЕ combining marks (accents, diacritics) из строки.

    Используется для сравнения основ без ударения — чтобы 'пре́миального'
    (с U+0301 на 3-й позиции) корректно матчился с 'премиального'.
    """
    normalized = unicodedata.normalize("NFD", text)
    return "".join(c for c in normalized if unicodedata.category(c) != "Mn")


def _decompose(text: str) -> str:
    """Нормализует текст в NFKD (precomposed → decomposed)."""
    return unicodedata.normalize("NFKD", text)


def _add_accent_after(word: str, position: int) -> str:
    """Ставит метку ударения после гласной на указанной позиции (0-based).

    «премиального» с position=4 → «прем**и́**ального». Если в этой позиции
    не гласная — ничего не делаем.
    """
    if position < 0 or position >= len(word):
        return word
    if word[position].lower() not in _VOWELS:
        return word
    return word[:position + 1] + _ACCENT + word[position + 1:]


def _replace_word_ci(text: str, target: str, replacement: str) -> str:
    """Заменяет первое вхождение слова (case-insensitive, по границам слов)."""
    pattern = re.compile(r"\b" + re.escape(target) + r"\b", re.IGNORECASE)

    def _keep_case(orig: str, new: str) -> str:
        if orig.isupper():
            return new.upper()
        if orig[0].isupper():
            return new[0].upper() + new[1:]
        return new

    def _sub(m: re.Match) -> str:
        return _keep_case(m.group(0), replacement)
    return pattern.sub(_sub, text, count=1)


# ---------------------------------------------------------------------------
# Правила
# ---------------------------------------------------------------------------

def _rule_bto(text: str) -> tuple[str, FixApplied | None]:
    """«В Т О» (раздельное) → «Вэ Тэ О» (имена букв через дефис).

    Gemini нашёл это wrong_word в фразах 1/5/7 minute_v10. ElevenLabs v3
    читает «В Т О» слитно как «ВТО», а «Вэ-Тэ-О» произносит по буквам —
    потому что «э» явно указывает на имя буквы.
    """
    for variant in ("В Т О", "В Т  О", "ВТО", "В.Т.О", "В. Т. О"):
        if variant in text:
            new_text = text.replace(variant, "Вэ Тэ О", 1)
            return new_text, FixApplied(
                kind="wrong_word", word=variant, replacement="Вэ Тэ О",
                rule="bto_spelled",
            )
    return text, None


def _rule_strip_stress_mark(text: str, issue: Issue) -> tuple[str, FixApplied | None]:
    """Если Gemini ругается на ударение, и в тексте стоит метка U+0301 —
    пробуем её снять и дать синтезу самому выбрать. Иногда метка сбивает.

    Безопаснее, чем добавлять новую метку: синтез всё равно как-то прочитает.
    Текст сначала нормализуется в NFKD — иначе precomposed «é» (U+00E9)
    не найдётся, потому что мы ищем именно combining U+0301.

    Сравнение stem/cand тоже в NFKD: «прéмиального» vs «премиального» —
    в decomposed форме оба превращаются в «пр» + «е» + U+0301 + «миального»
    vs «пр» + «е» + «миального», и startswith() сравнивает корректно.
    """
    word = issue.word.strip()
    if not word:
        return text, None
    # Нормализуем оба — и текст и искомое слово — в NFKD.
    norm_text = _decompose(text)
    norm_word = _decompose(word)
    if _ACCENT not in norm_text:
        return text, None
    # Ищем слово с меткой в нормализованном тексте.
    candidates = [w for w in re.findall(r"\S+", norm_text) if _ACCENT in w]
    for cand in candidates:
        stripped = _strip_accent(cand)
        # Сравниваем основы БЕЗ combining marks: тогда 'пре́миального' и
        # 'премиального' дают одинаковую последовательность базовых символов,
        # и startswith работает корректно даже с меткой посреди слова.
        cand_base = _strip_combining(cand.lower())
        stripped_base = _strip_combining(stripped.lower())
        # Берём первые max(3, len(исходного слова)) символов без ударения.
        stem_len = max(3, len(norm_word))
        if cand_base.startswith(stripped_base[:stem_len]):
            new_text = norm_text.replace(cand, stripped, 1)
            return new_text, FixApplied(
                kind="stress", word=cand, replacement=stripped, rule="strip_accent",
            )
    return text, None


def _rule_break_hyphen(text: str, issue: Issue) -> tuple[str, FixApplied | None]:
    """«break» — слово разорвано паузой. Пробуем дефис в длинном слове.

    «премиального» (13 букв) → «пре-ми-ального». ElevenLabs может произнести
    слитно после дефиса.
    """
    word = issue.word.strip()
    if not word or len(word) < 8:
        return text, None
    if " " in word or "-" in word:
        return text, None
    # Ищем слово в тексте
    if not re.search(r"\b" + re.escape(word) + r"\b", text, re.IGNORECASE):
        return text, None
    # Делим примерно пополам, после гласной
    mid = len(word) // 2
    while mid > 0 and word[mid].lower() not in _VOWELS:
        mid -= 1
    if mid <= 2:
        return text, None
    replacement = word[:mid] + "-" + word[mid:]
    new_text = _replace_word_ci(text, word, replacement)
    return new_text, FixApplied(
        kind="break", word=word, replacement=replacement, rule="hyphen_break",
    )


def _rule_number_retry(text: str, issue: Issue) -> tuple[str, FixApplied | None]:
    """«number» — число прозвучало цифрами. Безопасный фикс: ничего не меняем,
    только логируем. Недетерминированный синтез часто решает сам.

    Здесь оставлен хук для будущих правил (например, замена цифр на пропись
    или наоборот). Сейчас не правим — слишком рискованно.
    """
    return text, None


def _rule_missing_extra_retry(text: str, issue: Issue) -> tuple[str, FixApplied | None]:
    """missing/extra — пропуски/лишние слова. Текст не правим, надеемся на
    недетерминированность пересинтеза.
    """
    return text, None


# ---------------------------------------------------------------------------
# Главная функция
# ---------------------------------------------------------------------------

def apply_fixes(text: str, issues: list[Issue]) -> tuple[str, list[FixApplied]]:
    """Применить автоматические правки к тексту на основе списка issues.

    Логика: каждое правило само решает, срабатывать или нет. Мы не
    фильтруем issues по kind — потому что Gemini может пометить «В Т О»
    как missing/extra/wrong_word, а bto правило смотрит на сам текст и
    применимо в любом из этих случаев.

    Приоритет:
      1. bto_spelled — самый частый баг бренда
      2. strip_accent — если в тексте есть метка ударения и Gemini ругается
      3. hyphen_break — дефис в длинное слово

    Returns:
        (исправленный текст, список применённых FixApplied для лога/метрик).
    """
    if not issues:
        return text, []

    fixed = text
    applied: list[FixApplied] = []

    # 1. bto: В Т О → Вэ Тэ О (любой вариант написания, любой kind issue)
    new_text, fix = _rule_bto(fixed)
    if fix is not None:
        fixed = new_text
        applied.append(fix)

    # 2. stress: снять метку ударения — если хоть один issue про ударение
    has_stress = any(i.kind == "stress" for i in issues)
    if has_stress:
        for issue in issues:
            if issue.kind != "stress":
                continue
            new_text, fix = _rule_strip_stress_mark(fixed, issue)
            if fix is not None:
                fixed = new_text
                applied.append(fix)
                break

    # 3. break: дефис в длинное слово
    has_break = any(i.kind == "break" for i in issues)
    if has_break:
        for issue in issues:
            if issue.kind != "break":
                continue
            new_text, fix = _rule_break_hyphen(fixed, issue)
            if fix is not None:
                fixed = new_text
                applied.append(fix)
                break

    # 4. number / missing / extra: только лог (текст не правим)
    seen: set[tuple[str, str]] = set()
    for issue in issues:
        if issue.kind in ("number", "missing", "extra"):
            key = (issue.kind, issue.word)
            if key in seen:
                continue
            seen.add(key)
            applied.append(FixApplied(
                kind=issue.kind, word=issue.word,
                replacement="(no fix, пересинтез)",
                rule="retry_only",
            ))

    return fixed, applied
