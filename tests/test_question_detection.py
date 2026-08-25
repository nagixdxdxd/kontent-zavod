"""Запасное распознавание встречного вопроса.

Живой случай, из-за которого это переписано: сотрудник написал «а к кому
обычно надо подхадить чтобы продать», а бот засчитал это за ответ на свои
уточнения и завёл задачу. Ни знака вопроса, ни вопросительного слова в начале.
"""
from __future__ import annotations

import pytest

from app.agents.answer import looks_like_question

QUESTIONS = [
    "а к кому обычно надо подхадить чтобы продать",
    "к кому подходить в заведении",
    "сколько ферментаций проходит лист",
    "ну и что теперь делать",
    "подскажи чем наш лист лучше",
    "а если он скажет что дорого?",
]

ANSWERS = [
    "не знаю",
    "не помню, не спрашивал",
    "владелец заведения, отказались после цены",
    "клиент сказал что дорого и ушёл",
    "закупщик сети, сорвалось после дегустации, сказал что горчит",
]


@pytest.mark.parametrize("text", QUESTIONS)
def test_counter_questions_are_recognised(text):
    assert looks_like_question(text) is True


@pytest.mark.parametrize("text", ANSWERS)
def test_plain_answers_are_not_mistaken_for_questions(text):
    assert looks_like_question(text) is False


def test_empty_message_is_not_a_question():
    assert looks_like_question("") is False
