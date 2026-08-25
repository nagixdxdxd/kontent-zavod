"""Кто пользуется ботом.

Раньше запись о человеке заводилась ТОЛЬКО командой /start, и любой, кто попал
в бота иначе, упирался в «сначала выполни /start» уже после того, как ввёл
заголовок и описание. На созвоне это поймали двое: мастер сбрасывался, задачу
приходилось заводить заново, и у одного из-за повтора ушла лишняя генерация,
то есть лишние деньги.
"""
from __future__ import annotations

from aiogram.types import User as TgUser
from sqlalchemy import select

from app.config import settings
from app.db.models import User, UserRole
from app.db.session import get_session


async def ensure_user(tg_user: TgUser) -> int:
    """Находит человека или заводит его молча. Возвращает внутренний id."""
    async with get_session() as session:
        user = (await session.execute(
            select(User).where(User.tg_id == tg_user.id)
        )).scalar_one_or_none()
        if user is None:
            user = User(
                tg_id=tg_user.id,
                username=tg_user.username,
                role=(UserRole.admin if tg_user.id in settings.admin_ids
                      else UserRole.operator),
            )
            session.add(user)
            await session.flush()
        elif tg_user.username and user.username != tg_user.username:
            user.username = tg_user.username
        return user.id
