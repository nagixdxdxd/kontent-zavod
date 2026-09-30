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
_NUDGE_MAX_FRAMES = 30
_NUDGE_PROMPT = (
    "A plain dark wooden tabletop under a single warm lamp, nothing else "
    "in frame, soft shadow, shallow depth of field"
)
# Опрос баланса в ожидании автопополнения. Вынесено в константу, чтобы тесты
# крутили ожидание без реальных десяти секунд.
_POLL_SEC = 10.0

# Дожим и ожидание — одно на весь воркер: параллельные задачи не должны жечь
# кадры вдвойне, достаточно одного дожима на всех. Пока первая задача ждёт
# зачисления, вторая увидит уже пополненный баланс и пойдёт снимать.
_CREDITS_LOCK = asyncio.Lock()

# Так выглядит отказ провайдера по деньгам. Кода у MCP-ошибок нет — ловим по
# словам из текста отказа.
_NO_CREDITS_MARKS = (
    # Так Higgsfield отказал 08.09 на плане диалога: «Out of credits on plus
    # (monthly) plan», причём «auto_refill» из хвоста ответа мог и не попасть
    # в обрезанный текст ошибки.
    "out of credits",
    "insufficient",
    "not enough",
    "low balance",
    "top up",
    "top-up",
    "refill",
    "недостаточно",
    "не хватает",
    "пополн",
)


def _looks_like_no_credits(exc: Exception) -> bool:
    text = str(exc).lower()
    return ("credit" in text or "кредит" in text) and any(m in text for m in _NO_CREDITS_MARKS)


async def _burn_to_threshold(have: float) -> float:
    """Дотратить остаток дешёвыми кадрами до порога автопополнения.

    Между «на съёмку не хватает» и «ещё не пора пополнять» есть щель, и задача в
    ней встаёт намертво. Задача #42 от 20.08: сто четыре кредита при нужных
    двухстах — снимать нельзя, автопополнение молчит, а человек в боте ничего
    сделать не может. Дожим дешёвыми кадрами (два кредита за кадр) разблокирует
    задачу заведомо дешевле одного плана.

    Кадры заказываем напрямую у Higgsfield, а не через `media.image`: публичная
    обёртка при отказе уходит на запасного провайдера, и дожим сжёг бы деньги
    там, не приблизив порог ни на копейку.
    """
    target = settings.credits_autofill_at
    start = have
    spent = 0
    # Пополнение срабатывает, когда баланс опускается НИЖЕ порога, поэтому
    # ровно на пороге останавливаться нельзя.
    while have >= target and spent < _NUDGE_MAX_FRAMES:
        try:
            await higgsfield_mcp.image(_NUDGE_PROMPT, aspect="16:9")
        except Exception as exc:  # noqa: BLE001 — не вышло, отказываем как обычно
            logger.warning("media: не вышло дожать баланс — {}", str(exc)[:120])
            break
        spent += 1
        try:
            have = await higgsfield_mcp.credits()
        except Exception:  # noqa: BLE001
            break
        if have > start:
            # Баланс ВЫРОС посреди дожима — пополнение уже пришло, жечь дальше
            # незачем.
            logger.info("media: пополнение пришло посреди дожима, кредитов {:.0f}", have)
            break
        logger.info("media: дожимаю баланс до автопополнения, осталось {:.0f}", have)
    return have


async def _wait_autofill(have: float) -> float | None:
    """Ждём зачисления автопополнения. Вырос баланс — возвращаем его, иначе None."""
    deadline = time.monotonic() + settings.credits_autofill_wait_sec
    while True:
        try:
            now = await higgsfield_mcp.credits()
        except Exception:  # noqa: BLE001
            now = None
        if now is not None and now > have + _NUDGE_FRAME_CREDITS:
            logger.info("media: автопополнение пришло, кредитов {:.0f}", now)
            return now
        if time.monotonic() >= deadline:
            logger.warning(
                "media: автопополнение не пришло за {} с", settings.credits_autofill_wait_sec
            )
            return None
        await asyncio.sleep(_POLL_SEC)


async def recover_credits(*, min_need: float = 1.0) -> float | None:
    """Разблокировка вставшего по деньгам задания: дожим до порога + ожидание.

    Возвращает новый баланс, если деньги на счёте есть (пришло автопополнение
    или хватило своего), иначе None. Выключено при `credits_autofill_at=0`:
    проверка 20.08 на живом счёте показала, что без включённого в кабинете
    Auto-Refill дожим просто жжёт кредиты впустую.

    Три зоны баланса ниже нужной суммы:
      · выше порога, рядом с ним — дожигаем кадрами до порога и ждём;
      · ниже порога — пополнение уже обязано идти, просто ждём (жечь нечего);
      · далеко выше порога — сжигать сотни кредитов безумие, честный отказ.
    """
    if not settings.credits_autofill_at:
        return None
    async with _CREDITS_LOCK:
        have = await higgsfield_mcp.credits()
        # Пока ждали общий замок, соседняя задача могла уже дождаться пополнения.
        if have >= min_need:
            return have
        if have > settings.credits_autofill_at:
            # Сюда попадаем только при have < min_need, так что проверка
            # сводится к «до порога рукой подать».
            if not _worth_nudging(have, min_need):
                return None
            before = have
            have = await _burn_to_threshold(have)
            if have > before:
                return have  # пополнение пришло прямо посреди дожима
            if have > settings.credits_autofill_at:
                return None  # генератор молчит, дожать не вышло
        return await _wait_autofill(have)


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

    С включённым автопополнением нехватка — вообще не повод ждать: снимаем
    сразу. Съёмка сама опускает баланс ниже порога, пополнение срабатывает по
    ходу, а план, которому не хватило, ждёт зачисления и повторяется
    (`image`, `animate`, `animate_speaking`). Заказчик 10.09: «бот не даёт
    создавать, пока не будет нужного количества». Раньше здесь стоял дожим
    холостыми кадрами до порога — 21 кадр и 17 минут простоя на задаче 55.

    Без автопополнения — отказ с точной суммой: сколько есть, сколько нужно и
    сколько добавить. Отснятое остаётся на диске, и после пополнения задача
    продолжается с места остановки.
    """
    if settings.media_provider != "higgsfield":
        return ""
    try:
        have = await higgsfield_mcp.credits()
    except Exception as exc:  # noqa: BLE001 — не смогли спросить, не мешаем работать
        logger.warning("media: баланс не спросить — {}", str(exc)[:120])
        return ""

    logger.info("media: кредитов {:.0f}, на {} нужно ~{:.0f}", have, what, need_credits)

    if settings.credits_autofill_at:
        if have < need_credits:
            logger.info("media: кредитов меньше сметы — снимаю, автопополнение "
                        "придёт по ходу, когда баланс опустится ниже {:.0f}",
                        settings.credits_autofill_at)
        return ""

    if have < need_credits:
        raise NoCreditsError(
            f"не хватает кредитов на {what}: есть {have:.0f}, нужно около "
            f"{need_credits:.0f}. Пополните счёт на {need_credits - have:.0f} и "
            f"запустите задачу заново — отснятое сохранено, доснимем с того места"
        )
    # Хватает, но впритык: предупреждаем заранее, а не после остановки.
    if have - need_credits < need_credits * 0.25:
        return (
            f"⚠️ Кредитов хватит впритык: есть {have:.0f}, на {what} уйдёт "
            f"около {need_credits:.0f}. Стоит пополнить счёт."
        )
    return ""


# Сколько раз повторить у ОДНОГО провайдера, прежде чем уйти к следующему (или
# сдаться, если запасного нет). 30.09: Higgsfield разово ответил «unknown model
# "nano_banana_pro"» — модель при этом жива, проверено прямым вызовом; сбой был
# транзиентный. Замены провайдера не было (Replicate пуст), и задача упала
# целиком, потеряв половину снятого ролика. Одна картинка стоит 2 кредита,
# оживлённый план — 20, поэтому повтор несравнимо дешевле потери прогона.
_SAME_PROVIDER_TRIES = 3


async def image(prompt: str, *, aspect: str = "16:9", refs: list[bytes] | None = None) -> bytes:
    last: Exception | None = None
    for name in _order():
        for attempt in range(1, _SAME_PROVIDER_TRIES + 1):
            try:
                async with _IMAGE:
                    return await _PROVIDERS[name][0](prompt, aspect=aspect, refs=refs)
            except Exception as exc:  # noqa: BLE001 — падение провайдера не должно ронять ролик
                last = exc
                logger.warning("media: кадр у {} не вышел ({}/{}) — {}",
                               name, attempt, _SAME_PROVIDER_TRIES, str(exc)[:160])
                if not _looks_like_no_credits(exc):
                    # Транзиентный сбой: повторяем у того же провайдера.
                    if attempt < _SAME_PROVIDER_TRIES:
                        await asyncio.sleep(2.0 * attempt)
                        continue
                    break
                if name != "higgsfield":
                    break
                # Деньги кончились посреди съёмки: preflight считал смету на
                # старте, но параллельные задачи едят тот же счёт. Дожимаем до
                # автопополнения и повторяем, а не роняем полусобранный ролик.
                recovered = await recover_credits(min_need=_NUDGE_FRAME_CREDITS)
                if recovered is None:
                    break
                try:
                    async with _IMAGE:
                        return await higgsfield_mcp.image(prompt, aspect=aspect, refs=refs)
                except Exception as retry_exc:  # noqa: BLE001
                    last = retry_exc
                    logger.warning("media: кадр после автопополнения не вышел — {}",
                                   str(retry_exc)[:160])
                    break
    raise RuntimeError(f"кадр не получен ни у одного провайдера: {last}")


async def animate(
    still: bytes, prompt: str, *, duration: int = 10, negative: str | None = None
) -> bytes:
    last: Exception | None = None
    for name in _order():
        try:
            async with _VIDEO:
                return await _PROVIDERS[name][1](
                    still,
                    prompt,
                    duration=duration,
                    negative=negative,
                )
        except Exception as exc:  # noqa: BLE001
            last = exc
            logger.warning("media: оживление у {} не вышло — {}", name, str(exc)[:160])
            if name == "higgsfield" and _looks_like_no_credits(exc):
                recovered = await recover_credits(min_need=settings.story_credits_per_shot)
                if recovered is not None:
                    try:
                        async with _VIDEO:
                            return await higgsfield_mcp.animate(
                                still,
                                prompt,
                                duration=duration,
                            )
                    except Exception as retry_exc:  # noqa: BLE001
                        last = retry_exc
                        logger.warning(
                            "media: оживление после автопополнения не вышло — {}",
                            str(retry_exc)[:160],
                        )
    raise RuntimeError(f"оживление не получено ни у одного провайдера: {last}")


async def animate_speaking(still: bytes, audio: bytes, prompt: str, *,
                           duration: float) -> bytes:
    """Говорящий план диалога с тем же ожиданием автопополнения, что у кадров.

    Диалог звал Higgsfield напрямую, мимо `animate`, и отказ по деньгам ронял
    задачу на последнем плане (08.09: семь планов из восьми сняты, восьмой —
    «Out of credits»). Запасного провайдера здесь нет: говорить нашим голосом
    умеет только Higgsfield.
    """
    try:
        return await higgsfield_mcp.animate_speaking(still, audio, prompt, duration=duration)
    except Exception as exc:  # noqa: BLE001
        if not _looks_like_no_credits(exc):
            raise
        logger.warning("media: говорящему плану не хватило кредитов — жду пополнения")
        need = max(1, round(duration)) * settings.dialog_credits_per_second
        if await recover_credits(min_need=need) is None:
            raise
        return await higgsfield_mcp.animate_speaking(still, audio, prompt, duration=duration)
