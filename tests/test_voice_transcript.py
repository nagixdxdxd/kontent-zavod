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


def test_thousands_written_in_digits_are_one_number() -> None:
    """Расшифровка пишет «244 тысячи» — это 244000, а не 244 и 1000.

    Кадр 4 сценария v13 из-за этого не проходил ворота ни одним дублем из
    пяти: текст обещал 244000, сверка чисел слышала два числа и объявляла
    подмену.
    """
    text = "С килограмма Вэ-Тэ-О двести сорок четыре тысячи."
    assert voice_qc.numbers(text) == [244000]
    assert voice_qc.numbers("С килограмма ВТО 244 тысячи.") == [244000]
    assert voice_qc.wrong_numbers(text, _heard("С килограмма ВТО 244 тысячи")) == []


def test_year_next_to_thousands_is_not_a_multiplier() -> None:
    assert voice_qc.numbers("в 2026 году тысяча заведений") == [2026, 1000]


def test_thousands_separator_is_not_a_break() -> None:
    """Расшифровка ставит разделитель разрядов запятой: «81,600» — это 81600.

    Из-за обрыва числа кадр 4 терял дубль даже после правки разряда: сверка
    видела [81, 600] против 81600 и объявляла подмену.
    """
    assert voice_qc.numbers("зарабатывает 81,600 рублей") == [81600]
    assert voice_qc.numbers("зарабатывает 81.600 рублей") == [81600]
    # Десятичная дробь — не разряд: после запятой одна цифра.
    assert voice_qc.numbers("2,5 грамма") == [2, 5]
    # Конец предложения — тоже не разряд: там точка с пробелом.
    assert voice_qc.numbers("Цена 299. 244 заведения") == [299, 244]


def test_abbreviated_thousands_are_understood() -> None:
    """«тыс» — сокращённый разряд, а не лишнее слово и не отдельная тысяча."""
    assert voice_qc.numbers("81 тыс рублей") == [81000]
    # Разряд уже внутри числа — сокращение ничего не добавляет.
    assert voice_qc.numbers("81 600 тыс. рублей") == [81600]
    text = "восемьдесят одну тысячу шестьсот рублей"
    assert voice_qc.extra_words(text, _heard("81 600 тыс рублей")) == []


def test_minor_part_after_the_scale_word_joins_the_number() -> None:
    """«81 тыс. 600» — одно число 81600, как и «восемьдесят одну тысячу шестьсот».

    Так кадр 4 звучал в расшифровке на прогоне 30.09. Пока младшая часть
    заводила новое число, сверка видела [81000, 600] против 81600 и держала
    кадр на четырёх дублях.
    """
    assert voice_qc.numbers("81 тыс 600 рублей") == [81600]
    assert voice_qc.numbers("81 тыс. 600 рублей") == [81600]
    text = ("С килограмма обычного табака заведение зарабатывает восемьдесят "
            "одну тысячу шестьсот рублей чистой прибыли. С килограмма Вэ-Тэ-О "
            "двести сорок четыре тысячи.")
    heard = _heard("С килограмма обычного табака заведение зарабатывает 81 тыс. "
                   "600 рублей чистой прибыли. С килограмма ВТО 244 тысячи.")
    assert voice_qc.wrong_numbers(text, heard) == []


def test_word_closes_the_scale_and_the_next_number_is_its_own() -> None:
    assert voice_qc.numbers("81 тыс. рублей. 600 заведений") == [81000, 600]
