"""Когда бот молчит и берёт задание в работу.

Заказчик 20.08 прислал готовый текст на две с половиной тысячи знаков — историю
бренда с датами, цифрами и фамилиями, — а бот в ответ спросил, для кого ролик и
что должен сделать зритель. Человек уже всё написал; вопросы после такого текста
выглядят так, будто его не прочитали.

Решение о вопросах принимала модель, а она на длинном тексте всегда найдёт, что
уточнить. Поэтому длина задания решает раньше модели.
"""
from __future__ import annotations

import pytest

from app.agents.clarify import _OBVIOUSLY_THIN, _SELF_SUFFICIENT, clarifying_questions


@pytest.mark.asyncio
async def test_long_brief_goes_straight_to_work(monkeypatch) -> None:
    """Длинное задание не должно даже дёргать модель."""
    def _boom(*args, **kwargs):
        raise AssertionError("модель звать не надо — задание и так подробное")

    monkeypatch.setattr("app.agents.clarify.complete", _boom)
    brief = "Историю бренда рассказываем так. " * 40
    assert len(brief) >= _SELF_SUFFICIENT
    assert await clarifying_questions(brief) == []


@pytest.mark.asyncio
async def test_empty_brief_still_asks() -> None:
    assert await clarifying_questions("   ") != []


def test_thresholds_do_not_overlap() -> None:
    assert _OBVIOUSLY_THIN < _SELF_SUFFICIENT
