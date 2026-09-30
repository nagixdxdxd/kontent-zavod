"""Тесты для bto_specialist — перебор вариантов произношения бренда В Т О.

Smoke-тест 19.09 показал, что общий _rule_bto застревает в замкнутом
круге (кавычки → ёлочки → audio tags — ничего не помогает стабильно).
bto_specialist перебирает 14 вариантов по очереди — каждая попытка
получает новый вариант.
"""
from __future__ import annotations

import pytest

from app.voice_check.bto_specialist import (
    BtoFixResult, apply_bto_specialist, available_variants_count, list_variants,
)


# ---------------------------------------------------------------------------
# Базовая функциональность
# ---------------------------------------------------------------------------

def test_variants_count_is_at_least_10():
    """У нас должно быть достаточно вариантов чтобы покрыть 5 попыток."""
    count = available_variants_count()
    assert count >= 10, f"слишком мало вариантов: {count}"


def test_list_variants_returns_strings():
    variants = list_variants()
    assert len(variants) == available_variants_count()
    for v in variants:
        assert isinstance(v, str)
        assert len(v) > 0


def test_apply_returns_none_when_no_bto_in_text():
    """Если в тексте нет В Т О — возвращаем None."""
    result = apply_bto_specialist("Кальянный табак шестьсот грамм", 1)
    assert result is None


# ---------------------------------------------------------------------------
# Каждая попытка = новый вариант
# ---------------------------------------------------------------------------

def test_attempt_1_uses_first_variant():
    """attempt=1 → первый вариант (20.09: Вэ-Тэ-О — подтверждённый заказчиком)."""
    result = apply_bto_specialist("Среди них В Т О бренд", 1)
    assert result is not None
    assert "Вэ-Тэ-О" in result.new_text
    assert "В Т О" not in result.new_text


def test_attempt_2_uses_second_variant():
    """attempt=2 → второй вариант (Вэ Тэ О — имена через пробел)."""
    result = apply_bto_specialist("Среди них В Т О бренд", 2)
    assert result is not None
    assert "Вэ Тэ О" in result.new_text


def test_attempt_3_uses_audio_break():
    """attempt=3 → третий вариант (Вэ́ Тэ́ О́ — имена с ударением U+0301)."""
    result = apply_bto_specialist("Среди них В Т О бренд", 3)
    assert result is not None
    # В U+0301 (combining acute accent) содержится в строке
    assert "\u0301" in result.new_text


def test_attempt_uses_different_variant_each_time():
    """Попытки 1..6 дают разные варианты (нет повторов)."""
    text = "Среди них В Т О бренд"
    results = []
    for attempt in range(1, 7):
        r = apply_bto_specialist(text, attempt)
        if r is not None:
            results.append(r.new_text)
    # Все 6 результатов должны быть разными.
    assert len(set(results)) == len(results) == 6


# ---------------------------------------------------------------------------
# Обработка разных написаний В Т О
# ---------------------------------------------------------------------------

def test_handles_compact_bto():
    """«ВТО» (слитное) — должно заменяться."""
    for attempt in range(1, available_variants_count() + 1):
        r = apply_bto_specialist("Килограмм ВТО стоит", attempt)
        if r is not None:
            assert "ВТО" not in r.new_text
            return
    pytest.fail("ни один attempt не сработал")


def test_handles_dot_form():
    """«В.Т.О» (через точки)."""
    for attempt in range(1, available_variants_count() + 1):
        r = apply_bto_specialist("Марка В.Т.О. премиум", attempt)
        if r is not None:
            assert "В.Т.О" not in r.new_text
            return
    pytest.fail("ни один attempt не сработал")


def test_handles_already_spelled_form():
    """«Вэ Тэ О» (уже произнесённые буквы) — тоже считается В Т О."""
    r = apply_bto_specialist("Марка Вэ Тэ О премиум", 1)
    assert r is not None


def test_handles_latin_bto():
    """«BTO» (латиница) — отдельный пул."""
    r = apply_bto_specialist("Brand BTO premium", 1)
    assert r is not None
    # Латиница → первый вариант подставится (как правило — кавычки/имена букв)
    assert "BTO" not in r.new_text


# ---------------------------------------------------------------------------
# Граничные случаи
# ---------------------------------------------------------------------------

def test_attempt_zero_returns_none():
    """attempt=0 — некорректный вход, возвращаем None."""
    r = apply_bto_specialist("В Т О бренд", 0)
    assert r is None


def test_attempt_too_large_returns_none():
    """attempt > available_variants — все варианты перебраны, None."""
    too_large = available_variants_count() + 100
    r = apply_bto_specialist("В Т О бренд", too_large)
    assert r is None


def test_attempt_exactly_at_limit():
    """attempt == available_variants — последний вариант, должен сработать."""
    r = apply_bto_specialist("В Т О бренд", available_variants_count())
    assert r is not None


def test_preserves_surrounding_text():
    """Заменяет только В Т О, остальной текст не трогает."""
    text = "Кальянный бренд В Т О российского производства"
    r = apply_bto_specialist(text, 1)
    assert r is not None
    assert "Кальянный бренд" in r.new_text
    assert "российского производства" in r.new_text
    assert "В Т О" not in r.new_text


def test_only_replaces_first_occurrence():
    """Если в тексте два В Т О — заменяется только первое (чтобы текст не разъехался)."""
    text = "В Т О первый бренд, и второй В Т О тоже"
    r = apply_bto_specialist(text, 1)
    assert r is not None
    assert r.new_text.count("В Т О") == 1  # одно осталось


# ---------------------------------------------------------------------------
# BtoFixResult — структура результата
# ---------------------------------------------------------------------------

def test_result_has_required_fields():
    """BtoFixResult содержит new_text, variant, rule."""
    r = apply_bto_specialist("В Т О бренд", 1)
    assert r is not None
    assert hasattr(r, "new_text")
    assert hasattr(r, "variant")
    assert hasattr(r, "rule")
    # variant — человекочитаемое описание, не пустое
    assert len(r.variant) > 0
    # rule — машинное имя (snake_case)
    assert "_" in r.rule or r.rule.startswith("bto")


# --- Никакой разметки и цифр в вариантах (29.09) ----------------------------

def test_no_variant_smuggles_markup_or_digits():
    """Вариант замены не имеет права нести в текст теги и цифры.

    Полный прогон ролика 29.09 не дал ни одного чистого дубля за 10 попыток.
    Причина — три варианта с audio-тегами и один с числовыми индексами:
      · ElevenLabs тег не исполняет, а проговаривает — в расшифровке «-break»,
        и дубль валит `extra_words`;
      · `voice_qc.numbers` вычитывает из `time="1.0s"` числа 1 и 0, и сверка
        чисел не сходится уже никогда;
      · формы с тегом нет в `_BTO_PATTERNS`, поэтому следующая попытка бренд
        не находит — испорченный текст доживает до последнего дубля.
    """
    from app.voice_check.bto_specialist import _VARIANTS
    from app.voice_qc import numbers

    for rule, replace, _ in _VARIANTS:
        assert "<" not in replace and ">" not in replace, f"{rule}: разметка в варианте"
        assert not any(ch.isdigit() for ch in replace), f"{rule}: цифры в варианте"
        spoken = f"{replace}: восемь грамм на чашу"
        assert numbers(spoken) == [8], f"{rule}: вариант добавил числа в дубль"


def test_every_variant_is_findable_again():
    """После замены бренд должен оставаться узнаваемым для следующей попытки.

    Иначе `apply_bto_specialist` вернёт None, перебор встанет, и текст с
    неудачным вариантом уедет во все оставшиеся дубли.
    """
    from app.voice_check.bto_specialist import _VARIANTS, apply_bto_specialist

    for i, (rule, _, _) in enumerate(_VARIANTS, 1):
        text = "Кальянный табак В Т О, восемь грамм."
        applied = apply_bto_specialist(text, i)
        assert applied is not None, f"{rule}: вариант не применился"
        nxt = apply_bto_specialist(applied.new_text, 1)
        assert nxt is not None, f"{rule}: после замены бренд больше не находится"
