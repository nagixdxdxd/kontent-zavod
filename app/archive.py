"""Архив готовых роликов: найти уже снятое вместо новой получасовой сборки.

Заказчик на созвоне: «если ролик про это уже сняли — человек должен получить
его сразу, а не ждать тридцать минут». Поэтому ищем по заголовку и заданию
готовых задач и отдаём файл из хранилища.

Поиск нарочно без модели: слова обрезаем до основы (русские окончания
отбрасываем длиной), считаем перекрытие. Это работает офлайн, ничего не стоит
и не выдумывает совпадений там, где их нет.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.db.models import Asset, AssetKind, Task, TaskStatus
from app.db.session import get_session

# Статусы, в которых ролик уже собран.
READY = (TaskStatus.review, TaskStatus.approved, TaskStatus.published)

_STOP = {
    "как", "что", "чем", "это", "для", "про", "при", "или", "если", "надо", "нужно",
    "быть", "есть", "они", "она", "оно", "мне", "нам", "them", "the", "and",
    "видео", "ролик", "урок", "сделай", "сними", "покажи", "расскажи",
}
_WORD = re.compile(r"[а-яёa-z0-9]+", re.IGNORECASE)


def stems(text: str) -> set[str]:
    """Слова длиннее трёх букв, обрезанные до основы."""
    out = set()
    for w in _WORD.findall((text or "").lower()):
        if len(w) < 4 or w in _STOP:
            continue
        out.add(w[:6])          # «возражения»/«возражение» → «возраж»
    return out


@dataclass
class Hit:
    task_id: int
    title: str
    video_format: str
    s3_key: str
    size_bytes: int
    score: float


def _score(query: set[str], title: str, brief: str) -> float:
    if not query:
        return 0.0
    title_s, brief_s = stems(title), stems(brief)
    hit = len(query & title_s) * 2 + len(query & brief_s)
    return round(hit / (len(query) * 2), 3)


async def search(query: str, limit: int = 5, min_score: float = 0.15) -> list[Hit]:
    """Готовые ролики, подходящие под запрос. Пустой запрос — просто последние."""
    q = stems(query)
    async with get_session() as session:
        stmt = (
            select(Task)
            .options(selectinload(Task.assets))
            .where(Task.status.in_(READY))
            .order_by(Task.created_at.desc())
            .limit(120)
        )
        tasks = (await session.execute(stmt)).scalars().all()

        hits: list[Hit] = []
        for t in tasks:
            render = next((a for a in sorted(t.assets, key=lambda a: a.created_at, reverse=True)
                           if a.kind == AssetKind.render), None)
            if render is None:
                continue
            score = _score(q, t.title, t.brief_text or "") if q else 1.0
            if q and score < min_score:
                continue
            hits.append(Hit(
                task_id=t.id, title=t.title,
                video_format=t.video_format.value if t.video_format else "",
                s3_key=render.s3_key,
                size_bytes=int((render.meta_json or {}).get("size_bytes") or 0),
                score=score,
            ))

    hits.sort(key=lambda h: (-h.score, -h.task_id))
    return hits[:limit]


async def render_key(task_id: int) -> str | None:
    async with get_session() as session:
        return (await session.execute(
            select(Asset.s3_key)
            .where(Asset.task_id == task_id, Asset.kind == AssetKind.render)
            .order_by(Asset.created_at.desc()).limit(1)
        )).scalar_one_or_none()
