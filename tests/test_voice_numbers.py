"""Числа в тексте для озвучки: словами и в нужном падеже.

Заказчик 07.09: «против сорок трёх» и «ВТО» в ролике — цифры синтез читает
в именительном, аббревиатуру — как слово.
"""
from app import voice_text


def _plain(text: str) -> str:
    return voice_text.for_speech(text).replace(voice_text.stress.ACCENT, "")


def test_genitive_after_preposition() -> None:
    assert "против сорока трёх" in _plain("125 чаш против 43")
    assert "против восьмидесяти одного" in _plain("244 тысячи против 81")


def test_nominative_elsewhere() -> None:
    assert "двести сорок восемь рублей" in _plain("248 рублей")
    assert "двадцать три грамма" in _plain("23 грамма")


def test_feminine_one_two() -> None:
    assert "две тысячи" in _plain("2 тысячи рублей")
    assert "у одной чаши" in _plain("у 1 чаши")


def test_percent_and_fraction() -> None:
    assert "пятнадцать процентов" in _plain("скидка 15%")
    assert "две целых пять десятых" in _plain("в 2,5 раза")


def test_brand_is_spelled_out() -> None:
    assert "Вэ-Тэ-О" in _plain("ВТО расходуется 8 грамм")
    assert "вто" not in _plain("табак ВТО.").lower().replace("вэ-тэ-о", "")


def test_no_digits_reach_the_voice() -> None:
    out = _plain("Из килограмма выходит 125 чаш против 43, прибыль 244 тысячи против 81.")
    assert not any(ch.isdigit() for ch in out)
