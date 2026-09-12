"""«Открытая смина» (заказчик 12.09, ролик 62): голос тянет ударную «е» к «и»."""
from __future__ import annotations

from app.voice_text import hold_vowels


def test_smena_is_held_with_a_capital_e() -> None:
    assert hold_vowels("Откры́тая сме́на, две сме́ны. Сме́ну начнём.") == \
        "Откры́тая смЕна, две смЕны. СмЕну начнём."


def test_other_words_are_left_alone() -> None:
    text = "переме́на, смени́ть, сме́лый, вме́сте"
    assert hold_vowels(text) == text
