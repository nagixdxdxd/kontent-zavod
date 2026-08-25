"""Кто рисует кадр и оживляет его — одна точка выбора для всех конвейеров.

Провайдера два, и они взаимозаменяемы по смыслу, но не по деньгам:
  · `higgsfield` — те же `nano_banana_pro` и `kling2_6`, что в утверждённом
    эталоне, платятся ПОДПИСКОЙ (через MCP, device-токен на сервере);
  · `replicate` — те же по сути модели у другого поставщика, платятся
    поштучно (около девяти долларов за ролик).

Отказ основного провайдера не должен ронять сборку: при `media_fallback`
конвейер молча уходит на второго и громко пишет об этом в лог. Работа с
байтами, а не с ссылками, потому что у провайдеров разные хранилища.
"""
from __future__ import annotations

import asyncio
import time

import httpx
from loguru import logger

from app.config import settings
from app.integrations import higgsfield_mcp, replicate


async def _replicate_animate(
    still: bytes, prompt: str, *, duration: int, negative: str | None = None
) -> bytes:
    async with httpx.AsyncClient(timeout=180.0) as client:
        url = await replicate.upload(client, still, "still.png")
    return await replicate.animate(url, prompt, duration=duration, negative=negative)


async def _higgsfield_animate(
    still: bytes, prompt: str, *, duration: int, negative: str | None = None
) -> bytes:
    # Отдельного поля запретов у MCP нет, а для диалога они решают: без них
    # модель заводит обоих героев говорить и разворачивает лица в профиль.
    # Переносим запреты в само задание — единственный доступный способ их
    # передать.
    if negative:
        prompt = f"{prompt} Strictly avoid: {negative}."
    return await higgsfield_mcp.animate(still, prompt, duration=duration)


_PROVIDERS = {
    "higgsfield": (higgsfield_mcp.image, _higgsfield_animate),
    "replicate": (replicate.image, _replicate_animate),
}

# Потолок ОДИН НА ВЕСЬ ВОРКЕР, а не на задачу. Задачи идут параллельно: четыре
# человека × три плана = двенадцать одновременных генераций, а подписка
# разрешает шесть видео и восемь картинок. Без общего ограничителя упираются
# все разом и получают отказы вместо роликов.
_VIDEO = asyncio.Semaphore(settings.media_parallel_videos)
_IMAGE = asyncio.Semaphore(settings.media_parallel_images)


def _order() -> list[str]:
    first = settings.media_provider if settings.media_provider in _PROVIDERS else "replicate"
    if not settings.media_fallback:
        return [first]
    return [first] + [name for name in _PROVIDERS if name != first]


class NoCreditsError(RuntimeError):
    """Денег нет ни у одного провайдера — начинать сборку бессмысленно."""


# Кадр у нашего генератора стоит два кредита — по журналу списаний.
_NUDGE_FRAME_CREDITS = 2.0
_NUDGE_MAX_FRAMES = 15
_NUDGE_PROMPT = ("A plain dark wooden tabletop under a single warm lamp, nothing else "
                 "in frame, soft shadow, shallow depth of field")


async def _spend_down_to_autofill(have: float) -> float:
    """Дожать баланс до порога автопополнения и дождаться зачисления.

    Между «на съёмку не хватает» и «ещё не пора пополнять» есть щель, и задача в
    ней встаёт намертво. Задача #42 от 20.08: сто четыре кредита при нужных
    двухстах — снимать нельзя, автопополнение молчит, потому что срабатывает на
    сотне, а человек в боте ничего сделать не может.

    Выход прямой: дотратить остаток дешёвыми кадрами, пока не сработает
    автопополнение. Кадр стоит два кредита, щель — единицы, так что разблокировка
    заведомо дешевле одного плана.
    """
    target = settings.credits_autofill_at
    spent = 0
    while have > target and spent < _NUDGE_MAX_FRAMES:
        try:
            await image(_NUDGE_PROMPT, aspect="16:9")
        except Exception as exc:  # noqa: BLE001 — не вышло, отказываем как обычно
            logger.warning("media: не вышло дожать баланс — {}", str(exc)[:120])
            break
        spent += 1
        try:
            have = await higgsfield_mcp.credits()
        except Exception:  # noqa: BLE001
            break
        logger.info("media: дожимаю баланс до автопополнения, осталось {:.0f}", have)

    if not spent:
        return have

    # Зачисление приходит не мгновенно — ждём его, иначе откажем зря.
    deadline = time.monotonic() + settings.credits_autofill_wait_sec
    while time.monotonic() < deadline:
        await asyncio.sleep(10)
        try:
            now = await higgsfield_mcp.credits()
        except Exception:  # noqa: BLE001
            continue
        if now > have + _NUDGE_FRAME_CREDITS:
            logger.info("media: автопополнение пришло, кредитов {:.0f}", now)
            return now
    logger.warning("media: автопополнение не пришло за {} с",
                   settings.credits_autofill_wait_sec)
    return have


def _worth_nudging(have: float, need: float) -> bool:
    """Стоит ли дожимать баланс: не хватает, но до порога пополнения рукой подать."""
    if have >= need or not settings.credits_autofill_at:
        return False
    gap = have - settings.credits_autofill_at
    return 0 < gap <= settings.credits_autofill_nudge_gap


async def preflight(need_credits: float, *, what: str = "съёмку") -> str:
    """Проверка денег ДО начала съёмки. Возвращает предупреждение или пустую строку.

    Считать надо в КРЕДИТАХ, а не в клипах: клипы стоят по-разному. Прежняя
    оценка «12 за клип» на диалоге ошибалась вшестеро — сцена там стоит 72, — и
    задача 28 упала посреди работы, хотя проверка её пропустила.

    Нехватка — не отказ от работы, а сообщение с точной суммой: сколько есть,
    сколько нужно и сколько добавить. Отснятое остаётся на диске, и после
    пополнения задача продолжается с места остановки.
    """
    if settings.media_provider != "higgsfield":
        return ""
    try:
        have = await higgsfield_mcp.credits()
    except Exception as exc:  # noqa: BLE001 — не смогли спросить, не мешаем работать
        logger.warning("media: баланс не спросить — {}", str(exc)[:120])
        return ""

    logger.info("media: кредитов {:.0f}, на {} нужно ~{:.0f}", have, what, need_credits)

    if _worth_nudging(have, need_credits):
        have = await _spend_down_to_autofill(have)
        logger.info("media: после дожима кредитов {:.0f}", have)

    if have < need_credits:
        raise NoCreditsError(
            f"не хватает кредитов на {what}: есть {have:.0f}, нужно около "
            f"{need_credits:.0f}. Пополните счёт на {need_credits - have:.0f} и "
            f"запустите задачу заново — отснятое сохранено, доснимем с того места"
        )
    # Хватает, но впритык: предупреждаем заранее, а не после остановки.
    if have - need_credits < need_credits * 0.25:
        return (f"⚠️ Кредитов хватит впритык: есть {have:.0f}, на {what} уйдёт "
                f"около {need_credits:.0f}. Стоит пополнить счёт.")
    return ""


async def image(
    prompt: str, *, aspect: str = "16:9", refs: list[bytes] | None = None
) -> bytes:
    last: Exception | None = None
    for name in _order():
        try:
            async with _IMAGE:
                return await _PROVIDERS[name][0](prompt, aspect=aspect, refs=refs)
        except Exception as exc:  # noqa: BLE001 — падение провайдера не должно ронять ролик
            last = exc
            logger.warning("media: кадр у {} не вышел — {}", name, str(exc)[:160])
    raise RuntimeError(f"кадр не получен ни у одного провайдера: {last}")


async def animate(
    still: bytes, prompt: str, *, duration: int = 10, negative: str | None = None
) -> bytes:
    last: Exception | None = None
    for name in _order():
        try:
            async with _VIDEO:
                return await _PROVIDERS[name][1](
                    still, prompt, duration=duration, negative=negative,
                )
        except Exception as exc:  # noqa: BLE001
            last = exc
            logger.warning("media: оживление у {} не вышло — {}", name, str(exc)[:160])
    raise RuntimeError(f"оживление не получено ни у одного провайдера: {last}")
