"""Проверка названия на банке.

Заказчик ловил пропажу надписи пять раз: 0:54, 1:10, 1:48 и 1:59 в пробе №34 и
ещё раз на 1:50 пробы №36 — уже после того, как текст этикетки прописали в
задании. Значит, задания мало: нужен взгляд на готовый кадр и пересъём.

Сам взгляд живёт в сети, здесь проверяется разбор ответа — на нём держится
решение «переснимать или нет».
"""
from __future__ import annotations

import pytest

from app.label_check import _verdict


@pytest.mark.parametrize("answer", ["да", "Да.", "«да»", " ДА ", "yes", "Yes"])
def test_yes_means_readable(answer: str) -> None:
    assert _verdict(answer) is True


@pytest.mark.parametrize("answer", ["нет", "Нет, этикетка пустая", "«нет»", "no"])
def test_no_means_reshoot(answer: str) -> None:
    assert _verdict(answer) is False


def test_unclear_answer_counts_as_defect() -> None:
    """Сомнение не в нашу пользу: лучше лишний кадр за 2 кредита, чем брак в ролике."""
    assert _verdict("") is False
    assert _verdict("не могу разобрать") is False
