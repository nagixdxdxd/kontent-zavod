"""Тест к уже снятому уроку: добрать вопросы задним числом.

Новые ролики получают тест сами, в конвейере. Этот скрипт — для тех, что сняты
раньше: берёт сохранённый сценарий задачи и составляет по нему вопросы.

    python -m scripts.make_quiz 29 [ещё id …]
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from sqlalchemy import select

from app.db.models import Asset, AssetKind, Task
from app.db.session import get_session
from app.quiz import ensure_test, questions_of


def _script_from_plan(raw: str) -> str:
    """Текст урока из сохранённого плана.

    План у форматов разный: у «истории» это список планов с закадровым текстом,
    у «диалога» — реплики. Берём любое поле, где лежит речь, — тесту нужен
    смысл урока, а не его структура.
    """
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return raw.strip()

    items = data if isinstance(data, list) else data.get("shots") or data.get("turns") or []
    lines = []
    for i, item in enumerate(items, 1):
        if not isinstance(item, dict):
            continue
        said = (item.get("say") or item.get("voice") or item.get("text")
                or item.get("line") or "").strip()
        who = (item.get("who") or "").strip()
        if said:
            lines.append(f"{i}. {who + ': ' if who else ''}{said}")
    return "\n".join(lines)


async def one(task_id: int) -> None:
    async with get_session() as session:
        task = await session.get(Task, task_id)
        if task is None:
            print(f"#{task_id}: задачи нет")
            return
        plan = (
            await session.execute(
                select(Asset)
                .where(Asset.task_id == task_id, Asset.kind == AssetKind.script)
                .order_by(Asset.created_at.desc())
                .limit(1)
            )
        ).scalars().first()

    script = ""
    if plan is not None:
        path = Path(plan.s3_key)
        if path.exists():
            script = _script_from_plan(path.read_text("utf-8"))
    if not script:
        # Сценарий не сохранился на диске — работаем по заданию: хуже, но лучше,
        # чем урок без теста.
        script = (task.brief_text or task.title or "").strip()
        print(f"#{task_id}: сценарий не найден, беру задание ({len(script)} знаков)")

    made = await ensure_test(task_id, task.title, script)
    print(f"#{task_id} «{task.title[:50]}» — вопросов: {made}")
    for q in await questions_of(task_id):
        right = q.options[q.correct] if 0 <= q.correct < len(q.options) else "?"
        print(f"   • {q.text}\n     верно: {right}")


async def main(ids: list[int]) -> None:
    for task_id in ids:
        await one(task_id)


if __name__ == "__main__":
    asyncio.run(main([int(a) for a in sys.argv[1:]] or [29]))
