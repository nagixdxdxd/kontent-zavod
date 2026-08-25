from __future__ import annotations

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder


class ReviewCallback(CallbackData, prefix="review"):
    task_id: int
    verdict: str  # approved | rework | rejected


class FormatCallback(CallbackData, prefix="format"):
    """Выбор формата для уже заведённой задачи."""

    task_id: int
    video_format: str  # story | dialog


class NewFormatCallback(CallbackData, prefix="nfmt"):
    """Выбор формата в мастере /new, когда задачи ещё нет."""

    video_format: str  # story | dialog


_BUTTONS = (
    ("story", "🎞 История · закадровый голос"),
    ("dialog", "🗣 Диалог · герои говорят"),
)


def format_keyboard(task_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for value, text in _BUTTONS:
        builder.row(InlineKeyboardButton(
            text=text,
            callback_data=FormatCallback(task_id=task_id, video_format=value).pack(),
        ))
    return builder.as_markup()


def new_format_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for value, text in _BUTTONS:
        builder.row(InlineKeyboardButton(
            text=text, callback_data=NewFormatCallback(video_format=value).pack(),
        ))
    return builder.as_markup()


def review_keyboard(task_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(
            text="✅ Принять",
            callback_data=ReviewCallback(task_id=task_id, verdict="approved").pack(),
        ),
        InlineKeyboardButton(
            text="✏️ Доработать",
            callback_data=ReviewCallback(task_id=task_id, verdict="rework").pack(),
        ),
        InlineKeyboardButton(
            text="❌ Отклонить",
            callback_data=ReviewCallback(task_id=task_id, verdict="rejected").pack(),
        ),
    )
    return builder.as_markup()


class ScriptCallback(CallbackData, prefix="script"):
    """Что автор решил по написанному сценарию."""

    task_id: int
    verdict: str  # go | rework | drop


def script_keyboard(task_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text="✅ Снимаем",
        callback_data=ScriptCallback(task_id=task_id, verdict="go").pack()))
    builder.row(
        InlineKeyboardButton(
            text="✏️ Переписать",
            callback_data=ScriptCallback(task_id=task_id, verdict="rework").pack()),
        InlineKeyboardButton(
            text="❌ Отменить",
            callback_data=ScriptCallback(task_id=task_id, verdict="drop").pack()),
    )
    return builder.as_markup()


class ArchiveCallback(CallbackData, prefix="arch"):
    """Прислать готовый ролик из архива."""

    task_id: int


def archive_keyboard(items: list[tuple[int, str]]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for task_id, title in items:
        builder.row(InlineKeyboardButton(
            text=f"▶ #{task_id} · {title[:38]}",
            callback_data=ArchiveCallback(task_id=task_id).pack()))
    return builder.as_markup()


class SkipCallback(CallbackData, prefix="skip"):
    """Сотрудник не хочет отвечать на уточнения — снимаем как есть."""

    what: str = "answers"


def skip_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text="↷ Пропустить и снимать как есть",
        callback_data=SkipCallback().pack()))
    return builder.as_markup()


class QuizCallback(CallbackData, prefix="quiz"):
    """Ответ сотрудника на вопрос теста.

    Передаём номера, а не текст: в callback у Телеграма 64 байта, вариант ответа
    туда не влезает, а номер влезает всегда.
    """

    attempt_id: int
    index: int
    picked: int


class QuizStartCallback(CallbackData, prefix="quizgo"):
    """Начать тест заново после уже пройденного."""

    task_id: int


# Буквы для вариантов: в кнопке короткая метка, сам текст — в сообщении.
# Длинный вариант в кнопке Телеграм обрезает, и человек выбирает вслепую.
QUIZ_LETTERS = ("А", "Б", "В", "Г", "Д")


def quiz_keyboard(attempt_id: int, index: int, count: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    row = [InlineKeyboardButton(
        text=QUIZ_LETTERS[i] if i < len(QUIZ_LETTERS) else str(i + 1),
        callback_data=QuizCallback(attempt_id=attempt_id, index=index, picked=i).pack(),
    ) for i in range(count)]
    builder.row(*row)
    return builder.as_markup()


def quiz_again_keyboard(task_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text="🔁 Пройти заново",
        callback_data=QuizStartCallback(task_id=task_id).pack()))
    return builder.as_markup()
