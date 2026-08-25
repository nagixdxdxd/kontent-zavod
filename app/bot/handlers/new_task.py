from __future__ import annotations

from html import escape

from aiogram import Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from app import archive
from app.agents.answer import triage_reply
from app.agents.clarify import clarifying_questions, merge_answers
from app.bot.keyboards import (
    NewFormatCallback,
    SkipCallback,
    archive_keyboard,
    new_format_keyboard,
    skip_keyboard,
)
from app.bot.labels import format_label, formats_help
from app.bot.users import ensure_user
from app.config import settings
from app.db.models import Asset, AssetKind, Task, TaskKind, VideoFormat
from app.db.session import get_session
from app.queue.tasks import enqueue_task
from app.storage.s3 import storage

router = Router()

_ASK_FORMAT = (
    "🎬 <b>Каким форматом снимаем?</b>\n\n"
    f"{formats_help()}"
)


class NewTaskFSM(StatesGroup):
    waiting_title = State()
    waiting_format = State()
    waiting_content = State()
    waiting_answers = State()


@router.message(Command("new"))
async def cmd_new(message: Message, state: FSMContext) -> None:
    args = message.text.split(maxsplit=1)[1] if message.text and len(message.text.split()) > 1 else ""
    if args:
        await state.update_data(title=args)
        await state.set_state(NewTaskFSM.waiting_format)
        await message.answer(
            f"📝 Заголовок: <b>{escape(args)}</b>\n\n{_ASK_FORMAT}",
            parse_mode="HTML",
            reply_markup=new_format_keyboard(),
        )
    else:
        await state.set_state(NewTaskFSM.waiting_title)
        await message.answer("📝 <b>Новая задача</b>\n\nВведи заголовок:", parse_mode="HTML")


@router.message(NewTaskFSM.waiting_title)
async def fsm_title(message: Message, state: FSMContext) -> None:
    title = (message.text or "").strip()
    if not title:
        await message.answer("⚠️ Заголовок не может быть пустым. Попробуй ещё раз:")
        return
    await state.update_data(title=title)
    await state.set_state(NewTaskFSM.waiting_format)
    await message.answer(
        f"📝 Заголовок: <b>{escape(title)}</b>\n\n{_ASK_FORMAT}",
        parse_mode="HTML",
        reply_markup=new_format_keyboard(),
    )


@router.callback_query(NewFormatCallback.filter(), NewTaskFSM.waiting_format)
async def fsm_format(
    query: CallbackQuery, callback_data: NewFormatCallback, state: FSMContext
) -> None:
    try:
        video_format = VideoFormat(callback_data.video_format)
    except ValueError:
        await query.answer("Неизвестный формат", show_alert=True)
        return

    data = await state.get_data()
    await state.update_data(video_format=video_format.value)
    await state.set_state(NewTaskFSM.waiting_content)
    await query.answer(format_label(video_format))
    if query.message:
        await query.message.edit_text(
            f"📝 Заголовок: <b>{escape(str(data.get('title', '')))}</b>\n"
            f"🎬 Формат: <b>{format_label(video_format)}</b>\n\n"
            "Теперь пришли содержание задачи — 📄 текст, 🎤 голосовое, "
            "🎬 видео или 📎 документ.",
            parse_mode="HTML",
        )


@router.message(NewTaskFSM.waiting_format)
async def fsm_format_reminder(message: Message) -> None:
    await message.answer(
        "⚠️ Сначала выбери формат кнопкой выше — от него зависит вся сборка ролика.",
        reply_markup=new_format_keyboard(),
    )


@router.message(NewTaskFSM.waiting_content)
async def fsm_content(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    title: str = data["title"]
    video_format = VideoFormat(data["video_format"])

    if message.from_user is None:
        return

    if not (message.text or message.voice or message.video or message.document):
        await message.answer(
            "⚠️ Нужно содержание задачи: 📄 текст, 🎤 голосовое, 🎬 видео или 📎 документ."
        )
        return

    # Похожий ролик мог быть снят раньше — предлагаем его сразу, но работу не
    # останавливаем: человек сам решит, ждать полчаса или взять готовое.
    if message.text:
        ready = await archive.search(message.text, limit=2, min_score=0.5)
        if ready:
            await message.answer(
                "🗂 Похожий ролик уже снят — можно посмотреть прямо сейчас:",
                reply_markup=archive_keyboard([(h.task_id, h.title) for h in ready]))

    # Беспредметное задание даёт беспредметный ролик: на «не продал товар»
    # сценарист выдал общий рассказ о бренде. Спрашиваем ДО очереди.
    if message.text and settings.clarify_questions:
        questions = await clarifying_questions(message.text)
        if questions:
            await state.update_data(brief=message.text, questions=questions)
            await state.set_state(NewTaskFSM.waiting_answers)
            body = "\n".join(f"{i + 1}. {q}" for i, q in enumerate(questions))
            await message.answer(
                "🤔 Уточню, чтобы ролик был про ваш случай, а не общий:\n\n"
                f"{body}\n\nОтветьте одним сообщением — можно коротко. "
                "Если не знаете ответа, так и напишите: ролик закроет этот пробел.",
                reply_markup=skip_keyboard(),
            )
            return

    await state.clear()

    brief_text: str | None = None
    file_id: str | None = None
    asset_kind: AssetKind | None = None
    mime = "application/octet-stream"

    if message.text:
        brief_text = message.text
    elif message.voice:
        file_id = message.voice.file_id
        asset_kind = AssetKind.source_audio
        mime = "audio/ogg"
    elif message.video:
        file_id = message.video.file_id
        asset_kind = AssetKind.source_video
        mime = "video/mp4"
    elif message.document:
        file_id = message.document.file_id
        asset_kind = AssetKind.source_text
        mime = message.document.mime_type or "application/octet-stream"

    await _create_and_start(message, message.from_user, title, video_format,
                            brief_text, file_id, asset_kind, mime)


async def _create_and_start(message, author, title, video_format, brief_text,
                            file_id=None, asset_kind=None, mime="application/octet-stream"):
    """`author` передаём явно: у сообщения, отправленного ботом по нажатию
    кнопки, в from_user лежит сам бот, и задача завелась бы не на человека."""
    user_id = await ensure_user(author)
    async with get_session() as session:
        task = Task(
            created_by_user_id=user_id,
            kind=TaskKind.raw,
            title=title,
            brief_text=brief_text,
            video_format=video_format,
        )
        session.add(task)
        await session.flush()

        if file_id and asset_kind:
            bot = message.bot
            file = await bot.get_file(file_id)
            file_bytes = await bot.download_file(file.file_path)
            s3_key = f"tasks/{task.id}/source_{asset_kind.value}{_ext(mime)}"
            storage.put(settings.s3_bucket_raw, s3_key, file_bytes.read(), mime)
            asset = Asset(task_id=task.id, kind=asset_kind, s3_key=s3_key, mime=mime)
            session.add(asset)
            await session.flush()
            task.source_asset_id = asset.id

        task_id = task.id

    await enqueue_task(task_id)
    await message.answer(
        f"✅ Задача <b>#{task_id}</b> принята в работу\n"
        f"<b>{escape(title)}</b>\n\n"
        f"🎬 Формат: <b>{format_label(video_format)}</b>\n"
        f"🕓 Статус: <i>в очереди</i>\n"
        f"🔎 Следить: <code>/status {task_id}</code>",
        parse_mode="HTML",
    )


def _ext(mime: str) -> str:
    return {
        "audio/ogg": ".ogg",
        "audio/mpeg": ".mp3",
        "video/mp4": ".mp4",
        "text/plain": ".txt",
    }.get(mime, "")


@router.message(NewTaskFSM.waiting_answers)
async def fsm_answers(message: Message, state: FSMContext) -> None:
    answers = (message.text or "").strip()
    if not answers:
        await message.answer("⚠️ Ответьте текстом — или нажмите «Пропустить».")
        return
    data = await state.get_data()

    # Сотрудник может не знать ответа и спросить в ответ — отвечаем по базе
    # знаний и повторяем свои вопросы, оставаясь в том же шаге.
    reply = await triage_reply(list(data["questions"]), answers)
    if reply:
        body = "\n".join(f"{i + 1}. {q}" for i, q in enumerate(data["questions"]))
        await message.answer(
            f"{reply}\n\n———\nТеперь вернёмся к задаче:\n\n{body}",
            reply_markup=skip_keyboard())
        return

    await state.clear()
    brief = merge_answers(str(data["brief"]), list(data["questions"]), answers)
    await _create_and_start(message, message.from_user, str(data["title"]),
                            VideoFormat(str(data["video_format"])), brief)


@router.callback_query(SkipCallback.filter(), NewTaskFSM.waiting_answers)
async def fsm_skip(query: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    await state.clear()
    await query.answer("Снимаю как есть")
    if query.message:
        await query.message.edit_reply_markup(reply_markup=None)
        await _create_and_start(query.message, query.from_user, str(data["title"]),
                                VideoFormat(str(data["video_format"])), str(data["brief"]))
