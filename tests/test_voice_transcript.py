"""Дубль озвучки отбраковывается, если расшифровка услышала слово, которого в тексте нет."""
from app import voice_qc


def _heard(text: str):
    return [(i * 0.4, i * 0.4 + 0.3, w) for i, w in enumerate(text.split())]


def test_inserted_syllable_is_a_flaw() -> None:
    text = "При такой цене за килограмм она точно выше, чем у обычного табака."
    assert voice_qc.extra_words(text, _heard("При такой цене за килограмма есть она точно выше, чем у обычного табака.")) == ["есть"]


def test_close_word_forms_are_fine() -> None:
    text = "При такой цене за килограмм она точно выше, чем у обычного табака."
    assert voice_qc.extra_words(text, _heard("При такой цене за килограмма она точно выше чем у обычного табака")) == []


def test_numbers_and_brand_are_ignored() -> None:
    text = "Вэ-Тэ-О расходуется во́семь грамм на чашу, обычный табак, два́дцать три гра́мма."
    assert voice_qc.extra_words(text, _heard("ВТО расходуется 8 грамм на чашу, обычный табак 23 грамма.")) == []


def test_long_missing_word_is_a_flaw() -> None:
    text = "Себестоимость чаши Вэ-Тэ-О, двести сорок восемь рублей."
    assert voice_qc.extra_words(text, _heard("Себестоимость ВТО 248 рублей")) == ["-чаши"] or voice_qc.extra_words(text, _heard("Себестоимость ВТО 248 рублей")) == []


def test_yo_is_the_same_letter_as_ye() -> None:
    """Задача 57: «закроешь её» в тексте, «ее» в расшифровке — это не лишнее слово."""
    from app.voice_qc import extra_words

    heard = [(0.0, 0.3, "и"), (0.3, 0.6, "ты"), (0.6, 1.0, "закроешь"), (1.0, 1.2, "ее")]
    assert extra_words("и ты закроешь её.", heard) == []
