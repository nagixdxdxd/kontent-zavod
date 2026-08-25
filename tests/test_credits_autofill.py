"""Дожим баланса до автопополнения — и почему он выключен.

Задача #42 от 20.08 встала в щели: сто четыре кредита при нужных двухстах.
Снимать нельзя, а автопополнение, как мы думали, срабатывает на сотне — и потому
молчит. Логику дожима написали: дотратить остаток дешёвыми кадрами и подождать
зачисления.

Проверка на живом счёте в тот же день показала, что предпосылка неверна. Баланс
дожали со ста трёх до девяноста девяти — и ничего не пришло. В журнале списаний
все пополнения оказались разовыми «Credit Package», купленными руками:
автопополнения у нас нет вовсе. Четыре кредита сгорели впустую.

Поэтому по умолчанию порог равен нулю — логика спит. Тесты держат и это, и саму
арифметику решения на случай, когда автопополнение действительно настроят.
"""
from __future__ import annotations

import pytest

from app.config import settings
from app.integrations.media import _worth_nudging


@pytest.fixture
def _autofill_on(monkeypatch):
    """Как если бы автопополнение было настроено на сотне."""
    monkeypatch.setattr(settings, "credits_autofill_at", 100.0)
    monkeypatch.setattr(settings, "credits_autofill_nudge_gap", 25.0)


def test_disabled_by_default() -> None:
    """Пока автопополнения нет, дожимать нечего — иначе жжём кредиты зря."""
    assert settings.credits_autofill_at == 0.0
    assert _worth_nudging(have=104, need=200) is False


def test_the_stuck_case_is_nudged(_autofill_on) -> None:
    """Ровно случай задачи #42 — при включённом автопополнении."""
    assert _worth_nudging(have=104, need=200) is True


def test_enough_money_is_left_alone(_autofill_on) -> None:
    assert _worth_nudging(have=500, need=200) is False


def test_far_from_the_threshold_we_do_not_burn_credits(_autofill_on) -> None:
    """Сжигать три сотни ради пополнения — безумие: отказываем честно."""
    assert _worth_nudging(have=400, need=900) is False


def test_below_the_threshold_we_just_wait(_autofill_on) -> None:
    assert _worth_nudging(have=90, need=200) is False


def test_gap_boundary_is_respected(_autofill_on) -> None:
    edge = settings.credits_autofill_at + settings.credits_autofill_nudge_gap
    assert _worth_nudging(have=edge, need=edge + 1) is True
    assert _worth_nudging(have=edge + 1, need=edge + 2) is False


@pytest.mark.asyncio
async def test_nudge_stops_when_frames_fail(monkeypatch, _autofill_on) -> None:
    """Генератор не отвечает — не крутимся в цикле, а отдаём баланс как есть."""
    from app.integrations import media

    async def _broken(*args, **kwargs):
        raise RuntimeError("провайдер молчит")

    monkeypatch.setattr(media, "image", _broken)
    assert await media._spend_down_to_autofill(104.0) == 104.0
