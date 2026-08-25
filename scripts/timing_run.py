"""Замер: сколько по времени делается ролик от задания до готового файла.

Заводит одну задачу со СРАЗУ утверждённым сценарием (иначе сборка встанет на
согласовании и замер не про машину, а про то, как быстро человек нажал кнопку)
и ставит её в очередь. Разбивку по этапам потом читаем по времени активов.

    docker compose exec app python -m scripts.timing_run dialog|story
"""
from __future__ import annotations

import asyncio
import sys

from sqlalchemy import select

from app.db.models import Task, TaskKind, User, VideoFormat
from app.db.session import get_session
from app.queue.tasks import enqueue_task

TITLE = "Замер времени · возражение «дорого»"
BRIEF = (
    "Управляющая сетевого лаунжа отказалась брать линейку: говорит, что наш табак "
    "дороже привычного и гости не заметят разницы. До этого была дегустация, чаша "
    "ей понравилась. Нужен ролик, как отвечать на это возражение через себестоимость "
    "одной чаши и возврат гостя."
)


async def main(fmt: str) -> None:
    async with get_session() as session:
        user = (await session.execute(
            select(User).where(User.tg_id == 0).limit(1))).scalar_one_or_none()
        if user is None:
            user = User(tg_id=0, username="timing")
            session.add(user)
            await session.flush()
        task = Task(
            created_by_user_id=user.id, kind=TaskKind.raw, title=f"{TITLE} · {fmt}",
            brief_text=BRIEF, video_format=VideoFormat(fmt), script_approved=True,
        )
        session.add(task)
        await session.flush()
        task_id = task.id

    await enqueue_task(task_id)
    print("задача", task_id, "формат", fmt)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "dialog"))
