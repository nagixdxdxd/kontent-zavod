from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message
from sqlalchemy import select

from app.bot.labels import formats_help
from app.config import settings
from app.db.models import User, UserRole
from app.db.session import get_session

router = Router()


@router.message(Command("start", "help"))
async def cmd_start(message: Message) -> None:
    if message.from_user is None:
        return

    async with get_session() as session:
        user = (
            await session.execute(select(User).where(User.tg_id == message.from_user.id))
        ).scalar_one_or_none()

        if user is None:
            role = UserRole.admin if message.from_user.id in settings.admin_ids else UserRole.operator
            user = User(
                tg_id=message.from_user.id,
                username=message.from_user.username,
                role=role,
            )
            session.add(user)

    is_admin = message.from_user.id in settings.admin_ids
    role_line = "🛠 Роль: <b>администратор</b>\n\n" if is_admin else ""

    await message.answer(
        "👋 Привет! Это <b>Контент-завод</b> — фабрика коротких учебных роликов "
        "<b>WTO</b>.\n\n"
        f"{role_line}"
        "Пришли задачу или готовый сценарий — соберу ролик с озвучкой, "
        "проведу через проверку и опубликую.\n\n"
        "<b>Форматы роликов</b> — спрошу при создании задачи:\n"
        f"{formats_help()}\n\n"
        "<b>Команды</b>\n"
        "📝 /new — новая задача (текст, голос, видео или документ)\n"
        "✍️ /draft <i>текст</i> — задача с готовым сценарием\n"
        "🎬 /format <i>id</i> — сменить формат задачи, пока она не в работе\n"
        "💬 /ask <i>вопрос</i> — быстрый ответ по продукту, без ролика\n"
        "💳 /balance — остатки на счетах\n"
        "📋 /queue — очередь последних задач\n"
        "🔎 /status <i>id</i> — статус конкретной задачи\n"
        "🔁 /retry <i>id</i> — продолжить остановленную задачу с места остановки\n"
        "🗂 /archive <i>запрос</i> — готовый ролик из архива, сразу\n"
        "📝 /test <i>id</i> — пройти тест по уроку и закрепить приём\n"
        "📊 /mytests — свои результаты по тестам\n\n"
        "💡 Команды также доступны по кнопке <b>«Меню»</b> слева от поля ввода.",
        parse_mode="HTML",
    )
