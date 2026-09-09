"""Дожим баланса до автопополнения.

Задача #42 от 20.08 встала в щели: сто четыре кредита при нужных двухстах.
Снимать нельзя, а автопополнение, как мы думали, срабатывает на сотне — и потому
молчит. Логику дожима написали: дотратить остаток дешёвыми кадрами и подождать
зачисления.

Проверка на живом счёте в тот же день показала, что предпосылка неверна: в
журнале списаний все пополнения оказались разовыми «Credit Package», купленными
руками, — Auto-Refill в кабинете был выключен. Четыре кредита сгорели впустую.
Поэтому в коде порог нулевой, а включается он через CREDITS_AUTOFILL_AT в .env,
когда Auto-Refill настроен в кабинете (Manage Account → Subscription → Credits
auto-refill). По докам Higgsfield порог срабатывания у подписок — 500.

26.08 логика расширена: дожим покрывает и отказ посреди съёмки (повтор генерации
после зачисления), и случай «баланс уже ниже порога» (ждём зачисление, ничего не
сжигая). Тесты держат арифметику решения.
"""

from __future__ import annotations

import pytest

from app.config import settings
from app.integrations import media
from app.integrations.media import _worth_nudging


@pytest.fixture
def _autofill_on(monkeypatch):
    """Как если бы автопополнение было настроено на сотне."""
    monkeypatch.setattr(settings, "credits_autofill_at", 100.0)
    monkeypatch.setattr(settings, "credits_autofill_nudge_gap", 25.0)


class _FakeHF:
    """Подменяет Higgsfield MCP: тест не должен ходить в сеть.

    `top_up_after_polls` — после скольких опросов баланса приходит
    автопополнение (+600 к текущему остатку). None — пополнения нет вовсе.
    """

    def __init__(self, balance: float, *, top_up_after_polls: int | None = None) -> None:
        self.balance = balance
        self.frames = 0
        self.polls = 0
        self.top_up_after_polls = top_up_after_polls

    async def credits(self) -> float:
        self.polls += 1
        if self.top_up_after_polls is not None and self.polls > self.top_up_after_polls:
            return self.balance + 600
        return self.balance

    async def image(self, *args, **kwargs) -> bytes:
        self.frames += 1
        self.balance -= 2
        return b"frame"


def test_disabled_by_default() -> None:
    """В коде дожим выключен: без Auto-Refill в кабинете он жжёт кредиты зря.

    В .env порог уже выставлен, поэтому смотрим на дефолт поля, а не на живое
    значение настроек.
    """
    assert type(settings).model_fields["credits_autofill_at"].default == 0.0


def test_the_stuck_case_is_nudged(_autofill_on) -> None:
    """Ровно случай задачи #42 — при включённом автопополнении."""
    assert _worth_nudging(have=104, need=200) is True


def test_enough_money_is_left_alone(_autofill_on) -> None:
    assert _worth_nudging(have=500, need=200) is False


def test_far_from_the_threshold_we_do_not_burn_credits(_autofill_on) -> None:
    """Сжигать три сотни ради пополнения — безумие: отказываем честно."""
    assert _worth_nudging(have=400, need=900) is False


def test_below_the_threshold_nothing_to_burn(_autofill_on) -> None:
    """Ниже порога дожимать нечего — пополнение уже обязано идти, просто ждём."""
    assert _worth_nudging(have=90, need=200) is False


def test_gap_boundary_is_respected(_autofill_on) -> None:
    edge = settings.credits_autofill_at + settings.credits_autofill_nudge_gap
    assert _worth_nudging(have=edge, need=edge + 1) is True
    assert _worth_nudging(have=edge + 1, need=edge + 2) is False


@pytest.mark.asyncio
async def test_burn_stops_when_frames_fail(monkeypatch, _autofill_on) -> None:
    """Генератор не отвечает — не крутимся в цикле, а отдаём баланс как есть."""

    async def _broken(*args, **kwargs):
        raise RuntimeError("провайдер молчит")

    fake = _FakeHF(104.0)
    monkeypatch.setattr(media.higgsfield_mcp, "image", _broken)
    monkeypatch.setattr(media.higgsfield_mcp, "credits", fake.credits)
    assert await media._burn_to_threshold(104.0) == 104.0


@pytest.mark.asyncio
async def test_recover_returns_none_when_disabled(monkeypatch) -> None:
    """Порог нулевой — ничего не жжём и не ждём, сразу честный отказ."""
    monkeypatch.setattr(settings, "credits_autofill_at", 0.0)
    fake = _FakeHF(50.0)
    monkeypatch.setattr(media.higgsfield_mcp, "credits", fake.credits)
    monkeypatch.setattr(media.higgsfield_mcp, "image", fake.image)
    assert await media.recover_credits(min_need=200.0) is None
    assert fake.frames == 0


@pytest.mark.asyncio
async def test_recover_burns_down_and_waits_for_topup(monkeypatch, _autofill_on) -> None:
    """Случай #42: 104 при нужных 200 — три кадра, чтобы уйти НИЖЕ сотни, затем зачисление.

    Пополнение срабатывает, когда баланс опускается ниже порога (заказчик 09.09:
    «съесть кредиты до автопополнения, то есть до 100»), ровно на сотне
    останавливаться нельзя.
    """
    monkeypatch.setattr(media, "_POLL_SEC", 0.0)
    fake = _FakeHF(104.0, top_up_after_polls=3)
    monkeypatch.setattr(media.higgsfield_mcp, "credits", fake.credits)
    monkeypatch.setattr(media.higgsfield_mcp, "image", fake.image)
    assert await media.recover_credits(min_need=200.0) == 698.0
    assert fake.frames == 3  # 104 → 102 → 100 → 98: порог пройден


@pytest.mark.asyncio
async def test_recover_stops_burning_when_topup_arrives_mid_burn(monkeypatch, _autofill_on) -> None:
    """Пополнение пришло посреди дожима — дальше жечь незачем."""
    monkeypatch.setattr(media, "_POLL_SEC", 0.0)
    fake = _FakeHF(104.0, top_up_after_polls=1)
    monkeypatch.setattr(media.higgsfield_mcp, "credits", fake.credits)
    monkeypatch.setattr(media.higgsfield_mcp, "image", fake.image)
    # Один кадр сожжен (104 → 102), на опросе баланс уже 702 — стоп.
    assert await media.recover_credits(min_need=200.0) == 702.0
    assert fake.frames == 1


@pytest.mark.asyncio
async def test_recover_below_threshold_just_waits(monkeypatch, _autofill_on) -> None:
    """Баланс уже ниже порога — пополнение в пути, ждём его, не сжигая ничего."""
    monkeypatch.setattr(media, "_POLL_SEC", 0.0)
    fake = _FakeHF(90.0, top_up_after_polls=2)
    monkeypatch.setattr(media.higgsfield_mcp, "credits", fake.credits)
    monkeypatch.setattr(media.higgsfield_mcp, "image", fake.image)
    assert await media.recover_credits(min_need=200.0) == 690.0
    assert fake.frames == 0


@pytest.mark.asyncio
async def test_recover_far_from_threshold_refuses(monkeypatch, _autofill_on) -> None:
    """До порога триста кредитов — жечь их ради пополнения безумие."""
    fake = _FakeHF(400.0)
    monkeypatch.setattr(media.higgsfield_mcp, "credits", fake.credits)
    monkeypatch.setattr(media.higgsfield_mcp, "image", fake.image)
    assert await media.recover_credits(min_need=900.0) is None
    assert fake.frames == 0


@pytest.mark.asyncio
async def test_recover_no_topup_came(monkeypatch, _autofill_on) -> None:
    """Auto-Refill не сработал (слетела карта и т.п.) — честный None, а не вечное ожидание."""
    monkeypatch.setattr(media, "_POLL_SEC", 0.0)
    monkeypatch.setattr(settings, "credits_autofill_wait_sec", 0)
    fake = _FakeHF(90.0)  # пополнения нет
    monkeypatch.setattr(media.higgsfield_mcp, "credits", fake.credits)
    monkeypatch.setattr(media.higgsfield_mcp, "image", fake.image)
    assert await media.recover_credits(min_need=200.0) is None


@pytest.mark.asyncio
async def test_image_retries_after_autofill(monkeypatch) -> None:
    """Отказ по деньгам посреди съёмки: ждём пополнение и повторяем кадр."""
    monkeypatch.setattr(settings, "media_provider", "higgsfield")
    monkeypatch.setattr(settings, "media_fallback", False)
    calls = {"n": 0}

    async def _flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("insufficient credits")
        return b"frame"

    async def _recovered(*, min_need: float = 1.0) -> float:
        return 700.0

    monkeypatch.setitem(media._PROVIDERS, "higgsfield", (_flaky, None))
    monkeypatch.setattr(media.higgsfield_mcp, "image", _flaky)
    monkeypatch.setattr(media, "recover_credits", _recovered)
    assert await media.image("prompt") == b"frame"
    assert calls["n"] == 2


@pytest.mark.asyncio
async def test_image_other_failure_does_not_burn(monkeypatch) -> None:
    """Обычный сбой провайдера — не повод трогать баланс."""
    monkeypatch.setattr(settings, "media_provider", "higgsfield")
    monkeypatch.setattr(settings, "media_fallback", False)
    called = {"recover": False}

    async def _overloaded(*args, **kwargs):
        raise RuntimeError("provider overloaded")

    async def _recover(*, min_need: float = 1.0):
        called["recover"] = True
        return 700.0

    monkeypatch.setitem(media._PROVIDERS, "higgsfield", (_overloaded, None))
    monkeypatch.setattr(media, "recover_credits", _recover)
    with pytest.raises(RuntimeError, match="кадр не получен"):
        await media.image("prompt")
    assert called["recover"] is False
