"""Решение автора по написанному сценарию: снимаем, переписать или отменить.

Просьба заказчика на созвоне: «не тратить тридцать минут и деньги на ролик,
который написан не про то». Конвейер останавливается после сценария, а съёмка
начинается только по кнопке.

Переписывание устроено так: замечания сохраняются в задаче, план на диске
удаляется — и сценарист пишет заново, уже с оглядкой на них.
"""
from __future__ import annotations

from pathlib import Path

from aiogram import Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from app.bot.keyboards import ScriptCallback
from app.db.models import Task, TaskStatus
from app.db.session import get_session
from app.queue.tasks import enqueue_task

router = Router()

WORK_ROOT = Path(__file__).resolve().parents[3] / "test_output" / "tasks"


class ReworkFSM(StatesGroup):
    waiting_note = State()


def _plan_files(task_id: int) -> list[Path]:
    """Файлы плана обоих форматов — их и удаляем перед переписыванием."""
    return [WORK_ROOT / f"story_{task_id}" / "shots.json",
            WORK_ROOT / f"dialog_{task_id}" / "turns.json"]


@router.callback_query(ScriptCallback.filter())
async def on_verdict(
    query: CallbackQuery, callback_data: ScriptCallback, state: FSMContext
) -> None:
    task_id, verdict = callback_data.task_id, callback_data.verdict
    async with get_session() as session:
        task = await session.get(Task, task_id)
        if task is None:
            await query.answer("Задача не найдена", show_alert=True)
            return
        if task.status != TaskStatus.script_review:
            await query.answer("Сценарий уже не на согласовании", show_alert=True)
            return

        if verdict == "go":
            task.script_approved = True
            task.status = TaskStatus.queued
        elif verdict == "drop":
            task.status = TaskStatus.rejected
            task.error = "отменено автором на этапе сценария"

    if verdict == "go":
        await enqueue_task(task_id)
        await query.answer("Снимаем")
        if query.message:
            await query.message.edit_reply_markup(reply_markup=None)
            await query.message.answer(
                f"🎬 Сценарий принят, начинаю съёмку задачи <b>#{task_id}</b>.",
                parse_mode="HTML")
        return

    if verdict == "drop":
        await query.answer("Отменено")
        if query.message:
            await query.message.edit_reply_markup(reply_markup=None)
            await query.message.answer(f"❌ Задача <b>#{task_id}</b> отменена.",
                                       parse_mode="HTML")
        return

    await state.set_state(ReworkFSM.waiting_note)
    await state.update_data(task_id=task_id)
    await query.answer()
    if query.message:
        await query.message.edit_reply_markup(reply_markup=None)
        await query.message.answer(
            "✏️ Что поправить в сценарии? Напишите замечания одним сообщением — "
            "сценарист перепишет с их учётом.")


@router.message(ReworkFSM.waiting_note)
async def on_note(message: Message, state: FSMContext) -> None:
    note = (message.text or "").strip()
    if not note:
        await message.answer("⚠️ Нужен текст замечаний. Напишите, что поправить:")
        return
    data = await state.get_data()
    task_id = int(data["task_id"])
    await state.clear()

    async with get_session() as session:
        task = await session.get(Task, task_id)
        if task is None:
            await message.answer("🤷 Задача не найдена.")
            return
        task.script_note = note
        task.script_approved = False
        task.status = TaskStatus.queued

    for plan in _plan_files(task_id):
        plan.unlink(missing_ok=True)      # старый план мешает написать новый

    await enqueue_task(task_id)
    await message.answer(
        f"✏️ Принято, переписываю сценарий задачи <b>#{task_id}</b> с учётом замечаний.",
        parse_mode="HTML")


@router.message(Command("script"))
async def cmd_script(message: Message) -> None:
    """Напоминание, где взять сценарий, если сообщение с кнопками потерялось."""
    parts = (message.text or "").split()
    if len(parts) < 2 or not parts[1].isdigit():
        await message.answer(
            "📄 <b>Сценарий задачи</b>\n"
            "Использование: <code>/script id</code>\n"
            "Покажу текст и кнопки, если он ждёт вашего решения.",
            parse_mode="HTML")
        return

    task_id = int(parts[1])
    async with get_session() as session:
        task = await session.get(Task, task_id)
    if task is None:
        await message.answer(f"🤷 Задача <b>#{task_id}</b> не найдена.", parse_mode="HTML")
        return
    if task.status != TaskStatus.script_review:
        await message.answer(
            f"Сценарий задачи <b>#{task_id}</b> сейчас не на согласовании "
            f"(статус: {task.status.value}).", parse_mode="HTML")
        return

    from app.bot.keyboards import script_keyboard

    await message.answer(
        f"📄 Сценарий задачи <b>#{task_id}</b> ждёт решения.",
        parse_mode="HTML", reply_markup=script_keyboard(task_id))
