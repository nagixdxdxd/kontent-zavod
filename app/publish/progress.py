"""Трансляция хода работы автору задачи в личку.

Заказчик сформулировал прямо: на сервер сотрудники не заходят, поэтому всё
важное должен говорить бот. Раньше после отправки задачи бот молчал до самого
конца — человек не понимал, работает ли что-то вообще.

Сообщения шлёт процесс бота: у воркера нет доступа к Telegram. Связь между
ними — та же схема, что и у публикации: воркер кладёт строку в редис, бот её
забирает и отправляет.
"""
from __future__ import annotations

import asyncio
import json
import time

import redis.asyncio as redis_async
from aiogram import Bot
from loguru import logger

from app.config import settings
from app.db.models import Task, User
from app.db.session import get_session

PROGRESS_CHANNEL = "kz:progress"


async def ask_script(task_id: int, text: str) -> None:
    """Показать сценарий автору и ждать решения — с кнопками под сообщением."""
    await _publish({"task_id": task_id, "text": text, "kind": "script"})


async def send_render(task_id: int, caption: str) -> None:
    """Отправить автору сам ролик, а не сообщение о нём.

    Заказчица 19.08 получила по задаче #37 строчку «✅ Ролик готов — 108 секунд,
    лежит в архиве» и спросила, где ролик. Файл действительно лежал в хранилище:
    отправка была только в группу (выключена) и по команде `/archive`.
    """
    await _publish({"task_id": task_id, "text": caption, "kind": "video"})


async def notify(task_id: int, text: str) -> None:
    """Сообщить автору задачи, что происходит. Ошибка здесь не должна ронять сборку."""
    await _publish({"task_id": task_id, "text": text})
    await _remember(task_id, text)


NOTE_KEY = "kz:task_note:{}"
LOG_KEY = "kz:task_log:{}"
NOTE_TTL = 86400
LOG_TTL = 7 * 86400
LOG_MAX = 60


async def _remember(task_id: int, text: str) -> None:
    """Последняя строка задачи и вся её история — их показывает панель.

    Заказчик на созвоне: «в работе: 1» ни о чём не говорит, нужно видеть, что
    именно сейчас делается; а по клику — что уже сделано и когда. Через редис,
    а не через базу: это лента хода работы, она живёт неделю и в отчётности не
    участвует.
    """
    try:
        r = redis_async.from_url(settings.redis_url)
        try:
            await r.set(NOTE_KEY.format(task_id), text, ex=NOTE_TTL)
            key = LOG_KEY.format(task_id)
            await r.rpush(key, json.dumps({"t": int(time.time()), "text": text}))
            await r.ltrim(key, -LOG_MAX, -1)
            await r.expire(key, LOG_TTL)
        finally:
            await r.aclose()
    except Exception as exc:  # noqa: BLE001
        logger.warning("progress: заметка не сохранилась — {}", str(exc)[:120])


async def task_log(task_id: int) -> list[dict]:
    """Хронология работы по задаче: что и когда бот сделал."""
    try:
        r = redis_async.from_url(settings.redis_url)
        try:
            raw = await r.lrange(LOG_KEY.format(task_id), 0, -1)
        finally:
            await r.aclose()
    except Exception as exc:  # noqa: BLE001
        logger.warning("progress: история не прочиталась — {}", str(exc)[:120])
        return []
    out = []
    for item in raw:
        try:
            out.append(json.loads(item))
        except (ValueError, TypeError):
            continue
    return out


async def last_notes(task_ids: list[int]) -> dict[int, str]:
    """Последние строки по задачам — для панели."""
    if not task_ids:
        return {}
    try:
        r = redis_async.from_url(settings.redis_url)
        try:
            values = await r.mget([NOTE_KEY.format(i) for i in task_ids])
        finally:
            await r.aclose()
    except Exception as exc:  # noqa: BLE001
        logger.warning("progress: заметки не прочитались — {}", str(exc)[:120])
        return {}
    out: dict[int, str] = {}
    for task_id, raw in zip(task_ids, values, strict=False):
        if raw:
            out[task_id] = raw.decode() if isinstance(raw, bytes) else str(raw)
    return out


async def _publish(payload: dict) -> None:
    # Ручной прогон через scripts/gen.py идёт без задачи: слать некому, а
    # слушатель в боте падал на int(None) на каждом таком сообщении.
    if payload.get("task_id") is None:
        return
    try:
        r = redis_async.from_url(settings.redis_url)
        try:
            await r.publish(PROGRESS_CHANNEL, json.dumps(payload))
        finally:
            await r.aclose()
    except Exception as exc:  # noqa: BLE001 — трансляция не важнее самой работы
        logger.warning("progress: не отправилось «{}» — {}",
                       str(payload.get("text"))[:40], str(exc)[:120])


async def _send(bot: Bot, task_id: int, text: str, kind: str = "") -> None:
    async with get_session() as session:
        task = await session.get(Task, task_id)
        if task is None:
            return
        author = await session.get(User, task.created_by_user_id)
        chat_id = author.tg_id if author else 0
        title = task.title
    if not chat_id:      # задача заведена скриптом, живого адресата нет
        return
    if kind == "video":
        await _send_video(bot, chat_id, task_id, text)
        return
    if kind == "script":
        from app.bot.keyboards import script_keyboard

        await bot.send_message(
            chat_id,
            f"📄 <b>#{task_id}</b> · {title[:48]}\n\n{text}",
            parse_mode="HTML", reply_markup=script_keyboard(task_id),
        )
        return
    await bot.send_message(
        chat_id,
        f"⚙️ <b>#{task_id}</b> · {title[:48]}\n{text}",
        parse_mode="HTML",
    )


async def _send_video(bot: Bot, chat_id: int, task_id: int, caption: str) -> None:
    """Достать подготовленную копию из хранилища и отправить файлом."""
    from aiogram.types import BufferedInputFile

    from app.publish.deliver import PART_KEY, PARTS_KEY, SEND_KEY
    from app.publish.telegram_channel import video_meta, video_thumb
    from app.storage.s3 import storage

    def _get(key: str) -> bytes:
        return storage.get(settings.s3_bucket_renders, key)

    try:
        # Длинный ролик лежит частями (см. deliver.prepare): так каждая часть
        # держит битрейт, при котором 1080p не расплывается.
        try:
            parts = int(json.loads(await asyncio.to_thread(
                _get, PARTS_KEY.format(task_id)))["parts"])
        except Exception:  # noqa: BLE001 — манифеста нет, значит ролик одним файлом
            parts = 1
        keys = ([PART_KEY.format(task_id, n) for n in range(1, parts + 1)]
                if parts > 1 else [SEND_KEY.format(task_id)])
        files = [await asyncio.to_thread(_get, k) for k in keys]
    except Exception as exc:  # noqa: BLE001 — копии нет, ролик остаётся в архиве
        logger.warning("progress: копия задачи {} не достаётся — {}", task_id, str(exc)[:120])
        await bot.send_message(
            chat_id,
            f"⚙️ <b>#{task_id}</b>\nРолик готов, но файл великоват для личных сообщений. "
            f"Заберите частями: <code>/archive {task_id}</code>",
            parse_mode="HTML")
        return

    for n, data in enumerate(files, start=1):
        width, height, duration = await asyncio.to_thread(video_meta, data)
        thumb = await asyncio.to_thread(video_thumb, data)
        text = caption if len(files) == 1 else f"{caption}\nЧасть {n} из {len(files)}."
        name = f"lesson_{task_id}.mp4" if len(files) == 1 else f"lesson_{task_id}_{n}.mp4"
        await bot.send_video(
            chat_id,
            BufferedInputFile(data, filename=name),
            caption=text, parse_mode="HTML", supports_streaming=True,
            thumbnail=BufferedInputFile(thumb, filename="thumb.jpg"),
            width=width, height=height, duration=duration,
        )
    logger.info("progress: ролик задачи {} отправлен автору ({} файл.)", task_id, len(files))


async def subscribe_progress_loop(bot: Bot, stop_event: asyncio.Event) -> None:
    r = redis_async.from_url(settings.redis_url)
    pubsub = None
    last_ping = 0.0
    try:
        while not stop_event.is_set():
            # Подписка обязана жить вечно. 28.08 поймали: задача-цикл умерла на
            # старте, соединение осталось висеть — редис честно доставлял
            # сообщения в сокет, который никто не читал, и заказчик не получил
            # ни прогресса, ни готового ролика. Поэтому любой сбой чтения и
            # молчаливый полуоткрытый сокет (ловим периодическим ping) ведут к
            # переподключению, а не к тихой смерти цикла.
            if pubsub is None:
                pubsub = r.pubsub()
                await pubsub.subscribe(PROGRESS_CHANNEL)
                logger.info("progress: слушаю {}", PROGRESS_CHANNEL)
                last_ping = time.monotonic()
            try:
                msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                if time.monotonic() - last_ping > 30:
                    await pubsub.ping()
                    last_ping = time.monotonic()
            except Exception as exc:
                logger.warning("progress: подписка оборвалась ({}), переподключаюсь",
                               str(exc)[:120])
                try:
                    await pubsub.aclose()
                except Exception:
                    pass
                pubsub = None
                await asyncio.sleep(2)
                continue
            if msg is None or msg.get("type") != "message":
                continue
            try:
                raw = msg["data"]
                payload = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
                await _send(bot, int(payload["task_id"]), str(payload["text"]),
                            str(payload.get("kind", "")))
            except Exception:
                logger.exception("progress: не смог отправить {}", msg)
    finally:
        if pubsub is not None:
            try:
                await pubsub.unsubscribe(PROGRESS_CHANNEL)
            except Exception:
                pass
            await pubsub.aclose()
        await r.aclose()
