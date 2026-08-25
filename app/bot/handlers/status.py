from __future__ import annotations

from html import escape

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message
from sqlalchemy import select

from app.bot.labels import format_label, kind_label, status_label
from app.db.models import Asset, AssetKind, Task, TaskStatus
from app.db.session import get_session

router = Router()

# Этапы конвейера в порядке прохождения: подпись и запись, которая её закрывает.
_STAGES: list[tuple[str, AssetKind]] = [
    ("Сценарий", AssetKind.script),
    ("Озвучка", AssetKind.voice),
    ("Кадры и планы", AssetKind.broll),
    ("Сцены с героями", AssetKind.avatar),
    ("Сборка", AssetKind.render),
]
_RUNNING = (TaskStatus.queued, TaskStatus.in_progress)


def _progress_lines(counts: dict[AssetKind, int], status: TaskStatus) -> list[str]:
    """Галочки по этапам. Идущий этап — первый незакрытый у работающей задачи."""
    lines: list[str] = []
    marked_active = False
    for label, kind in _STAGES:
        n = counts.get(kind, 0)
        if n:
            extra = f" · {n}" if kind in (AssetKind.broll, AssetKind.avatar) else ""
            lines.append(f"✅ {label}{extra}")
        elif status in _RUNNING and not marked_active:
            lines.append(f"⏳ {label}")
            marked_active = True
        else:
            lines.append(f"▫️ {label}")
    return lines


@router.message(Command("status"))
async def cmd_status(message: Message) -> None:
    parts = (message.text or "").split()
    if len(parts) < 2 or not parts[1].isdigit():
        await message.answer(
            "🔎 <b>Статус задачи</b>\n"
            "Использование: <code>/status id</code>\n"
            "Номер задачи бот присылает, когда принимает её в работу.",
            parse_mode="HTML",
        )
        return

    task_id = int(parts[1])
    async with get_session() as session:
        task = await session.get(Task, task_id)
        if task is None:
            await message.answer(f"🤷 Задача <b>#{task_id}</b> не найдена.", parse_mode="HTML")
            return
        rows = (await session.execute(
            select(Asset.kind).where(Asset.task_id == task_id)
        )).scalars().all()
        title, status, video_format = task.title, task.status, task.video_format
        kind_of_task, created, error = task.kind, task.created_at, task.error

    counts: dict[AssetKind, int] = {}
    for k in rows:
        counts[k] = counts.get(k, 0) + 1

    format_line = (
        f"🎬 Формат: {format_label(video_format)}\n" if video_format
        else f"🎬 Формат: <b>не выбран</b> — <code>/format {task_id}</code>\n"
    )
    body = [
        f"📄 <b>Задача #{task_id}</b>",
        f"<b>{escape(title)}</b>",
        "",
        f"Статус: {status_label(status)}",
        format_line.rstrip("\n"),
        f"Тип: {kind_label(kind_of_task)}",
        f"Создана: {created.strftime('%d.%m.%Y %H:%M')}",
        "",
        *_progress_lines(counts, status),
    ]
    if error:
        body += ["", f"⚠️ <b>Причина остановки:</b> {escape(error[:300])}"]
    elif status in _RUNNING:
        body += ["", "Готовый ролик придёт в группу, я сообщу."]

    await message.answer("\n".join(body), parse_mode="HTML")
