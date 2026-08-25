"""Отметки о пройденных этапах: запись в базу + сообщение автору задачи.

Две вещи, которые заказчик просил на созвоне, закрываются одним вызовом:
панель на сервере читает записи из базы, а человек получает строку в бот.
Раньше бот молчал до самого конца, и было непонятно, идёт ли работа вообще.
"""
from __future__ import annotations

from sqlalchemy import select

from app.db.models import Asset, AssetKind
from app.db.session import get_session
from app.publish.progress import notify


async def mark(
    task_id: int | None,
    kind: AssetKind,
    key: str,
    meta: dict | None = None,
    say: str | None = None,
) -> None:
    """Отметка об этапе. `say` — то, что увидит человек.

    Про уже отмеченный этап человеку НЕ пишем второй раз. Незавершённую задачу
    очередь возвращает воркеру после перезапуска, и он проходит начало заново по
    кэшу — без этой проверки заказчик получает те же строки по второму кругу
    (поймали на живом прогоне).
    """
    if task_id is None:      # ручной прогон через scripts/gen.py — базы нет
        return
    async with get_session() as session:
        seen = (await session.execute(
            select(Asset.id).where(Asset.task_id == task_id, Asset.s3_key == key).limit(1)
        )).scalar_one_or_none()
        if seen is None:
            session.add(Asset(
                task_id=task_id, kind=kind, s3_key=key,
                mime="application/x-progress", meta_json=meta or {},
            ))
    if say and seen is None:
        await notify(task_id, say)
