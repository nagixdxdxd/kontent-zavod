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
