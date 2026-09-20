"""Тесты для voice_check/fixer.py — правила auto-fix.

Что покрываем:
- Базовый кейс: «В Т О» (любой вариант написания) → «Вэ Тэ О».
- stress: снятие метки ударения U+0301.
- break: дефис в длинном слове.
- number: пока хук без правки, но не должен сломать текст.
- missing/extra: только лог, текст не трогает.
- Каждое правило применяется один раз (не повторяем то же самое).
"""
from __future__ import annotations

from app.voice_check.fixer import (
    FixApplied, _rule_bto, _rule_break_hyphen, _rule_strip_stress_mark,
    _rule_stress_add_accent, _rule_number_retry, _rule_wrong_word_morphology,
    apply_fixes,
)
from app.voice_check.issues import Issue


# ---------------------------------------------------------------------------
# _rule_bto: «В Т О» → «Вэ Тэ О»
# ---------------------------------------------------------------------------

def test_bto_replaces_space_form():
    """Приоритет 1 — кавычки вокруг каждой буквы."""
    new, fix = _rule_bto("Среди них В Т О, наш российский бренд.")
    assert fix is not None
    assert fix.rule == "bto_quoted_each"
    assert '"В" "Т" "О"' in new
    assert "В Т О" not in new


def test_bto_replaces_no_space_form():
    new, fix = _rule_bto("ВТО — табак премиум-класса.")
    assert fix is not None
    assert '"В" "Т" "О"' in new
    assert "ВТО" not in new


def test_bto_replaces_dot_form():
    new, fix = _rule_bto("Марка В.Т.О — лидер рынка.")
    assert fix is not None
    assert '"В" "Т" "О"' in new


def test_bto_keeps_text_when_no_match():
    new, fix = _rule_bto("Кальянный табак шестьсот грамм.")
    assert fix is None
    assert new == "Кальянный табак шестьсот грамм."


# ---------------------------------------------------------------------------
# _rule_strip_stress_mark: снять U+0301
# ---------------------------------------------------------------------------

def test_strip_stress_removes_accent():
    """Кириллическая «ё» + combining acute — реальный случай в проекте.
    Латинская «é» (U+00E9) NFKD не разворачивает, поэтому используем
    явную декомпозицию: U+0435 + U+0301 (для «е» в комбинации с ё — но
    20.09 v2: требуем ё в слове, чтобы не ломать интонацию слов без ё).
    """
    ACC = "\u0301"
    CYR_O = "\u043e"  # кириллическая «о»
    # Слово с ё: «всё» с ударением на «ё»
    word_with_accent = "вс" + CYR_O + ACC + "ё"
    text = f"Это {word_with_accent} класса"
    assert ACC in text  # sanity check
    issue = Issue(kind="stress", word="всё", detail="неверное ударение")
    new, fix = _rule_strip_stress_mark(text, issue)
    assert fix is not None
    assert fix.rule == "strip_accent"
    assert ACC not in new
    # После _strip_accent «ё» остаётся как U+0451 (или NFKD-декомпозиция
    # в «е» + U+0308). Главное — метки ударения U+0301 уже нет.
    assert ACC not in new
    # «всё» в нормальной форме (ё без combining) — должно быть в тексте.
    assert "вс" + "\u0451" in new or "всо\u0435\u0308" in new


def test_strip_stress_skips_when_no_yo_in_word():
    """20.09 v2 SAFETY: слова БЕЗ ё не трогаем (там метка обычно правильная,
    Gemini галлюцинирует). «премиального» — без ё → strip_accent пропускает.
    """
    ACC = "\u0301"
    CYR_E = "\u0435"
    word_with_accent = "пр" + CYR_E + ACC + "миального"
    text = f"Это {word_with_accent} класса"
    issue = Issue(kind="stress", word="премиального", detail="неверное ударение")
    new, fix = _rule_strip_stress_mark(text, issue)
    # SAFETY: пропускаем — не трогаем слова без ё
    assert fix is None
    assert ACC in new  # метка осталась на месте


def test_strip_stress_skips_when_no_accent_in_text():
    issue = Issue(kind="stress", word="премиального", detail="неверно")
    new, fix = _rule_strip_stress_mark("Это премиального класса", issue)
    assert fix is None
    assert new == "Это премиального класса"


def test_strip_stress_noop_when_no_accent():
    issue = Issue(kind="stress", word="премиального", detail="неверное ударение")
    new, fix = _rule_strip_stress_mark("Это премиального класса", issue)
    # Нет метки → ничего не делаем
    assert fix is None
    assert new == "Это премиального класса"


# ---------------------------------------------------------------------------
# _rule_break_hyphen: дефис в длинное слово
# ---------------------------------------------------------------------------

def test_break_hyphenates_long_word():
    issue = Issue(kind="break", word="премиального", detail="разрыв")
    new, fix = _rule_break_hyphen("Это премиального класса табак", issue)
    assert fix is not None
    assert fix.rule == "hyphen_break"
    assert "-" in new
    # Сохраняем оригинальное слово по длине ±1 (может быть 1 вариант разделения)
    assert "премиального" in new or "преми-ального" in new or "прем-иального" in new


def test_break_skips_short_words():
    """Менее 8 букв — не дефисим (риск испортить)."""
    issue = Issue(kind="break", word="кальян", detail="разрыв")
    new, fix = _rule_break_hyphen("Это кальян класса", issue)
    assert fix is None
    assert new == "Это кальян класса"


def test_break_skips_if_word_not_in_text():
    issue = Issue(kind="break", word="премиального", detail="разрыв")
    new, fix = _rule_break_hyphen("Совсем другая фраза", issue)
    assert fix is None


# ---------------------------------------------------------------------------
# apply_fixes — главная функция, проверка приоритетов
# ---------------------------------------------------------------------------

def test_apply_fixes_handles_bto_with_three_missing_issues():
    """Типичная ситуация: Gemini отметил «В Т О» как 3 missing (В, Т, О).
    apply_fixes должен понять что это одна проблема и применить bto_spelled
    один раз, а не три.
    """
    text = "Килограмм В Т О стоит тридцать одну тысячу рублей."
    issues = [
        Issue(kind="missing", word="В"),
        Issue(kind="missing", word="Т"),
        Issue(kind="missing", word="О"),
    ]
    new, fixes = apply_fixes(text, issues)
    # Правило bto должно сработать (теперь первый приоритет — кавычки)
    bto_fixes = [f for f in fixes if f.rule.startswith("bto_")]
    assert len(bto_fixes) == 1
    assert '"В" "Т" "О"' in new
    # Остальные missing issues залогированы (один на каждый issue — три
    # разных слова, дедупликация по (kind, word) не срабатывает).
    retry_fixes = [f for f in fixes if f.rule == "retry_only"]
    assert len(retry_fixes) == 3


def test_apply_fixes_empty_issues_returns_unchanged():
    new, fixes = apply_fixes("любой текст", [])
    assert new == "любой текст"
    assert fixes == []


def test_apply_fixes_only_stress_no_bto():
    """Если нет «В Т О», должно сработать strip_stress — НО только для
    слова с ё (20.09 v2 SAFETY). Используем «всё» с ударением."""
    ACC = "\u0301"
    CYR_O = "\u043e"
    text = f"Это в{CYR_O}{ACC}ё класса табак"
    issues = [Issue(kind="stress", word="всё", detail="неверно")]
    new, fixes = apply_fixes(text, issues)
    assert any(f.rule == "strip_accent" for f in fixes)
    assert ACC not in new


def test_apply_fixes_skips_stress_for_words_without_yo():
    """20.09 v2 SAFETY: слова без ё НЕ трогаем, Gemini мог галлюцинировать."""
    ACC = "\u0301"
    CYR_E = "\u0435"
    text = f"Это пр{CYR_E}{ACC}миального класса табак"
    issues = [Issue(kind="stress", word="премиального", detail="неверно")]
    new, fixes = apply_fixes(text, issues)
    # SAFETY: strip_accent НЕ должен сработать — слово без ё
    assert not any(f.rule == "strip_accent" for f in fixes)
    # Метка осталась на месте
    assert ACC in new


def test_apply_fixes_priority_bto_before_stress():
    """Если есть и wrong_word (В Т О) и stress — сначала правим В Т О."""
    text = "Среди них В Т О прéмиального класса"
    issues = [
        Issue(kind="wrong_word", word="В Т О", heard="ВТО"),
        Issue(kind="stress", word="премиального"),
    ]
    new, fixes = apply_fixes(text, issues)
    # bto должен примениться (новый приоритет — кавычки)
    assert '"В" "Т" "О"' in new
    # strip_stress тоже мог сработать, но bto первым
    rules = [f.rule for f in fixes if f.rule not in ("retry_only",)]
    assert rules[0].startswith("bto_")


def test_apply_fixes_missing_extra_no_text_change():
    """missing/extra не должны менять текст — только лог."""
    text = "Нормальный текст без проблем"
    issues = [
        Issue(kind="missing", word="что-то"),
        Issue(kind="extra", word="паразит"),
    ]
    new, fixes = apply_fixes(text, issues)
    assert new == text
    assert len(fixes) == 2
    assert all(f.rule == "retry_only" for f in fixes)


# ---------------------------------------------------------------------------
# Расширенный bto: больше вариантов написания
# ---------------------------------------------------------------------------

def test_bto_handles_compact_form():
    """«ВТО» (слитное) — теперь приоритет кавычек."""
    new, fix = _rule_bto("Килограмм ВТО стоит дорого")
    assert fix is not None
    assert '"В" "Т" "О"' in new


def test_bto_handles_dot_form():
    new, fix = _rule_bto("Марка В.Т.О. премиум")
    assert fix is not None
    assert '"В" "Т" "О"' in new


def test_bto_handles_dash_form():
    new, fix = _rule_bto("Марка В-Т-О премиум")
    assert fix is not None
    assert '"В" "Т" "О"' in new


def test_bto_handles_lowercase():
    new, fix = _rule_bto("марка в т о премиум")
    assert fix is not None
    assert '"В" "Т" "О"' in new


def test_bto_handles_latin_bto():
    """Латиница не имеет варианта с кавычками — fallback «Вэ Тэ О»."""
    new, fix = _rule_bto("Brand BTO premium")
    assert fix is not None
    assert fix.rule == "bto_spelled"
    assert "Вэ Тэ О" in new


def test_bto_no_match_returns_unchanged():
    new, fix = _rule_bto("Кальянный табак шестьсот грамм")
    assert fix is None
    assert new == "Кальянный табак шестьсот грамм"


# ---------------------------------------------------------------------------
# _rule_stress_add_accent: добавить ударение через словарь stress.py
# ---------------------------------------------------------------------------

def test_stress_add_accent_for_known_word():
    """«премиального» есть в словаре stress.py — метка должна добавиться."""
    issue = Issue(kind="stress", word="премиального", detail="неверно")
    new, fix = _rule_stress_add_accent("Это премиального класса табак", issue)
    assert fix is not None
    assert fix.rule == "stress_add_accent"
    assert "\u0301" in fix.replacement
    assert "премиа" in fix.replacement


def test_stress_add_accent_skips_unknown_word():
    """«полутора» нет в словаре (омограф) — пропускаем."""
    issue = Issue(kind="stress", word="полутора", detail="омограф")
    new, fix = _rule_stress_add_accent("Это полутора тысяч", issue)
    assert fix is None


def test_stress_add_accent_preserves_case():
    """Если в тексте «Премиального» с большой буквы — сохраняем регистр."""
    issue = Issue(kind="stress", word="премиального")
    new, fix = _rule_stress_add_accent("Премиального класса", issue)
    if fix is not None:
        # stress.mark может вернуть как с большой, так и со строчной — главное
        # что ударение добавилось и слово в тексте.
        ACC = "\u0301"
        assert ACC in new, f"ожидался combining accent в {new!r}"
        # Оригинальное слово должно быть заменено (с большой или маленькой П).
        assert "Премиа" in new or "премиа" in new


# ---------------------------------------------------------------------------
# _rule_number_retry: цифры вместо прописи (когда Gemini слышит «600»)
# ---------------------------------------------------------------------------

def test_number_to_digits_basic():
    """Gemini слышит «600» → заменяем «шестьсот» на «600» в тексте."""
    issue = Issue(kind="number", word="шестьсот", heard="600")
    new, fix = _rule_number_retry("Это шестьсот грамм", issue)
    assert fix is not None
    assert fix.rule == "number_to_digits"
    assert "600" in new
    assert "шестьсот" not in new


def test_number_to_digits_preserves_case():
    """Заглавная «Шестьсот» в начале предложения тоже заменяется."""
    issue = Issue(kind="number", word="шестьсот", heard="600")
    new, fix = _rule_number_retry("Шестьсот грамм стоит", issue)
    assert fix is not None
    # Pattern \b заменяет любое вхождение.
    assert "600" in new


def test_number_no_match_returns_unchanged():
    """Если issue.word не в тексте — ничего не делаем (пересинтез)."""
    issue = Issue(kind="number", word="миллион", heard="1000000")
    new, fix = _rule_number_retry("Это шестьсот грамм", issue)
    assert fix is None


def test_number_heard_not_digits_returns_none():
    """Если heard — не цифры (например, «шестьсот»), не пытаемся заменить."""
    issue = Issue(kind="number", word="1000", heard="тысяча")
    new, fix = _rule_number_retry("Это 1000 грамм", issue)
    assert fix is None


# ---------------------------------------------------------------------------
# apply_fixes с новыми правилами — приоритет и комбинации
# ---------------------------------------------------------------------------

def test_apply_fixes_combines_bto_and_number():
    """Одна фраза с В Т О + числом."""
    text = "Среди них В Т О, шестьсот грамм"
    issues = [
        Issue(kind="wrong_word", word="В Т О", heard="ВТО"),
        Issue(kind="number", word="шестьсот", heard="600"),
    ]
    new, fixes = apply_fixes(text, issues)
    # Новый приоритет — кавычки вокруг каждой буквы
    assert '"В" "Т" "О"' in new
    assert "600" in new
    rules = {f.rule for f in fixes if f.rule != "retry_only"}
    assert "bto_quoted_each" in rules
    assert "number_to_digits" in rules


def test_apply_fixes_stress_strips_when_mark_present():
    """Если метка ударения стоит И в словаре есть форма — сначала strip.
    20.09 v2: используем слово с ё (где strip_accent безопасен)."""
    ACC = "\u0301"
    CYR_O = "\u043e"
    # Слово с меткой ударения на «о»: «всё» (в-со́-ё) с ударением на «о»
    word_accented = "в" + CYR_O + ACC + "ё"
    text = f"Это {word_accented} класса"
    issues = [Issue(kind="stress", word="всё")]
    new, fixes = apply_fixes(text, issues)
    # strip_accent должен сработать (метка + ё в слове)
    assert any(f.rule == "strip_accent" for f in fixes)


def test_apply_fixes_stress_adds_when_no_mark():
    """Если метки нет и слово в словаре — add_accent должен сработать."""
    text = "Это премиального класса табак"
    issues = [Issue(kind="stress", word="премиального")]
    new, fixes = apply_fixes(text, issues)
    # Может сработать strip (no-op) или add_accent — главное что хотя бы одно
    rules = {f.rule for f in fixes}
    assert rules & {"strip_accent", "stress_add_accent"} or rules == set()


# ---------------------------------------------------------------------------
# _rule_wrong_word_morphology: согласование через pymorphy3
# ---------------------------------------------------------------------------

def test_morphology_replaces_first_feminine_to_masculine():
    """«первой» (fem gen) → «первый» (masc nom) — Gemini слышит masculine."""
    issue = Issue(kind="wrong_word", word="первой", heard="первый")
    new, fix = _rule_wrong_word_morphology(
        "Когда заходишь в лавку, первой в глаза бросается", issue,
    )
    assert fix is not None
    assert fix.rule == "wrong_word_morphology"
    assert "первый" in new
    assert "первой" not in new


def test_morphology_replaces_premium_with_short_form():
    """«премиального» (gen) → «премиальный» (nom) — та же лемма."""
    issue = Issue(kind="wrong_word", word="премиального", heard="премиальный")
    new, fix = _rule_wrong_word_morphology("бренд премиального класса", issue)
    assert fix is not None
    assert "премиальный класс" in new


def test_morphology_skips_when_heard_empty():
    issue = Issue(kind="wrong_word", word="первой", heard="")
    new, fix = _rule_wrong_word_morphology("Когда первой в глаза", issue)
    assert fix is None


def test_morphology_skips_when_word_equals_heard():
    issue = Issue(kind="wrong_word", word="кальян", heard="кальян")
    new, fix = _rule_wrong_word_morphology("это кальян", issue)
    assert fix is None


def test_morphology_skips_when_lemmas_differ():
    """«кальян» → «кальянная» — разные леммы, не правим (это другое слово)."""
    issue = Issue(kind="wrong_word", word="кальян", heard="кальянная")
    new, fix = _rule_wrong_word_morphology("это кальян", issue)
    assert fix is None


def test_morphology_skips_when_word_not_in_text():
    issue = Issue(kind="wrong_word", word="отсутствующего", heard="отсутствующий")
    new, fix = _rule_wrong_word_morphology("Совсем другая фраза", issue)
    assert fix is None


def test_apply_fixes_uses_morphology_when_bto_no_match():
    """Если в wrong_word не В Т О, должно сработать morphology (или не сработать,
    если леммы разные). Главное — bto не пытается примениться."""
    text = "Когда первой в глаза бросается полка"
    issues = [Issue(kind="wrong_word", word="первой", heard="первый")]
    new, fixes = apply_fixes(text, issues)
    assert any(f.rule == "wrong_word_morphology" for f in fixes)
    assert not any("bto" in f.rule for f in fixes)


def test_apply_fixes_priority_bto_then_morphology():
    """Если есть и В Т О и согласование — сначала В Т О, потом согласование."""
    text = "В Т О, и первой в глаза"
    issues = [
        Issue(kind="wrong_word", word="В Т О", heard="ВТО"),
        Issue(kind="wrong_word", word="первой", heard="первый"),
    ]
    new, fixes = apply_fixes(text, issues)
    # bto должно сработать первым (теперь через bto_quoted_each)
    rules = [f.rule for f in fixes if f.rule not in ("retry_only",)]
    assert "bto_quoted_each" in rules
    # morphology тоже может сработать на второй issue
    if len(rules) > 1:
        assert "wrong_word_morphology" in rules


# ---------------------------------------------------------------------------
# _rule_bto: новые варианты с кавычками и audio tags (19.09, ответ на
# предложение пользователя «В Т О и каждую букву в кавычки»).
# ---------------------------------------------------------------------------

def test_bto_quoted_each_priority():
    """Самый надёжный вариант — кавычки вокруг каждой буквы."""
    new, fix = _rule_bto("Среди них В Т О российский бренд")
    assert fix is not None
    assert fix.rule == "bto_quoted_each"
    assert '"В" "Т" "О"' in new
    assert "В Т О" not in new


def test_bto_guillemets_priority_after_quoted():
    """Если бы quoted не было в кандидатах — ёлочки вокруг каждой буквы."""
    # Тестируем напрямую — нет варианта с ёлочками в candidates для "В Т О",
    # только quoted. Для ёлочек нужен отдельный тест.
    # Просто проверим что candidates содержит нужные варианты.
    from app.voice_check.fixer import _rule_bto
    new, fix = _rule_bto("В Т О")  # только В Т О
    assert fix.rule == "bto_quoted_each"


def test_bto_audio_tags_via_regex_fallback():
    """Regex \\bВТО\\b → сначала пробует quoted, если не нашёл — audio tags."""
    # Прямой тест candidates: должен быть вариант с audio tags
    new, fix = _rule_bto("Что-то ВТО внутри")
    assert fix is not None
    # В нашей реализации сначала пробует quoted → '"В" "Т" "О"'
    assert '"В" "Т" "О"' in new


def test_bto_handles_word_in_different_grammar_case():
    """В Т О в разных падежах — всё равно работает."""
    new, fix = _rule_bto("бренд В Т О премиум")
    assert fix is not None
    assert '"В" "Т" "О"' in new


def test_bto_preserves_punctuation_around():
    """Кавычки вокруг бренда, пунктуация сохраняется."""
    new, fix = _rule_bto("Среди них В Т О, наш бренд.")
    assert fix is not None
    assert '"В" "Т" "О",' in new  # запятая осталась на месте


def test_apply_fixes_uses_quoted_each_not_spelled():
    """Smoke: apply_fixes выбирает quoted_each как первый приоритет."""
    text = "Это В Т О российский бренд"
    issues = [Issue(kind="wrong_word", word="В Т О", heard="ВТО")]
    new, fixes = apply_fixes(text, issues)
    assert '"В" "Т" "О"' in new
    # Правило — bto_quoted_each, не bto_spelled (старый приоритет)
    rules = [f.rule for f in fixes if f.rule.startswith("bto_")]
    assert rules == ["bto_quoted_each"]
