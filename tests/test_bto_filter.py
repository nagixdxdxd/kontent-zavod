"""Тесты для bto_filter — фильтр false-positive issues на бренд В Т О.

Smoke-тест 19.09 показал: какой вариант написания бренда ни возьми,
Gemini ставит wrong_word (потому что сравнивает услышанное с текстом,
а они неизбежно отличаются). Этот фильтр отсекает такие issues.
"""
from __future__ import annotations

from app.voice_check.bto_filter import (
    filter_bto_false_positives, is_bto_in_text,
)
from app.voice_check.issues import Issue


# ---------------------------------------------------------------------------
# is_bto_in_text — детектор варианта бренда в произвольной строке
# ---------------------------------------------------------------------------

def test_detects_basic_variants():
    for v in ["В Т О", "ВТО", "Вэ Тэ О", "Вэ-Тэ-О", "BTO", "B T O"]:
        assert is_bto_in_text(v), f"должен детектить {v!r}"


def test_detects_in_sentence():
    """Детектит бренд внутри фразы, а не только изолированно."""
    assert is_bto_in_text("Среди них В Т О российский бренд")
    assert is_bto_in_text("Килограмм ВТО стоит дорого")
    assert is_bto_in_text("BTO premium tobacco")


def test_ignores_unrelated_words():
    for w in ["кальян", "премиального", "табак", "Boris", ""]:
        assert not is_bto_in_text(w), f"НЕ должен детектить {w!r}"


def test_ignores_random_substring_matches():
    """«В Т» или «Т О» как подстроки НЕ должны детектить бренд."""
    # Частичное совпадение без всех трёх букв — не бренд.
    assert not is_bto_in_text("в тот день")
    assert not is_bto_in_text("это оно")


def test_normalizes_quotes_and_spaces():
    """Кавычки и лишние пробелы не мешают детекции."""
    assert is_bto_in_text('"В Т О"')
    assert is_bto_in_text("«В Т О»")
    assert is_bto_in_text("В   Т   О")


# ---------------------------------------------------------------------------
# filter_bto_false_positives — главная функция
# ---------------------------------------------------------------------------

def test_drops_wrong_word_for_bto_variant():
    """wrong_word про вариант В Т О — это false positive, дропаем."""
    issues = [
        Issue(kind="wrong_word", word="В Т О", heard="ВТО"),
    ]
    result = filter_bto_false_positives(issues)
    assert result == []


def test_drops_missing_for_bto():
    """missing про «В», «Т», «О» — дропаем ТОЛЬКО в контексте брендового issue.
    Без контекстного issue (явного В Т О в списке) — одиночные буквы не трогаем.
    """
    # С контекстом — должны дропаться
    issues_with_context = [
        Issue(kind="wrong_word", word="В Т О", heard="ВТО"),
        Issue(kind="missing", word="В"),
        Issue(kind="missing", word="Т"),
        Issue(kind="missing", word="О"),
    ]
    result = filter_bto_false_positives(issues_with_context)
    assert result == []  # все 4 дропаются (3 missing в контексте)

    # Без контекста — не дропаем (могут быть реальные пропуски буквы)
    issues_no_context = [
        Issue(kind="missing", word="В"),
        Issue(kind="missing", word="Т"),
        Issue(kind="missing", word="О"),
    ]
    result = filter_bto_false_positives(issues_no_context)
    assert len(result) == 3  # не дропаем без контекста


def test_drops_extra_for_bto():
    issues = [Issue(kind="extra", word="ВТО")]
    result = filter_bto_false_positives(issues)
    assert result == []


def test_drops_break_for_bto():
    """break — синтез «рвёт» бренд (В | Т | О) — false positive, дропаем."""
    issues = [Issue(kind="break", word="ВТО", heard="ВТО")]
    result = filter_bto_false_positives(issues)
    assert result == []


def test_keeps_unrelated_issues():
    """Issues не про бренд должны пройти через фильтр без изменений."""
    issues = [
        Issue(kind="stress", word="полутора", detail="неверное ударение"),
        Issue(kind="number", word="шестьсот", heard="600"),
        Issue(kind="missing", word="что-то"),
    ]
    result = filter_bto_false_positives(issues)
    assert len(result) == 3


def test_keeps_stress_about_bto_letters():
    """stress про «Вэ Тэ О» (имена букв) — может быть реальной проблемой
    с ударением, не дропаем. Это уже другая семантика."""
    issues = [
        Issue(kind="stress", word="Вэ Тэ О", detail="неверное ударение в 'Вэ'"),
    ]
    result = filter_bto_false_positives(issues)
    assert len(result) == 1  # НЕ дропаем stress


def test_keeps_number_unrelated_to_bto():
    """«шестьсот» — не бренд, проходит."""
    issues = [Issue(kind="number", word="шестьсот", heard="600")]
    result = filter_bto_false_positives(issues)
    assert len(result) == 1


def test_mixed_issues_partial_filter():
    """Микс из брендовых и обычных — фильтруем только брендовые."""
    issues = [
        Issue(kind="wrong_word", word="В Т О", heard="ВТО"),       # BTO → drop
        Issue(kind="stress", word="полутора"),                     # keep
        Issue(kind="missing", word="В"),                           # BTO → drop
        Issue(kind="extra", word="паразит"),                       # keep
        Issue(kind="number", word="1000"),                         # keep
    ]
    result = filter_bto_false_positives(issues)
    assert len(result) == 3
    kinds = [i.kind for i in result]
    assert kinds == ["stress", "extra", "number"]


def test_drops_when_heard_is_bto_variant():
    """Если heard содержит вариант бренда — это тоже false positive."""
    issues = [
        Issue(kind="wrong_word", word="Вэ Тэ О", heard="ВТО"),
    ]
    result = filter_bto_false_positives(issues)
    assert result == []


def test_handles_lowercase_bto_in_text():
    """Lowercase варианты тоже детектятся."""
    issues = [
        Issue(kind="wrong_word", word="в т о", heard="вто"),
    ]
    result = filter_bto_false_positives(issues)
    assert result == []


def test_does_not_drop_substring_match():
    """«ВТ» или «ТО» как подстроки — НЕ дропаем (могут быть реальные баги)."""
    # «ВО» как слово — не бренд (нет Т).
    issues = [
        Issue(kind="wrong_word", word="ВО", heard="ВО"),
    ]
    result = filter_bto_false_positives(issues)
    assert len(result) == 1


def test_empty_input_returns_empty():
    assert filter_bto_false_positives([]) == []
