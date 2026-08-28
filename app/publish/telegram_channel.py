from __future__ import annotations

import asyncio
import json
import math
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import redis.asyncio as redis_async
from aiogram import Bot
from aiogram.types import BufferedInputFile
from loguru import logger
from sqlalchemy import select

from app import quiz
from app.config import settings
from app.db.models import Asset, AssetKind, Lesson, Task, TaskStatus
from app.db.session import get_session
from app.storage.s3 import storage

PUBLISH_CHANNEL = "kz:publish_queue"

# Telegram Bot API caps uploads at 50 MB. Keep a small safety margin so a
# part that grows slightly on the way doesn't cross the line.
_MAX_PART_BYTES = 45 * 1024 * 1024


async def publish_lesson(bot: Bot, task_id: int) -> None:
    """Legacy single-shot publish (called from the manual review-approve button).

    Sends the full render in one go. Will fail for files >50 MB through the
    cloud Bot API — for those, the pipeline auto-publish path does re-encode
    plus split instead.
    """
    async with get_session() as session:
        task = await session.get(Task, task_id)
        if task is None:
            raise ValueError(f"Task {task_id} not found")

        render_asset = (
            await session.execute(
                select(Asset)
                .where(Asset.task_id == task_id, Asset.kind == AssetKind.render)
                .order_by(Asset.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

        if render_asset is None:
            raise ValueError(f"No render asset for task {task_id}")

        video_bytes = storage.get(settings.s3_bucket_renders, render_asset.s3_key)
        test_url = await test_link(bot, task_id)
        caption = f"<b>{task.title}</b>"
        if test_url:
            caption += f"\n\n📝 <a href=\"{test_url}\">Пройти тест</a>"

        message = await bot.send_video(
            chat_id=settings.telegram_channel_id,
            video=BufferedInputFile(video_bytes, filename="lesson.mp4"),
            caption=caption,
            parse_mode="HTML",
        )

        lesson = Lesson(
            task_id=task_id,
            channel_message_id=message.message_id,
            test_url=test_url,
            published_at=datetime.now(timezone.utc),
        )
        session.add(lesson)
        task.status = TaskStatus.published

    logger.info("publish_lesson: task_id={} published, msg_id={}", task_id, message.message_id)


# Домены-заглушки. `.example` зарезервирован стандартом и не существует: с
# адресом `https://motivity.example/test/` ссылка уходила в группу мёртвой, и
# заказчик получил «страница не может найти сервер».
_FAKE_HOSTS = ("example", "localhost", "127.0.0.1", "changeme")
_bot_username = ""


async def bot_username(bot: Bot) -> str:
    """Имя бота для ссылки. Спрашиваем у Телеграма один раз и запоминаем."""
    global _bot_username
    if settings.telegram_bot_username:
        return settings.telegram_bot_username.lstrip("@")
    if not _bot_username:
        me = await bot.get_me()
        _bot_username = me.username or ""
        logger.info("publish: имя бота для ссылок на тест — @{}", _bot_username)
    return _bot_username


async def test_link(bot: Bot, task_id: int) -> str:
    """Ссылка на тест урока. Пустая строка — ссылку не ставим вовсе.

    Порядок такой: настроенная внешняя платформа (MOTIVITY) важнее, потому что
    учёт обучения заказчик ведёт там. Пока её нет — тест живёт в боте, и ссылка
    ведёт в личный чат с ним. Ссылки без теста не бывает: сначала проверяем, что
    вопросы к уроку есть.
    """
    base = (settings.lms_test_link_base or "").strip()
    if base and not any(m in base.lower() for m in _FAKE_HOSTS):
        return f"{base}{task_id}"

    if not await quiz.questions_of(task_id):
        return ""
    name = await bot_username(bot)
    return f"https://t.me/{name}?start={quiz.deep_link_payload(task_id)}" if name else ""


def video_thumb(data: bytes) -> bytes:
    """Обложка ролика кадром на первой секунде, в пропорции 16:9.

    Без обложки Телеграм рисует превью КВАДРАТОМ и обрезает кадр по бокам —
    заказчик увидел это на ролике из архива. Обложку и размеры надо отдавать
    везде, где уходит видео, а не только в группу.
    """
    with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as f:
        f.write(data)
        src = f.name
    thumb = tempfile.NamedTemporaryFile(suffix=".jpg", delete=False).name
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-ss", "1.0", "-i", src,
             "-vframes", "1", "-vf", "scale=1280:720", "-q:v", "3", thumb],
            check=True,
        )
        return Path(thumb).read_bytes()
    finally:
        for p in (src, thumb):
            try:
                Path(p).unlink()
            except OSError:
                pass


def video_meta(data: bytes) -> tuple[int, int, int]:
    """Ширина, высота и длина ролика — их Телеграм иначе угадывает, и неверно."""
    with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as f:
        f.write(data)
        tmp = f.name
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height",
             "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", tmp],
            check=True, capture_output=True, text=True,
        ).stdout.strip().splitlines()
        return int(out[0]), int(out[1]), int(round(float(out[2])))
    finally:
        try:
            Path(tmp).unlink()
        except OSError:
            pass


def _ffprobe_duration(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(path)],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    return float(out)


INTRO_SEC = 2.0  # must match Lesson.tsx INTRO_FRAMES (2 * FPS @ 30fps)


def _chapter_time_ranges(plan_dict: dict) -> list[tuple[float, float, str]]:
    """Compute (start_sec, duration_sec, title) per chapter from an EditPlan
    JSON dict. Time is in the rendered video's coordinate (intro included)."""
    chapters = plan_dict.get("chapters") or []
    scenes = plan_dict.get("scenes") or []
    if not chapters or not scenes:
        return []
    by_chapter: dict[int, list[dict]] = {}
    for s in scenes:
        by_chapter.setdefault(int(s.get("chapter_idx", 0)), []).append(s)
    sorted_chapters = sorted(chapters, key=lambda c: int(c.get("idx", 0)))
    ranges: list[tuple[float, float, str]] = []
    cursor = INTRO_SEC
    for ch in sorted_chapters:
        cidx = int(ch.get("idx", 0))
        ch_scenes = by_chapter.get(cidx, [])
        ch_dur = sum(float(s.get("duration_sec", 0)) for s in ch_scenes)
        if ch_dur <= 0:
            continue
        ranges.append((cursor, ch_dur, str(ch.get("title", f"Глава {cidx + 1}"))))
        cursor += ch_dur
    return ranges


def _bitrate_kbps(seconds: float) -> int:
    """Битрейт, при котором ролик влезает в одну публикацию.

    Тот же расчёт, что и для отправки в личку (`app/publish/deliver.py`): считаем
    от длительности, а не от качества, иначе вес пляшет вокруг предела.
    """
    from app.publish.deliver import _bitrate_kbps as _from_duration

    # Минус десятая: в группу звук идёт плотнее (160 кбит/с против 128) и с
    # усилением, плюс контейнер. На замере ролика №40 без этой поправки выходило
    # 44.4 МБ при пороге 45 — впритык.
    return int(_from_duration(seconds) * 0.9)


async def prepare_publish_parts(task_id: int) -> int:
    """Re-encode the task render at a lower bitrate and split it into parts.

    If the edit_plan for the task carries `chapters`, splits exactly on chapter
    boundaries (one Telegram post per chapter). Otherwise falls back to even
    slicing to fit under Telegram's 50 MB upload cap.

    Stores `tasks/{id}/publish_meta.json` with per-part titles so the bot can
    caption each post accordingly. Returns the number of parts.

    Runs inside the worker container (which has ffmpeg). Network access to
    Telegram is not required here.
    """
    async with get_session() as session:
        render_asset = (
            await session.execute(
                select(Asset)
                .where(Asset.task_id == task_id, Asset.kind == AssetKind.render)
                .order_by(Asset.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if render_asset is None:
            raise ValueError(f"No render asset for task {task_id}")
        render_key = render_asset.s3_key

    raw = await asyncio.to_thread(storage.get, settings.s3_bucket_renders, render_key)
    logger.info("publish_prep: task_id={} render {} bytes", task_id, len(raw))

    # Pull the edit plan to discover chapter boundaries (if any).
    chapter_ranges: list[tuple[float, float, str]] = []
    try:
        plan_bytes = await asyncio.to_thread(
            storage.get, settings.s3_bucket_raw, f"tasks/{task_id}/edit_plan.json"
        )
        plan_dict = json.loads(plan_bytes.decode())
        chapter_ranges = _chapter_time_ranges(plan_dict)
    except Exception as exc:
        logger.warning("publish_prep: no chapter info ({}), using size-based split", exc)

    def _encode_and_split() -> tuple[int, list[str]]:
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            src = tdp / "render.mp4"
            src.write_bytes(raw)

            def _encode_segment(start: float, dur: float | None, out_path: Path) -> None:
                args = ["ffmpeg", "-y", "-loglevel", "error",
                        "-ss", f"{start:.3f}", "-i", str(src)]
                if dur is not None:
                    args += ["-t", f"{dur:.3f}"]
                args += [
                    "-c:v", "libx264", "-crf", "21", "-preset", "medium", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "128k",
                    "-movflags", "+faststart",
                    str(out_path),
                ]
                subprocess.run(args, check=True)

            if chapter_ranges:
                titles = [t for _, _, t in chapter_ranges]
                for i, (start, dur, title) in enumerate(chapter_ranges, start=1):
                    out = tdp / f"part_{i}.mp4"
                    _encode_segment(start, dur, out)
                    data = out.read_bytes()
                    key = f"tasks/{task_id}/publish_part_{i}.mp4"
                    storage.put(settings.s3_bucket_renders, key, data, "video/mp4")
                    logger.info("publish_prep: task_id={} chapter {}/{} '{}' uploaded ({} bytes)",
                                task_id, i, len(chapter_ranges), title, len(data))
                return len(chapter_ranges), titles

            # Пережимаем ПОД ВЕС, а не «по качеству»: CRF даёт непредсказуемый
            # размер, и урок на две минуты вышел в 52 МБ при пределе в 50 —
            # ровно поэтому заказчица 20.08 спросила, почему ролик приехал двумя
            # частями. Битрейт от длительности укладывает его в один файл.
            small = tdp / "small.mp4"
            kbps = _bitrate_kbps(_ffprobe_duration(src))
            subprocess.run([
                "ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
                "-c:v", "libx264", "-b:v", f"{kbps}k", "-maxrate", f"{int(kbps * 1.2)}k",
                "-bufsize", f"{kbps * 2}k", "-preset", "medium", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "160k", "-af", "volume=1.6",
                "-movflags", "+faststart",
                str(small),
            ], check=True)
            small_size = small.stat().st_size
            num_parts = max(1, math.ceil(small_size / _MAX_PART_BYTES))
            dur_total = _ffprobe_duration(small)
            seg = dur_total / num_parts
            for i in range(num_parts):
                out = tdp / f"part_{i+1}.mp4"
                args = ["ffmpeg", "-y", "-loglevel", "error",
                        "-ss", f"{i*seg:.3f}", "-i", str(small)]
                if i < num_parts - 1:
                    args += ["-t", f"{seg:.3f}"]
                args += ["-c", "copy", "-avoid_negative_ts", "1", str(out)]
                subprocess.run(args, check=True)
                data = out.read_bytes()
                key = f"tasks/{task_id}/publish_part_{i+1}.mp4"
                storage.put(settings.s3_bucket_renders, key, data, "video/mp4")
                logger.info("publish_prep: task_id={} size-split {}/{} uploaded ({} bytes)",
                            task_id, i + 1, num_parts, len(data))
            return num_parts, [""] * num_parts

    num_parts, titles = await asyncio.to_thread(_encode_and_split)
    meta = {"num_parts": num_parts, "titles": titles}
    await asyncio.to_thread(
        storage.put, settings.s3_bucket_renders,
        f"tasks/{task_id}/publish_meta.json",
        json.dumps(meta).encode(), "application/json",
    )
    return num_parts


async def notify_publish(task_id: int, num_parts: int) -> None:
    """Tell the bot process (which has Telegram network access) to publish."""
    r = redis_async.from_url(settings.redis_url)
    try:
        await r.publish(PUBLISH_CHANNEL, json.dumps({"task_id": task_id, "num_parts": num_parts}))
        logger.info("publish_notify: task_id={} num_parts={} -> {}",
                    task_id, num_parts, PUBLISH_CHANNEL)
    finally:
        await r.aclose()


async def publish_split_to_channel(bot: Bot, task_id: int, num_parts: int) -> None:
    """Fetch the pre-split parts from S3 and send each as a Telegram video.

    Runs inside the bot process (which is the one with network access to
    api.telegram.org via the host's VPN).
    """
    async with get_session() as session:
        task = await session.get(Task, task_id)
        if task is None:
            raise ValueError(f"Task {task_id} not found")
        title = task.title

    test_url = await test_link(bot, task_id)
    last_msg_id: int | None = None

    # Optional per-part titles published alongside the parts by the worker.
    titles: list[str] = []
    try:
        meta_bytes = await asyncio.to_thread(
            storage.get, settings.s3_bucket_renders, f"tasks/{task_id}/publish_meta.json"
        )
        meta = json.loads(meta_bytes.decode())
        titles = list(meta.get("titles") or [])
    except Exception:
        pass

    for i in range(1, num_parts + 1):
        key = f"tasks/{task_id}/publish_part_{i}.mp4"
        data = await asyncio.to_thread(storage.get, settings.s3_bucket_renders, key)
        w, h, dur = await asyncio.to_thread(video_meta, data)
        thumb_bytes = await asyncio.to_thread(video_thumb, data)
        chapter_title = titles[i - 1] if i - 1 < len(titles) and titles[i - 1] else ""
        head = f"<b>{title}</b>"
        if chapter_title:
            caption = f"{head}\n<i>Глава {i}/{num_parts}: {chapter_title}</i>"
        else:
            caption = f"{head} — часть {i}/{num_parts}"
        if i == num_parts and test_url:
            caption += f"\n\n📝 <a href=\"{test_url}\">Пройти тест</a>"
        msg = await bot.send_video(
            chat_id=settings.telegram_channel_id,
            video=BufferedInputFile(data, filename=f"lesson_part{i}.mp4"),
            thumbnail=BufferedInputFile(thumb_bytes, filename=f"thumb_{i}.jpg"),
            caption=caption,
            parse_mode="HTML",
            supports_streaming=True,
            width=w,
            height=h,
            duration=dur,
        )
        last_msg_id = msg.message_id
        logger.info("publish_split: task_id={} part {}/{} sent msg_id={} ({}x{}, {}s)",
                    task_id, i, num_parts, msg.message_id, w, h, dur)

    async with get_session() as session:
        task = await session.get(Task, task_id)
        if task is not None:
            task.status = TaskStatus.published
        lesson = Lesson(
            task_id=task_id,
            channel_message_id=last_msg_id or 0,
            test_url=test_url,
            published_at=datetime.now(timezone.utc),
        )
        session.add(lesson)
    logger.info("publish_split: task_id={} published, {} parts", task_id, num_parts)


async def subscribe_publish_loop(bot: Bot, stop_event: asyncio.Event) -> None:
    """Background task: subscribe to PUBLISH_CHANNEL and publish on each event."""
    r = redis_async.from_url(settings.redis_url)
    pubsub = None
    last_ping = 0.0
    try:
        while not stop_event.is_set():
            # Та же ловушка, что в subscribe_progress_loop: мёртвая подписка
            # выглядит как «всё тихо», а сообщения улетают в никуда.
            if pubsub is None:
                pubsub = r.pubsub()
                await pubsub.subscribe(PUBLISH_CHANNEL)
                logger.info("publish_subscriber: listening on {}", PUBLISH_CHANNEL)
                last_ping = time.monotonic()
            try:
                msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                if time.monotonic() - last_ping > 30:
                    await pubsub.ping()
                    last_ping = time.monotonic()
            except Exception as exc:
                logger.warning("publish_subscriber: подписка оборвалась ({}), "
                               "переподключаюсь", str(exc)[:120])
                try:
                    await pubsub.aclose()
                except Exception:
                    pass
                pubsub = None
                await asyncio.sleep(2)
                continue
            if msg is None:
                continue
            if msg.get("type") != "message":
                continue
            try:
                raw = msg["data"]
                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8")
                payload = json.loads(raw)
                task_id = int(payload["task_id"])
                num_parts = int(payload["num_parts"])
                await publish_split_to_channel(bot, task_id, num_parts)
            except Exception:
                logger.exception("publish_subscriber: failed to handle message {}", msg)
    finally:
        if pubsub is not None:
            try:
                await pubsub.unsubscribe(PUBLISH_CHANNEL)
            except Exception:
                pass
            await pubsub.aclose()
        await r.aclose()
