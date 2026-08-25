"""Тест к уроку: хранение вопросов, ход попытки, подсчёт результата.

Составление вопросов — в `app/agents/quiz.py`, показ и кнопки — в
`app/bot/handlers/quiz.py`. Здесь вся работа с базой, чтобы её можно было
проверить без Телеграма.

Почему ход попытки живёт в базе, а не в памяти бота: бот перезапускается на
каждом деплое, а сотрудник в этот момент на третьем вопросе. И порядок
вариантов у каждого свой — сверять ответ иначе не с чем.
"""
from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import UTC, datetime

from loguru import logger
from sqlalchemy import select

from app.agents.quiz import Question, make_test
from app.config import settings
from app.db.models import LessonTest, Task, TestAttempt
from app.db.session import get_session


@dataclass
class Shown:
    """Вопрос в том виде, в каком его увидел сотрудник."""

    index: int          # номер вопроса, с нуля
    total: int
    text: str
    options: list[str]  # уже перемешанные
    order: list[int]    # какой исходный вариант стоит на каком месте


# Полезная нагрузка ссылки: t.me/бот?start=test29
LINK_PREFIX = "test"


def deep_link_payload(task_id: int) -> str:
    return f"{LINK_PREFIX}{task_id}"


def parse_payload(payload: str) -> int | None:
    """Номер урока из ссылки. None — ссылка не про тест."""
    text = (payload or "").strip()
    if not text.startswith(LINK_PREFIX):
        return None
    tail = text[len(LINK_PREFIX):]
    return int(tail) if tail.isdigit() else None


def pass_mark(total: int) -> int:
    """Сколько верных нужно, чтобы зачесть. Округляем ВВЕРХ.

    На пяти вопросах и пороге 70% это 4 из 5: три из пяти — угадывание.
    """
    if total <= 0:
        return 0
    need = -(-total * settings.quiz_pass_percent // 100)
    return max(1, min(total, need))


async def save_test(task_id: int, questions: list[Question]) -> int:
    """Кладёт вопросы к задаче. Повторный вызов НЕ перезаписывает готовый тест."""
    if not questions:
        return 0
    async with get_session() as session:
        exists = (
            await session.execute(select(LessonTest).where(LessonTest.task_id == task_id))
        ).scalar_one_or_none()
        if exists is not None:
            return len(exists.questions_json.get("items") or [])
        session.add(LessonTest(
            task_id=task_id,
            questions_json={"items": [q.as_dict() for q in questions]},
        ))
    logger.info("quiz: тест к задаче {} сохранён, вопросов {}", task_id, len(questions))
    return len(questions)


async def ensure_test(task_id: int, title: str, script: str, *, count: int | None = None) -> int:
    """Тест к уроку: берём готовый или составляем. Возвращает число вопросов.

    Вызывается из конвейера сразу после сборки ролика — там сценарий ещё на
    руках. Ошибки не выбрасываем: тест не должен ронять уже снятый ролик.
    """
    async with get_session() as session:
        exists = (
            await session.execute(select(LessonTest).where(LessonTest.task_id == task_id))
        ).scalar_one_or_none()
        if exists is not None:
            return len(exists.questions_json.get("items") or [])

    try:
        questions = await make_test(title, script, count=count or settings.quiz_questions)
    except Exception as exc:  # noqa: BLE001 — ролик важнее теста
        logger.warning("quiz: тест к задаче {} не составился ({})", task_id, str(exc)[:160])
        return 0
    return await save_test(task_id, questions)


async def questions_of(task_id: int) -> list[Question]:
    async with get_session() as session:
        row = (
            await session.execute(select(LessonTest).where(LessonTest.task_id == task_id))
        ).scalar_one_or_none()
    if row is None:
        return []
    return [Question.from_dict(item) for item in (row.questions_json.get("items") or [])]


async def lesson_title(task_id: int) -> str:
    async with get_session() as session:
        task = await session.get(Task, task_id)
    return task.title if task else f"Урок #{task_id}"


async def open_attempt(task_id: int, tg_id: int, *, username: str = "",
                       full_name: str = "") -> tuple[int, bool]:
    """Начатая попытка сотрудника: (id, продолжаем ли начатую ранее).

    Незаконченную попытку ПРОДОЛЖАЕМ, а не начинаем заново: человек мог
    отвлечься или попасть на перезапуск бота, и терять его ответы незачем.
    """
    total = len(await questions_of(task_id))
    if not total:
        return 0, False

    async with get_session() as session:
        started = (
            await session.execute(
                select(TestAttempt)
                .where(TestAttempt.task_id == task_id, TestAttempt.tg_id == tg_id,
                       TestAttempt.finished_at.is_(None))
                .order_by(TestAttempt.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if started is not None:
            return started.id, True

        # Порядок вариантов свой на каждую попытку: иначе верный ответ стоит на
        # одном месте, и его запоминают вместо приёма.
        answers = []
        for q in await questions_of(task_id):
            order = list(range(len(q.options)))
            random.shuffle(order)
            answers.append({"order": order, "picked": None})
        attempt = TestAttempt(
            task_id=task_id, tg_id=tg_id, username=username[:64] or None,
            full_name=full_name[:128] or None, answers_json={"items": answers}, total=total,
        )
        session.add(attempt)
        await session.flush()
        return attempt.id, False


async def current_question(attempt_id: int) -> Shown | None:
    """Первый неотвеченный вопрос попытки. None — все отвечены."""
    async with get_session() as session:
        attempt = await session.get(TestAttempt, attempt_id)
        if attempt is None:
            return None
        items = attempt.answers_json.get("items") or []
        task_id = attempt.task_id

    asked = await questions_of(task_id)
    for i, item in enumerate(items):
        if item.get("picked") is None and i < len(asked):
            order = [int(v) for v in item.get("order") or range(len(asked[i].options))]
            return Shown(index=i, total=len(asked), text=asked[i].text,
                         options=[asked[i].options[o] for o in order], order=order)
    return None


@dataclass
class Verdict:
    accepted: bool          # ответ принят (а не повторное нажатие по старой кнопке)
    correct: bool
    why: str
    right_option: str
    done: bool              # вопросов больше нет
    score: int
    total: int
    passed: bool


async def answer(attempt_id: int, index: int, picked: int) -> Verdict:
    """Принимает ответ на вопрос `index` (в порядке, который видел сотрудник).

    Повторное нажатие по той же кнопке игнорируем: Телеграм оставляет старые
    сообщения на месте, и по ним можно нажать второй раз или вернуться назад —
    иначе один вопрос уходил бы в зачёт дважды.
    """
    async with get_session() as session:
        attempt = await session.get(TestAttempt, attempt_id)
        if attempt is None:
            return Verdict(False, False, "", "", True, 0, 0, False)
        items = list(attempt.answers_json.get("items") or [])
        task_id = attempt.task_id
        already = not (0 <= index < len(items)) or items[index].get("picked") is not None

    asked = await questions_of(task_id)
    score_now = sum(1 for i in items if i.get("correct"))
    if already or index >= len(asked):
        done = bool(items) and all(i.get("picked") is not None for i in items)
        return Verdict(accepted=False, correct=False, why="", right_option="", done=done,
                       score=score_now, total=len(asked),
                       passed=score_now >= pass_mark(len(asked)))

    q = asked[index]
    order = [int(v) for v in items[index].get("order") or range(len(q.options))]
    if not 0 <= picked < len(order):
        return Verdict(False, False, "", "", False, 0, len(asked), False)

    chosen = order[picked]
    correct = chosen == q.correct
    items[index] = {"order": order, "picked": picked, "chosen": chosen, "correct": correct}
    done = all(i.get("picked") is not None for i in items)
    score = sum(1 for i in items if i.get("correct"))
    need = pass_mark(len(asked))

    async with get_session() as session:
        attempt = await session.get(TestAttempt, attempt_id)
        attempt.answers_json = {"items": items}
        attempt.score = score
        attempt.total = len(asked)
        if done:
            attempt.passed = score >= need
            attempt.finished_at = datetime.now(UTC)

    return Verdict(accepted=True, correct=correct, why=q.why,
                   right_option=q.options[q.correct], done=done,
                   score=score, total=len(asked), passed=score >= need)


async def task_of_attempt(attempt_id: int) -> int:
    async with get_session() as session:
        attempt = await session.get(TestAttempt, attempt_id)
    return attempt.task_id if attempt else 0


async def my_results(tg_id: int) -> list[tuple[int, str, int, int, bool]]:
    """Свои результаты сотруднику: (урок, название, верных, всего, зачёт).

    По одной, лучшей попытке на урок — иначе список растёт от каждой пересдачи.
    """
    async with get_session() as session:
        attempts = (
            await session.execute(
                select(TestAttempt)
                .where(TestAttempt.tg_id == tg_id, TestAttempt.finished_at.is_not(None))
                .order_by(TestAttempt.id.asc())
            )
        ).scalars().all()
        best: dict[int, TestAttempt] = {}
        for a in attempts:
            seen = best.get(a.task_id)
            if seen is None or a.score > seen.score:
                best[a.task_id] = a
        out = []
        for task_id, a in sorted(best.items()):
            task = await session.get(Task, task_id)
            out.append((task_id, task.title if task else f"Урок #{task_id}",
                        a.score, a.total, bool(a.passed)))
    return out


@dataclass
class Row:
    tg_id: int
    who: str
    score: int
    total: int
    passed: bool
    finished_at: datetime | None


async def results(task_id: int) -> list[Row]:
    """Итоги по уроку: по одной, ЛУЧШЕЙ попытке на человека.

    Перепройти тест можно — и это правильно, для этого он и нужен. В сводке
    показываем лучший результат, иначе видно только последнюю случайность.
    """
    async with get_session() as session:
        attempts = (
            await session.execute(
                select(TestAttempt)
                .where(TestAttempt.task_id == task_id, TestAttempt.finished_at.is_not(None))
                .order_by(TestAttempt.id.asc())
            )
        ).scalars().all()

    best: dict[int, Row] = {}
    for a in attempts:
        who = a.full_name or (f"@{a.username}" if a.username else str(a.tg_id))
        row = Row(a.tg_id, who, a.score, a.total, bool(a.passed), a.finished_at)
        seen = best.get(a.tg_id)
        if seen is None or row.score > seen.score:
            best[a.tg_id] = row
    return sorted(best.values(), key=lambda r: (-r.score, r.who))
