"""Ударения в числительных — они звучат в каждом расчёте маржи.

11.09 заказчик: «очень сильно страдают ударения». В словаре-добавке стояло
«триста́» — неверная правка поверх верного «три́ста» из основного словаря.
"""
from app import stress


def test_hundreds_stress_the_first_syllable() -> None:
    assert stress.mark("триста") == "три́ста"
    assert stress.mark("двести") == "две́сти"
    assert stress.mark("четыреста") == "четы́реста"


def test_sales_words_from_the_lessons_get_their_stress() -> None:
    """Без пометки синтез ставил ударение наугад: «принимающее» звучало 17 раз за урок."""
    got = stress.mark("лицо, принимающее решение, пробники, скрипты, граммовка, сомелье")
    for want in ("принима́ющее", "про́бники", "скри́пты", "граммо́вка", "сомелье́"):
        assert want in got


def test_bad_extra_line_does_not_switch_off_all_stress(monkeypatch, tmp_path) -> None:
    """11.09: строка «ваш<TAB>ваш» без знака ударения роняла загрузку словаря."""
    extra = tmp_path / "extra.tsv"
    extra.write_text("ваш\tваш\nмаржа\tма́ржа\n", encoding="utf-8")
    monkeypatch.setattr(stress, "_EXTRA_DICT", extra)
    monkeypatch.setattr(stress, "_dict", None)
    assert stress.mark("маржа") == "ма́ржа"
    assert stress.mark("триста") == "три́ста"


def test_fermentation_like_presentation() -> None:
    """Проверка на слух 11.09 поймала «ферме́нтацию» в словаре — верно «фермента́ция»."""
    assert stress.mark("ферментации") == "фермента́ции"


def test_oblique_numerals_are_in_the_dictionary() -> None:
    """Урок 59: без словаря разметка по смыслу дала «восьмидеся́ти» — верно «восьми́десяти»."""
    got = stress.mark("против восьмидесяти одной тысячи, пятидесяти, шестидесяти, пятисот")
    for want in ("восьми́десяти", "пяти́десяти", "шести́десяти", "пятисо́т"):
        assert want in got
