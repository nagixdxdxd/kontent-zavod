"""Ударения по смыслу фразы там, где словарь молчит (заказчик 11.09).

Проверка на слух 11.09: без метки прошлая модель читала «полкАх», а с меткой
следует ей. Омографы — мастера, полках, цены, уже, потом — словарь не размечает
принципиально, их размечает языковая модель, а код проверяет её ответ.
"""
from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, patch

import pytest

from app import stress, stress_context


@pytest.fixture(autouse=True)
def _fresh_cache(monkeypatch):
    monkeypatch.setattr(stress_context, "_cache", {})
    monkeypatch.setattr(stress_context.settings, "voice_stress_context", True)


def _run(text: str, reply) -> tuple[str, AsyncMock]:
    fake = AsyncMock(return_value=json.dumps(reply, ensure_ascii=False)
                     if not isinstance(reply, str) else reply)
    with patch.object(stress_context, "complete", new=fake):
        return asyncio.run(stress_context.fill(text)), fake


def test_omographs_get_their_stress_by_context() -> None:
    text = stress.mark("Мастера на полках видят цены.")
    got, _ = _run(text, {"1": "мастера́", "2": "по́лках", "3": "це́ны"})
    assert got == "Мастера́ на по́лках ви́дят це́ны."


def test_dictionary_marks_are_left_alone() -> None:
    text = stress.mark("Мастера видят.")
    got, _ = _run(text, {"1": "ма́стера"})
    assert "ви́дят" in got


def test_changed_letters_are_rejected() -> None:
    text = stress.mark("Мастера на полках.")
    got, _ = _run(text, {"1": "мастерская́", "2": "полках"})
    assert got == text


def test_yo_is_restored_by_meaning() -> None:
    got, _ = _run(stress.mark("Это все."), {"1": "всё"})
    assert got.endswith("всё.")


def test_model_failure_keeps_the_text() -> None:
    text = stress.mark("Мастера на полках.")
    fake = AsyncMock(side_effect=RuntimeError("нет связи"))
    with patch.object(stress_context, "complete", new=fake):
        assert asyncio.run(stress_context.fill(text)) == text


def test_same_text_asks_the_model_once() -> None:
    text = stress.mark("Мастера на полках.")
    fake = AsyncMock(return_value=json.dumps({"1": "мастера́", "2": "по́лках"}, ensure_ascii=False))
    with patch.object(stress_context, "complete", new=fake):
        asyncio.run(stress_context.fill(text))
        asyncio.run(stress_context.fill(text))
    assert fake.await_count == 1
