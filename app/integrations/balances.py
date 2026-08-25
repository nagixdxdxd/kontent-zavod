"""Остатки на всех трёх счетах в одном месте.

Заказчик на созвоне: «первым делом сделайте счётчик на боте, чтобы он показывал
все остатки, и на сервере они должны отображаться в одном месте». Раньше это
жило по трём разным кабинетам, и деньги кончались посреди сборки незаметно.

Три сервиса и за что платим:
  · OpenRouter — сценарист, копейки на задачу;
  · Higgsfield — кадры и оживление, подписка в кредитах;
  · Replicate — липсинк в формате «диалог», поштучно в долларах.

У Replicate публичного метода «сколько денег» нет: проверяем только, что ключ
живой, а сумму смотреть в кабинете. Врать «всё хорошо» тут нельзя — из-за
такого молчания сборка и вставала посреди работы.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass

import httpx
from loguru import logger

from app.config import settings

REPLICATE_BILLING = "https://replicate.com/account/billing"
HIGGSFIELD_BILLING = "https://higgsfield.ai/mcp-credits"
OPENROUTER_BILLING = "https://openrouter.ai/settings/credits"


@dataclass(slots=True)
class Balance:
    name: str
    value: str          # человекочитаемый остаток
    detail: str         # на что хватит или что делать
    ok: bool            # хватает на работу
    link: str
    extra: str = ""     # статистика по ключу: расход, срок, что известно


async def _openrouter() -> Balance:
    if not settings.openrouter_api_key:
        return Balance("Сценарист (OpenRouter)", "ключ не задан", "нужен для сценариев",
                       False, OPENROUTER_BILLING)
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.get("https://openrouter.ai/api/v1/credits",
                        headers={"Authorization": f"Bearer {settings.openrouter_api_key}"})
    d = r.json().get("data", {})
    total = float(d.get("total_credits", 0))
    used = float(d.get("total_usage", 0))
    left = total - used
    # Сценарий на ролик обходится примерно в пять центов.
    return Balance("Сценарист (OpenRouter)", f"${left:.2f}",
                   f"хватит примерно на {int(left / 0.05)} сценариев",
                   left > 0.5, OPENROUTER_BILLING,
                   f"пополнено ${total:.2f} · израсходовано ${used:.2f}")


async def _higgsfield() -> Balance:
    from app.integrations.higgsfield_mcp import credits

    have = await credits()
    per_video = settings.higgsfield_clip_credits * 9      # ролик среднего размера
    return Balance("Кадры и видео (Higgsfield)", f"{have:.0f} кредитов",
                   f"хватит примерно на {int(have // per_video)} роликов",
                   have >= per_video, HIGGSFIELD_BILLING,
                   f"ролик среднего размера — около {per_video} кредитов")


async def _no_money_since() -> str:
    """Когда Replicate последний раз отказал по деньгам (отметку ставит воркер)."""
    import time

    import redis.asyncio as redis_async

    from app.integrations.replicate import NO_MONEY_KEY

    try:
        r = redis_async.from_url(settings.redis_url)
        try:
            raw = await r.get(NO_MONEY_KEY)
        finally:
            await r.aclose()
    except Exception:  # noqa: BLE001
        return ""
    if not raw:
        return ""
    mins = int((time.time() - int(raw)) // 60)
    return f"{mins} мин назад" if mins < 60 else f"{mins // 60} ч назад"


async def _replicate() -> Balance:
    if not settings.replicate_api_token:
        return Balance("Липсинк (Replicate)", "ключ не задан", "нужен для формата «диалог»",
                       False, REPLICATE_BILLING)
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.get("https://api.replicate.com/v1/account",
                        headers={"Authorization": f"Bearer {settings.replicate_api_token}"})
    if r.status_code >= 400:
        return Balance("Липсинк (Replicate)", "ключ не принят", "проверьте токен",
                       False, REPLICATE_BILLING)

    # Сумму они по API не отдают, но отказ по деньгам виден по последним
    # генерациям — на это и опираемся, иначе «ключ жив» вводит в заблуждение.
    when = await _no_money_since()
    if when:
        return Balance("Липсинк (Replicate)", "деньги кончились",
                       f"отказ по оплате {when}, нужно пополнить", False, REPLICATE_BILLING)
    return Balance("Липсинк (Replicate)", "ключ работает без сбоев",
                   "сумму сервис не отдаёт, смотреть в кабинете", True, REPLICATE_BILLING,
                   "липсинк одной сцены — около $0.4, отказов по оплате не было")


async def all_balances() -> list[Balance]:
    """Все три счёта разом. Упавший запрос не мешает показать остальные."""
    async def safe(coro, name: str, link: str) -> Balance:
        try:
            return await coro
        except Exception as exc:  # noqa: BLE001
            logger.warning("balances: {} не ответил — {}", name, str(exc)[:120])
            return Balance(name, "не отвечает", str(exc)[:60], False, link)

    return list(await asyncio.gather(
        safe(_openrouter(), "Сценарист (OpenRouter)", OPENROUTER_BILLING),
        safe(_higgsfield(), "Кадры и видео (Higgsfield)", HIGGSFIELD_BILLING),
        safe(_replicate(), "Липсинк (Replicate)", REPLICATE_BILLING),
    ))
