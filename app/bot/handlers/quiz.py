"""Прохождение теста в боте: по ссылке под роликом.

Заказчик: под каждым видео должен быть тест, чтобы сотрудники закрепляли
результат. Внешняя платформа MOTIVITY пока не подключена, поэтому тест проходят
здесь же: ссылка из группы открывает бота и сразу начинает вопросы.

Ссылка ведёт в ЛИЧНЫЙ чат с ботом, а не в группу — иначе ответы одного видны
остальным и тест теряет смысл.
"""
from __future__ import annotations

from html import escape

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, Message, User
from loguru import logger

from app import quiz
from app.bot.keyboards import (
    QUIZ_LETTERS,
    QuizCallback,
    QuizStartCallback,
    quiz_again_keyboard,
    quiz_keyboard,
)
from app.config import settings

router = Router()

def _letter(i: int) -> str:
    return QUIZ_LETTERS[i] if i < len(QUIZ_LETTERS) else str(i + 1)


def _question_text(title: str, shown: quiz.Shown) -> str:
    lines = [f"📝 <b>{escape(title)}</b>",
             f"Вопрос {shown.index + 1} из {shown.total}\n",
             f"<b>{escape(shown.text)}</b>\n"]
    lines += [f"<b>{_letter(i)}.</b> {escape(option)}"
              for i, option in enumerate(shown.options)]
    return "\n".join(lines)


async def _ask(chat: Message, task_id: int, attempt_id: int) -> bool:
    """Показывает текущий вопрос. False — неотвеченных вопросов не осталось."""
    shown = await quiz.current_question(attempt_id)
    if shown is None:
        return False
    await chat.answer(
        _question_text(await quiz.lesson_title(task_id), shown),
        parse_mode="HTML",
        reply_markup=quiz_keyboard(attempt_id, shown.index, len(shown.options)),
    )
    return True


def _finish_text(verdict: quiz.Verdict) -> str:
    need = quiz.pass_mark(verdict.total)
    head = "✅ <b>Тест сдан</b>" if verdict.passed else "🔁 <b>Тест не сдан</b>"
    tail = ("Приём закреплён — можно применять на встрече." if verdict.passed else
            f"Для зачёта нужно {need} верных из {verdict.total}. "
            "Пересмотрите урок и пройдите заново — попытки не ограничены.")
    return f"{head}\n\nВерных ответов: <b>{verdict.score}</b> из {verdict.total}\n\n{tail}"


async def start_test(chat: Message, user: User, task_id: int) -> None:
    """Начало или продолжение теста.

    `chat` — куда писать, `user` — кто отвечает. Разделены потому, что у
    сообщения под кнопкой автор — сам бот, и брать сотрудника оттуда нельзя.
    """
    total = len(await quiz.questions_of(task_id))
    if not total:
        await chat.answer(
            "📝 К этому уроку теста пока нет.\n"
            "Тест появляется вместе с роликом — у снятых раньше его может не быть.")
        return

    attempt_id, resumed = await quiz.open_attempt(
        task_id, user.id, username=user.username or "", full_name=user.full_name or "")
    if not attempt_id:
        await chat.answer("📝 Тест к этому уроку недоступен.")
        return

    title = await quiz.lesson_title(task_id)
    if resumed:
        await chat.answer(f"↩️ Продолжаем тест «{escape(title)}» с того же места.",
                          parse_mode="HTML")
    else:
        await chat.answer(
            f"📝 <b>Тест по уроку «{escape(title)}»</b>\n\n"
            f"Вопросов: {total}. Для зачёта нужно {quiz.pass_mark(total)} верных.\n"
            "Отвечайте кнопками — после каждого ответа скажу, как правильно и почему.",
            parse_mode="HTML")

    if not await _ask(chat, task_id, attempt_id):
        await chat.answer("Этот тест вы уже прошли.",
                          reply_markup=quiz_again_keyboard(task_id))


@router.message(CommandStart(deep_link=True, magic=F.args.startswith(quiz.LINK_PREFIX)))
async def cmd_start_test(message: Message, command: CommandObject) -> None:
    """Ссылка из группы: t.me/бот?start=test29.

    Фильтр по началу нагрузки обязателен: без него этот обработчик съедал бы
    любые ссылки с параметром, включая чужие.
    """
    task_id = quiz.parse_payload(command.args or "")
    if task_id is None or message.from_user is None:
        return
    logger.info("quiz: сотрудник {} открыл тест урока {}", message.from_user.id, task_id)
    await start_test(message, message.from_user, task_id)


@router.message(Command("test"))
async def cmd_test(message: Message, command: CommandObject) -> None:
    """/test 29 — пройти тест по номеру урока, без ссылки."""
    arg = (command.args or "").strip()
    if not arg.isdigit() or message.from_user is None:
        await message.answer("Укажите номер урока: <code>/test 29</code>", parse_mode="HTML")
        return
    await start_test(message, message.from_user, int(arg))


@router.callback_query(QuizStartCallback.filter())
async def cb_again(query: CallbackQuery, callback_data: QuizStartCallback) -> None:
    await query.answer()
    if query.message is None or query.from_user is None:
        return
    await start_test(query.message, query.from_user, callback_data.task_id)


@router.callback_query(QuizCallback.filter())
async def cb_answer(query: CallbackQuery, callback_data: QuizCallback) -> None:
    verdict = await quiz.answer(callback_data.attempt_id, callback_data.index,
                                callback_data.picked)
    if not verdict.accepted:
        await query.answer("На этот вопрос вы уже ответили")
        return
    await query.answer("Верно!" if verdict.correct else "Мимо")
    if query.message is None:
        return

    body = ["✅ <b>Верно</b>" if verdict.correct else "❌ <b>Неверно</b>"]
    if not verdict.correct:
        body.append(f"Правильно: <i>{escape(verdict.right_option)}</i>")
    if verdict.why:
        body.append(f"\n{escape(verdict.why)}")
    # Снимаем кнопки у отвеченного вопроса: иначе по нему нажимают ещё раз.
    try:
        await query.message.edit_reply_markup(reply_markup=None)
    except Exception as exc:  # noqa: BLE001 — сообщение могли удалить
        logger.debug("quiz: кнопки не убрались ({})", str(exc)[:80])
    await query.message.answer("\n".join(body), parse_mode="HTML")

    task_id = await quiz.task_of_attempt(callback_data.attempt_id)
    if verdict.done:
        await query.message.answer(_finish_text(verdict), parse_mode="HTML",
                                   reply_markup=quiz_again_keyboard(task_id))
        logger.info("quiz: попытка {} закрыта — {} из {}, зачёт: {}",
                    callback_data.attempt_id, verdict.score, verdict.total, verdict.passed)
        return
    await _ask(query.message, task_id, callback_data.attempt_id)


@router.message(Command("results"))
async def cmd_results(message: Message, command: CommandObject) -> None:
    """/results 29 — кто прошёл тест и с каким результатом.

    Список допущенных закрытый (см. `results_viewers`): успеваемость сотрудников
    видят только руководители, названные заказчиком. Команду не показываем в
    меню бота вовсе — иначе остальные её видят и жмут.
    """
    if message.from_user is None or not settings.may_see_results(message.from_user.username):
        logger.info("quiz: результаты запросил {} (@{}) — не в списке",
                    message.from_user.id if message.from_user else "?",
                    (message.from_user.username if message.from_user else "") or "без имени")
        # Отвечаем как на незнакомую команду: кто не допущен, тот и не узнает,
        # что она существует.
        return
    arg = (command.args or "").strip()
    if not arg.isdigit():
        await message.answer("Укажите номер урока: <code>/results 29</code>",
                             parse_mode="HTML")
        return

    task_id = int(arg)
    rows = await quiz.results(task_id)
    if not rows:
        await message.answer(f"📊 По уроку #{task_id} тест пока никто не проходил.")
        return

    title = await quiz.lesson_title(task_id)
    lines = [f"📊 <b>Тест «{escape(title)}»</b>",
             f"Прошли: {len(rows)}, сдали: {sum(1 for r in rows if r.passed)}\n"]
    lines += [f"{'✅' if r.passed else '❌'} {escape(r.who)} — {r.score}/{r.total}"
              for r in rows]
    await message.answer("\n".join(lines), parse_mode="HTML")


@router.message(Command("mytests"))
async def cmd_my(message: Message) -> None:
    """Свои результаты — сотруднику, без чужих."""
    if message.from_user is None:
        return
    rows = await quiz.my_results(message.from_user.id)
    if not rows:
        await message.answer("📝 Вы пока не проходили тесты. "
                             "Ссылка на тест есть под каждым уроком.")
        return
    lines = ["📝 <b>Ваши тесты</b>\n"]
    lines += [f"{'✅' if passed else '❌'} #{task_id} {escape(title)} — {score}/{total}"
              for task_id, title, score, total, passed in rows]
    await message.answer("\n".join(lines), parse_mode="HTML")
