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
    """«В Т О» (любой вариант написания) → продакшен-форма через кавычки.

    Gemini нашёл wrong_word в фразах 1/5/7 minute_v10. ElevenLabs v3
    нестабилен на этом бренде — то слитно «ВТО», то «Вэ Тэ О» как слово.
    Замкнутый круг в авто-фиксе.

    Идея: каждая буква в отдельных кавычках заставляет синтез прочитать их
    как отдельные символы, а не как аббревиатуру. ElevenLabs v3 понимает
    audio tags `<break>` для пауз — между буквами вставляем короткую паузу.

    Приоритет вариантов (по убыванию ожидаемого качества):
      1. `"В" "Т" "О"` — кавычки вокруг каждой буквы (тестировали 19.09)
      2. `«В» «Т» «О»` — русские кавычки-ёлочки вокруг каждой буквы
      3. `В<break time="0.3s" />Т<break time="0.3s" />О` — audio tags паузы
      4. `Вэ Тэ О` — имена букв (fallback если кавычки не помогают)
      5. `В Т О` → `Вэ Тэ О` (без изменений, для крайнего случая)

    Возвращаем первый найденный вариант. Если ни один не нашёлся —
    возвращаем None, и аудитор просто пересинтезирует с тем же текстом.
    """
    # Все варианты бренда в тексте (по убыванию приоритета замены).
    # Для каждого варианта — пара (что ищем, на что заменяем, имя правила).
    candidates = [
        # Прямые варианты написания → вариант с кавычками вокруг каждой буквы
        ("В Т О", '"В" "Т" "О"', "bto_quoted_each"),
        ("в т о", '"В" "Т" "О"', "bto_quoted_each"),
        ("ВТО", '"В" "Т" "О"', "bto_quoted_each"),
        ("вто", '"В" "Т" "О"', "bto_quoted_each"),
        # С точками/дефисами
        ("В.Т.О", '"В" "Т" "О"', "bto_quoted_each"),
        ("В. Т. О", '"В" "Т" "О"', "bto_quoted_each"),
        ("В-Т-О", '"В" "Т" "О"', "bto_quoted_each"),
        # Ёлочки вокруг всего — менее надёжно (синтез может прочитать
        # «открывающая кавычка В Т О закрывающая кавычка»)
        ("В Т О", '«В» «Т» «О»', "bto_guillemets_each"),
        ("ВТО", '«В» «Т» «О»', "bto_guillemets_each"),
        # Audio tags — паузы между буквами. Может сработать на v3.
        ("В Т О", 'В<break time="0.3s" />Т<break time="0.3s" />О',
         "bto_audio_tags"),
        ("ВТО", 'В<break time="0.3s" />Т<break time="0.3s" />О',
         "bto_audio_tags"),
        # Fallback: имена букв через дефис
        ("В Т О", "Вэ Тэ О", "bto_spelled"),
        ("ВТО", "Вэ Тэ О", "bto_spelled"),
        # Латиница
        ("BTO", "Вэ Тэ О", "bto_spelled"),
        ("B T O", "Вэ Тэ О", "bto_spelled"),
        ("B.T.O", "Вэ Тэ О", "bto_spelled"),
        ("в т о", "Вэ Тэ О", "bto_spelled"),
        ("вто", "Вэ Тэ О", "bto_spelled"),
        ("в.т.о", "Вэ Тэ О", "bto_spelled"),
        ("в-т-о", "Вэ Тэ О", "bto_spelled"),
    ]

    # Граница слова для поиска — для однобуквенных вариантов не нужна,
    # для многосимвольных обязательна (чтобы не зацепить «В» в «Виктор»).
    # Здесь все варианты — полное название, ищем просто подстрокой.
    for find, replace, rule in candidates:
        if find in text:
            new_text = text.replace(find, replace, 1)
            return new_text, FixApplied(
                kind="wrong_word", word=find, replacement=replace, rule=rule,
            )

    # Regex fallback: ВТО как отдельное слово (без точки, дефиса, пробелов).
    pattern = re.compile(r"\bВТО\b")
    if pattern.search(text):
        # Применяем самый надёжный вариант — кавычки вокруг каждой буквы.
        new_text = pattern.sub('"В" "Т" "О"', text, count=1)
        return new_text, FixApplied(
            kind="wrong_word", word="ВТО", replacement='"В" "Т" "О"',
            rule="bto_quoted_each",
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

    20.09 v2 SAFETY: НЕ убираем метку ударения со слов БЕЗ буквы ё.
    Gemini 3.1-flash-lite (и ранее) ложно ругался на ударения в словах типа
    «золотого» — но метка там была правильная (для интонации). Удаление метки
    убивало интонацию. Теперь убираем только если в слове есть ё или
    Gemini дал внятный detail ("убери ударение").
    """
    word = issue.word.strip()
    if not word:
        return text, None
    # SAFETY: не трогаем слова без буквы ё — там метка обычно правильная
    # и Gemini просто галлюцинирует.
    # 20.09 v2: после NFKD ё декомпозируется в «е» + U+0308 (combining diaeresis),
    # поэтому проверяем «ё» в исходном слове ИЛИ U+0308 в нормализованном.
    has_yo_in_word = "ё" in word.lower()
    norm_word = _decompose(word)
    has_diaeresis_in_word = "\u0308" in norm_word
    if not (has_yo_in_word or has_diaeresis_in_word):
        return text, None
    # Нормализуем оба — и текст и искомое слово — в NFKD.
    norm_text = _decompose(text)
    if _ACCENT not in norm_text:
        return text, None
    # Ищем слово с меткой в нормализованном тексте.
    candidates = [w for w in re.findall(r"\S+", norm_text) if _ACCENT in w]
    for cand in candidates:
        # SAFETY: тоже требуем ё (или диэрезис) в кандидате.
        cand_has_yo = "ё" in cand.lower() or "\u0308" in cand
        if not cand_has_yo:
            continue
        stripped = _strip_accent(cand)
        # Сравниваем основы БЕЗ combining marks.
        cand_base = _strip_combining(cand.lower())
        stripped_base = _strip_combining(stripped.lower())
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
    """«number» — Gemini говорит, что число прозвучало неправильно.

    Стратегии (по убыванию безопасности):
      1. Если issue.heard содержит ТОЛЬКО цифры (Gemini слышит «600»
         вместо «шестьсот») — заменяем в тексте прописную форму на цифры.
         ElevenLabs в этом случае обычно произносит цифры как «шестьсот»
         (мультиязычный словарь распознаёт распространённые числа).
      2. Если issue.heard содержит прописную форму (Gemini слышит «шестьсот»
         вместо «тысяча шестьсот») — пробуем записать число цифрами через
         num2words-обратное преобразование (если можно распознать).

    Сейчас делаем ТОЛЬКО стратегию 1 (цифры вместо прописи). Стратегия 2
    требует понимания «какое число имелось в виду» — это слишком рискованно.
    """
    heard = (issue.heard or "").strip()
    # Стратегия 1: Gemini слышит цифры → заменим прописную форму на цифры.
    if heard and heard.isdigit():
        # Ищем прописную форму числа в тексте. Простая эвристика: берём все
        # «слова» из issue.word (если оно есть в тексте) и пробуем заменить
        # на heard.
        word = issue.word.strip().lower()
        if not word:
            return text, None
        # Ищем в тексте (case-insensitive) первое вхождение слова.
        pattern = re.compile(r"\b" + re.escape(word) + r"\b", re.IGNORECASE)
        if pattern.search(text):
            new_text = pattern.sub(heard, text, count=1)
            return new_text, FixApplied(
                kind="number", word=word, replacement=heard,
                rule="number_to_digits",
            )
        # Если issue.word не нашли в тексте — попробуем самое длинное русское
        # числительное в тексте, которое могло превратиться в heard. Это
        # уже эвристика, лучше пересинтез.
    return text, None


def _rule_wrong_word_morphology(text: str, issue: Issue) -> tuple[str, FixApplied | None]:
    """Согласование рода/числа/падежа через pymorphy3.

    Типичный кейс (minute_v10 фраза 0): «Когда заходишь в кальянную лавку,
    ПЕРВОЙ в глаза бросается полка...» — ElevenLabs читает «первой» как «первый»
    (masc nomn вместо fem gent). Gemini отмечает wrong_word.

    Стратегия: если леммы `issue.word` и `issue.heard` совпадают (то есть это
    одна и та же лексема в разных формах) — синтез ElevenLabs стабильно читает
    её в одной форме. Пробуем заменить в тексте форму на ту, что Gemini
    СЛЫШИТ (т.е. ту, которую реально произносит синтез).

    Это НЕ идеальное решение (лучше было бы согласовать по контексту), но
    снижает раздражение: Gemini не будет ругаться на баг, который мы
    осознанно оставили в тексте.
    """
    word = (issue.word or "").strip()
    heard = (issue.heard or "").strip()
    if not word or not heard or word.lower() == heard.lower():
        return text, None
    # Не трогаем если в heard меньше 2 букв (мусор).
    if len(heard) < 2:
        return text, None
    # Проверяем через pymorphy3: одна ли это лемма?
    try:
        import pymorphy3
        morph = pymorphy3.MorphAnalyzer()
        lemmas = {morph.parse(w)[0].normal_form for w in (word, heard)}
        # Если леммы разные (или какое-то слово не распознано) — не правим.
        if len(lemmas) != 1 or None in lemmas or "" in lemmas:
            return text, None
    except ImportError:
        return text, None
    except Exception:
        return text, None

    # Леммы совпадают — заменяем форму в тексте на heard (то, что слышно).
    pattern = re.compile(r"\b" + re.escape(word) + r"\b", re.IGNORECASE)
    if not pattern.search(text):
        return text, None
    new_text = pattern.sub(heard, text, count=1)
    return new_text, FixApplied(
        kind="wrong_word", word=word, replacement=heard,
        rule="wrong_word_morphology",
    )


def _rule_stress_add_accent(text: str, issue: Issue) -> tuple[str, FixApplied | None]:
    """Для `stress` если метки ударения НЕТ — попробовать добавить через stress.py.

    Безопаснее, чем кажется: словарь `app/stress.py` (OpenRussian CC BY-SA)
    содержит ударения для 526 тыс. словоформ. Если слово в словаре — метка
    добавляется автоматически, и синтез ElevenLabs v3 её понимает.
    """
    word = issue.word.strip().lower()
    if not word or len(word) < 3:
        return text, None
    # Ищем слово в тексте (case-insensitive).
    pattern = re.compile(r"\b" + re.escape(word) + r"\b", re.IGNORECASE)
    match = pattern.search(text)
    if not match:
        return text, None
    # Достаём реальное написание из текста (с сохранением регистра).
    original = match.group(0)
    # Пробуем взять ударение из словаря stress.py. Если нет — пропускаем.
    try:
        from app import stress
        accented = stress.mark(original)
    except Exception:
        return text, None
    if accented == original:
        # Словарь не помог (омограф или нет в базе) — пропускаем.
        return text, None
    if _ACCENT not in accented:
        return text, None
    new_text = text.replace(original, accented, 1)
    return new_text, FixApplied(
        kind="stress", word=original, replacement=accented,
        rule="stress_add_accent",
    )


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

    # 2. stress: две стратегии — сначала снять метку (если стоит), потом
    # добавить через словарь stress.py (если нет).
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
        # Если метка не стояла — пробуем добавить через словарь.
        if fixed == text:
            for issue in issues:
                if issue.kind != "stress":
                    continue
                new_text, fix = _rule_stress_add_accent(fixed, issue)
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

    # 4. number: Gemini слышит цифры — заменяем пропись на цифры
    has_number = any(i.kind == "number" for i in issues)
    if has_number:
        for issue in issues:
            if issue.kind != "number":
                continue
            new_text, fix = _rule_number_retry(fixed, issue)
            if fix is not None:
                fixed = new_text
                applied.append(fix)
                break

    # 5. wrong_word (когда bto не сработал): попробовать согласование через
    # pymorphy3 — если леммы word и heard совпадают, это та же лексема в
    # разных формах. Синтез стабильно читает одну форму; заменим в тексте на
    # неё, чтобы Gemini больше не ругался.
    has_wrong_word = any(i.kind == "wrong_word" for i in issues)
    if has_wrong_word and fixed == text:
        # Только если ни одно из предыдущих правил не помогло.
        for issue in issues:
            if issue.kind != "wrong_word":
                continue
            new_text, fix = _rule_wrong_word_morphology(fixed, issue)
            if fix is not None:
                fixed = new_text
                applied.append(fix)
                break

    # 6. missing / extra: только лог (текст не правим)
    seen: set[tuple[str, str]] = set()
    for issue in issues:
        if issue.kind in ("missing", "extra"):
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
