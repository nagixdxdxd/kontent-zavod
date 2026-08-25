"""Перезапуск задачи — продолжить с того места, где остановились.

Заказчик спросила на встрече 17.08 прямо: «та задача, которую я отправила, она
останавливается, и всё, она больше делаться не будет? Надо заново делать всё?»
До этой команды ответить было нечем: способа перезапустить задачу из бота не
существовало.

Заново снимать не придётся: отснятые планы и сцены лежат на диске и в базе,
конвейер берёт готовое и доснимает недостающее. Платить второй раз за уже
оплаченное не нужно.
"""
from __future__ import annotations

from html import escape

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message
from loguru import logger

from app.db.models import Task, TaskStatus
from app.db.session import get_session
from app.queue.tasks import enqueue_task

router = Router()

# Что имеет смысл перезапускать: упавшее, отменённое и «висящее» в работе после
# перезапуска сервера. Готовое трогать не даём — это лишние деньги.
_RESUMABLE = (TaskStatus.failed, TaskStatus.rejected, TaskStatus.queued,
              TaskStatus.in_progress)


@router.message(Command("retry"))
async def cmd_retry(message: Message, command: CommandObject) -> None:
    arg = (command.args or "").strip()
    if not arg.isdigit():
        await message.answer(
            "Укажите номер задачи: <code>/retry 30</code>\n"
            "Досниму с места остановки — заново платить за готовое не придётся.",
            parse_mode="HTML")
        return

    task_id = int(arg)
    async with get_session() as session:
        task = await session.get(Task, task_id)
        if task is None:
            await message.answer(f"Задачи #{task_id} нет.")
            return
        title, status = task.title, task.status
        if status not in _RESUMABLE:
            await message.answer(
                f"Задача #{task_id} в состоянии «{status.value}» — перезапускать нечего.")
            return
        task.status = TaskStatus.queued
        task.error = None

    await enqueue_task(task_id)
    logger.info("retry: задача {} возвращена в очередь (была {})", task_id, status.value)
    await message.answer(
        f"🔁 Задача #{task_id} «{escape(title[:60])}» снова в очереди.\n"
        "Продолжу с того места, где остановились.")
