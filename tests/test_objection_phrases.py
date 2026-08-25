"""Подбор готовых отработок под задание.

Заказчик 18.08: «мне не хватает прям отработки. Что нужно сказать?» Фразы взяты
из таблицы отдела продаж (72 пары). Целиком она в промпт не влезает, поэтому
подбираются близкие — тесты держат подбор точным в обе стороны: своё берём,
чужое не тащим.
"""
from __future__ import annotations

from app.agents.context import _objections, build_for_brief


def test_picks_the_matching_objection() -> None:
    got = _objections("Отработка возражения: ваш табак слишком дорогой, мы не премиальный магазин")
    assert got, "по своей теме отработки обязаны найтись"
    assert "дорог" in got[0][0].lower()


def test_answers_are_verbatim_sales_speech() -> None:
    """Фразы должны быть репликами, а не пересказом: проверяем цифру из таблицы."""
    got = _objections("возражение про цену: дорогой табак, маржа, наценка")
    assert any("626" in answer for _, answer in got)


def test_foreign_topic_gets_nothing() -> None:
    """Без порога отсечки в контекст лезли случайные фразы."""
    assert _objections("Знакомство и доверие при первом визите") == []


def test_context_marks_phrases_as_direct_speech() -> None:
    context = build_for_brief("возражение: табак слишком дорогой")
    assert "говорить дословно" in context


def test_tin_is_rewritten_even_in_background() -> None:
    """Жестянка приходила фоном в НЕтоварных планах — там описание не подставлялось.

    Пробный прогон 19.08, план 2: «a matte black tin of WTO tobacco partly visible
    at the edge», `product: false` — образцы и описание банки к нему не шли.
    """
    from app.pipelines.story import _WRONG_TIN

    bad = "a matte black tin of WTO tobacco partly visible at the edge"
    assert _WRONG_TIN.search(bad)
    assert "tin" not in _WRONG_TIN.sub("glass jar", bad)
    assert _WRONG_TIN.sub("glass jar", "tinted glass, one continuous take") == (
        "tinted glass, one continuous take"
    )
