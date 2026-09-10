"""Смета кредитов перед съёмкой.

Прежняя проверка считала «12 кредитов за клип» для всего подряд. На диалоге это
занижало вшестеро: сцена там стоит 72. Утром 17.08 задача 28 прошла проверку и
упала посреди работы — часть сцен была уже оплачена. Тесты держат сметы честными.
"""
from __future__ import annotations

import pytest

from app.config import settings
from app.integrations import media


class _Fake:
    """Подменяет обращение к Higgsfield: тест не должен ходить в сеть."""

    def __init__(self, credits: float) -> None:
        self.value = credits

    async def credits(self) -> float:
        return self.value


@pytest.fixture(autouse=True)
def _higgsfield(monkeypatch):
    monkeypatch.setattr(settings, "media_provider", "higgsfield")
    # Дожим баланса до автопополнения выключаем: он ТРАТИТ деньги, генерируя
    # кадры у живого провайдера. Здесь проверяется арифметика сметы, а не он.
    monkeypatch.setattr(settings, "credits_autofill_at", 0.0)


def test_estimate_matches_real_prices() -> None:
    """Сметы взяты из журнала списаний, а не из головы.

    История: 9 планов обошлись в 175.5 кредита, диалог: 49 секунд — в 441.
    """
    assert 9 * settings.story_credits_per_shot == pytest.approx(180, abs=10)
    assert 49 * settings.dialog_credits_per_second == pytest.approx(441, abs=10)


@pytest.mark.asyncio
async def test_enough_credits_is_silent(monkeypatch) -> None:
    monkeypatch.setattr(media, "higgsfield_mcp", _Fake(1000))
    assert await media.preflight(200, what="9 планов") == ""


@pytest.mark.asyncio
async def test_tight_balance_warns_before_start(monkeypatch) -> None:
    """Хватает впритык — предупреждаем ДО съёмки, а не после остановки."""
    monkeypatch.setattr(media, "higgsfield_mcp", _Fake(220))
    warning = await media.preflight(200, what="9 планов")
    assert "впритык" in warning


@pytest.mark.asyncio
async def test_shortage_says_how_much_to_add(monkeypatch) -> None:
    """В отказе должна быть сумма пополнения и обещание не терять отснятое."""
    monkeypatch.setattr(media, "higgsfield_mcp", _Fake(120))
    with pytest.raises(media.NoCreditsError) as exc:
        await media.preflight(441, what="8 сцен")
    text = str(exc.value)
    assert "321" in text                      # 441 − 120
    assert "отснятое сохранено" in text


@pytest.mark.asyncio
async def test_balance_unavailable_does_not_block(monkeypatch) -> None:
    """Не смогли спросить баланс — работу не останавливаем."""

    class _Broken:
        async def credits(self) -> float:
            raise RuntimeError("нет связи")

    monkeypatch.setattr(media, "higgsfield_mcp", _Broken())
    assert await media.preflight(10_000, what="что угодно") == ""


class _Spy:
    """Баланс и счётчик холостых кадров: preflight не должен их жечь."""

    def __init__(self, credits: float) -> None:
        self.value = credits
        self.frames = 0

    async def credits(self) -> float:
        return self.value

    async def image(self, *args, **kwargs) -> bytes:
        self.frames += 1
        return b""


@pytest.mark.asyncio
async def test_autofill_on_shortage_starts_right_away(monkeypatch) -> None:
    """Заказчик 10.09: не ждать нужной суммы, снимать — пополнение придёт по ходу.

    Задача 55 перед съёмкой 17 минут жгла холостые кадры со 141 до 99.
    """
    monkeypatch.setattr(settings, "credits_autofill_at", 100.0)
    spy = _Spy(141)
    monkeypatch.setattr(media, "higgsfield_mcp", spy)
    assert await media.preflight(300, what="15 планов") == ""
    assert spy.frames == 0


class _SpeakHF:
    """Первый говорящий план упирается в деньги, после пополнения проходит."""

    def __init__(self) -> None:
        self.calls = 0
        self.balance = 40.0

    async def animate_speaking(self, *args, **kwargs) -> bytes:
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("речь 12.0с на seedance_2_5: в ответе нет задания — "
                               "{'error': 'Out of credits on plus (monthly) plan'}")
        return b"clip"

    async def credits(self) -> float:
        self.balance += 600       # зачисление пришло
        return self.balance

    async def image(self, *args, **kwargs) -> bytes:
        return b""


@pytest.mark.asyncio
async def test_dialog_shot_waits_for_topup_and_retries(monkeypatch) -> None:
    """08.09 восьмой план диалога упал на «Out of credits» — теперь ждёт и повторяет."""
    monkeypatch.setattr(settings, "credits_autofill_at", 100.0)
    monkeypatch.setattr(media, "_POLL_SEC", 0.0)
    hf = _SpeakHF()
    monkeypatch.setattr(media, "higgsfield_mcp", hf)
    assert await media.animate_speaking(b"s", b"a", "p", duration=12) == b"clip"
    assert hf.calls == 2


@pytest.mark.asyncio
async def test_dialog_shot_other_errors_are_not_swallowed(monkeypatch) -> None:
    class _Broken:
        async def animate_speaking(self, *args, **kwargs) -> bytes:
            raise RuntimeError("модель не ответила")

    monkeypatch.setattr(media, "higgsfield_mcp", _Broken())
    with pytest.raises(RuntimeError, match="не ответила"):
        await media.animate_speaking(b"s", b"a", "p", duration=5)
