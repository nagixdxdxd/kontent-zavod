from __future__ import annotations

from aiogram import Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from loguru import logger
from sqlalchemy import select

from app.agents.archivist import archive_case
from app.bot.keyboards import ReviewCallback
from app.config import settings
from app.db.models import Asset, AssetKind, Review, ReviewVerdict, Task, TaskKind, TaskStatus, User
from app.db.session import get_session
from app.publish.telegram_channel import publish_lesson
from app.queue.tasks import enqueue_task
from app.storage.s3 import storage

router = Router()


class ReworkFSM(StatesGroup):
    waiting_comment = State()


@router.callback_query(ReviewCallback.filter())
async def handle_review_callback(callback: CallbackQuery, callback_data: ReviewCallback, state: FSMContext) -> None:
    task_id = callback_data.task_id
    verdict_str = callback_data.verdict

    if callback.from_user is None:
        return

    async with get_session() as session:
        user = (await session.execute(select(User).where(User.tg_id == callback.from_user.id))).scalar_one_or_none()
        if user is None:
            await callback.answer("Не зарегистрирован.", show_alert=True)
            return

    if verdict_str == "approved":
        await _approve(callback, task_id, user.id)
    elif verdict_str == "rework":
        await state.update_data(task_id=task_id, reviewer_id=user.id)
        await state.set_state(ReworkFSM.waiting_comment)
        await callback.message.answer(
            f"✏️ <b>Доработка задачи #{task_id}</b>\nНапиши, что нужно поправить:",
            parse_mode="HTML",
        )
        await callback.answer()
    elif verdict_str == "rejected":
        await _reject(callback, task_id, user.id)


async def _approve(callback: CallbackQuery, task_id: int, reviewer_id: int) -> None:
    async with get_session() as session:
        task = await session.get(Task, task_id)
        if task is None:
            await callback.answer("Задача не найдена.", show_alert=True)
            return
        review = Review(task_id=task_id, reviewer_user_id=reviewer_id, verdict=ReviewVerdict.approved)
        session.add(review)
        task.status = TaskStatus.approved
        task_kind = task.kind
        task_brief = task.brief_text or task.title

    await publish_lesson(callback.bot, task_id)
    await _archive_field_case(task_id, task_kind, task_brief)
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.message.answer(
        f"✅ <b>Задача #{task_id} принята и опубликована.</b>", parse_mode="HTML"
    )
    await callback.answer("Опубликовано ✅")


async def _archive_field_case(task_id: int, task_kind: TaskKind, brief: str) -> None:
    if task_kind not in (TaskKind.brief, TaskKind.raw):
        return
    try:
        async with get_session() as session:
            script_asset = (
                await session.execute(
                    select(Asset)
                    .where(Asset.task_id == task_id, Asset.kind == AssetKind.script)
                    .order_by(Asset.id.desc())
                )
            ).scalars().first()
        if script_asset is None:
            logger.warning("archivist: no script asset for task_id={}, skipping", task_id)
            return
        script_bytes = storage.get(settings.s3_bucket_raw, script_asset.s3_key)
        script = script_bytes.decode("utf-8")
        await archive_case(
            brief=brief,
            script=script,
            task_id=task_id,
            source=task_kind.value,
        )
    except Exception as exc:
        logger.warning("archivist: failed for task_id={}: {}", task_id, exc)


async def _reject(callback: CallbackQuery, task_id: int, reviewer_id: int) -> None:
    async with get_session() as session:
        task = await session.get(Task, task_id)
        if task is None:
            await callback.answer("Задача не найдена.", show_alert=True)
            return
        review = Review(task_id=task_id, reviewer_user_id=reviewer_id, verdict=ReviewVerdict.rejected)
        session.add(review)
        task.status = TaskStatus.rejected

    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.message.answer(
        f"❌ <b>Задача #{task_id} отклонена.</b>", parse_mode="HTML"
    )
    await callback.answer("Отклонено ❌")


@router.message(ReworkFSM.waiting_comment)
async def fsm_rework_comment(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    task_id: int = data["task_id"]
    reviewer_id: int = data["reviewer_id"]
    comment = (message.text or "").strip()
    await state.clear()

    if not comment:
        await state.update_data(task_id=task_id, reviewer_id=reviewer_id)
        await state.set_state(ReworkFSM.waiting_comment)
        await message.answer("⚠️ Комментарий не может быть пустым. Напиши, что поправить:")
        return

    async with get_session() as session:
        task = await session.get(Task, task_id)
        if task is None:
            await message.answer("🤷 Задача не найдена.")
            return
        review = Review(
            task_id=task_id,
            reviewer_user_id=reviewer_id,
            verdict=ReviewVerdict.rework,
            comment=comment,
        )
        session.add(review)
        task.status = TaskStatus.queued
        task.brief_text = (task.brief_text or "") + f"\n\n[Доработка]: {comment}"

    await enqueue_task(task_id)
    await message.answer(
        f"✏️ <b>Задача #{task_id} возвращена на доработку.</b>\n"
        f"🕓 Статус: <i>в очереди</i>",
        parse_mode="HTML",
    )
