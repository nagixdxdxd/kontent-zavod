"""Проверка, что две задачи идут одновременно, а не в очереди по одной.

Заказчик спрашивал: «а если несколько человек заведут задачи сразу — будут
стоять в очереди?». Скрипт заводит две задачи на служебного пользователя
(tg_id=0, живому человеку ничего не приходит) и смотрит, как воркер их ведёт.
Обе останавливаются на согласовании сценария — деньги за видео не тратятся.

    docker compose exec app python -m scripts.parallel_check
"""
from __future__ import annotations

import asyncio

from sqlalchemy import select

from app.db.models import Task, TaskKind, User, VideoFormat
from app.db.session import get_session
from app.queue.tasks import enqueue_task

BRIEFS = [
    ("Проверка параллели · возражение «дорого»",
     "Управляющая лаунжа говорит, что наш табак дороже привычного, и отказывается брать. "
     "Нужен ролик, как ответить на это возражение через себестоимость чаши и возврат гостя."),
    ("Проверка параллели · ферментация",
     "Клиент спрашивает, чем наш лист отличается от дешёвого. Нужен ролик про ферментацию "
     "и почему это слышно в чаше."),
]


async def main() -> None:
    async with get_session() as session:
        user = (await session.execute(
            select(User).where(User.tg_id == 0).limit(1))).scalar_one_or_none()
        if user is None:
            user = User(tg_id=0, username="parallel-check")
            session.add(user)
            await session.flush()
        user_id = user.id

        ids = []
        for title, brief in BRIEFS:
            task = Task(created_by_user_id=user_id, kind=TaskKind.raw, title=title,
                        brief_text=brief, video_format=VideoFormat.story)
            session.add(task)
            await session.flush()
            ids.append(task.id)

    for task_id in ids:
        await enqueue_task(task_id)
    print("заведены задачи:", ids)


if __name__ == "__main__":
    asyncio.run(main())
