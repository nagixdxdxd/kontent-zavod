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
    apply_fixes,
)
from app.voice_check.issues import Issue


# ---------------------------------------------------------------------------
# _rule_bto: «В Т О» → «Вэ Тэ О»
# ---------------------------------------------------------------------------

def test_bto_replaces_space_form():
    new, fix = _rule_bto("Среди них В Т О, наш российский бренд.")
    assert fix is not None
    assert fix.rule == "bto_spelled"
    assert "Вэ Тэ О" in new
    assert "В Т О" not in new


def test_bto_replaces_no_space_form():
    new, fix = _rule_bto("ВТО — табак премиум-класса.")
    assert fix is not None
    assert "Вэ Тэ О" in new
    assert "ВТО" not in new


def test_bto_replaces_dot_form():
    new, fix = _rule_bto("Марка В.Т.О — лидер рынка.")
    assert fix is not None
    assert "Вэ Тэ О" in new


def test_bto_keeps_text_when_no_match():
    new, fix = _rule_bto("Кальянный табак шестьсот грамм.")
    assert fix is None
    assert new == "Кальянный табак шестьсот грамм."


# ---------------------------------------------------------------------------
# _rule_strip_stress_mark: снять U+0301
# ---------------------------------------------------------------------------

def test_strip_stress_removes_accent():
    """Кириллическая «е» + combining acute — реальный случай в проекте.
    Латинская «é» (U+00E9) NFKD не разворачивает, поэтому используем
    явную декомпозицию: U+0435 + U+0301.
    """
    ACC = "\u0301"
    CYR_E = "\u0435"  # кириллическая «е»
    word_with_accent = "пр" + CYR_E + ACC + "миального"
    text = f"Это {word_with_accent} класса"
    assert ACC in text  # sanity check
    issue = Issue(kind="stress", word="премиального", detail="неверное ударение")
    new, fix = _rule_strip_stress_mark(text, issue)
    assert fix is not None
    assert fix.rule == "strip_accent"
    assert ACC not in new
    assert "пр" + CYR_E + "миального" in new  # без метки, кириллическая е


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
    # Правило bto должно сработать
    bto_fixes = [f for f in fixes if f.rule == "bto_spelled"]
    assert len(bto_fixes) == 1
    assert "Вэ Тэ О" in new
    # Остальные missing issues залогированы (один на каждый issue — три
    # разных слова, дедупликация по (kind, word) не срабатывает).
    retry_fixes = [f for f in fixes if f.rule == "retry_only"]
    assert len(retry_fixes) == 3


def test_apply_fixes_empty_issues_returns_unchanged():
    new, fixes = apply_fixes("любой текст", [])
    assert new == "любой текст"
    assert fixes == []


def test_apply_fixes_only_stress_no_bto():
    """Если нет «В Т О», должно сработать strip_stress."""
    ACC = "\u0301"
    CYR_E = "\u0435"
    text = f"Это пр{CYR_E}{ACC}миального класса табак"
    issues = [Issue(kind="stress", word="премиального", detail="неверно")]
    new, fixes = apply_fixes(text, issues)
    assert any(f.rule == "strip_accent" for f in fixes)
    assert ACC not in new


def test_apply_fixes_priority_bto_before_stress():
    """Если есть и wrong_word (В Т О) и stress — сначала правим В Т О."""
    text = "Среди них В Т О прéмиального класса"
    issues = [
        Issue(kind="wrong_word", word="В Т О", heard="ВТО"),
        Issue(kind="stress", word="премиального"),
    ]
    new, fixes = apply_fixes(text, issues)
    # bto должен примениться
    assert "Вэ Тэ О" in new
    # strip_stress тоже мог сработать, но bto первым
    rules = [f.rule for f in fixes if f.rule not in ("retry_only",)]
    assert rules[0] == "bto_spelled"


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
