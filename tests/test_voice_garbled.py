"""Детектор съеденных слов — app/voice_qc.garbled_words.

Случаи взяты из замеров 24–25.09 на ElevenLabs multilingual_v2: синтез
временами глотает гласную, и получается слово, которого в языке нет.
Похожестью строк такое не отличить от нормальной замены окончания —
«обчный» и «стоит» оба отстоят от ожидаемого на одну букву. Разделяет их
только словарь.
"""
from __future__ import annotations

import pytest

from app.voice_qc import garbled_words


def heard(text: str) -> list[tuple[float, float, str]]:
    return [(0.0, 0.0, w) for w in text.split()]


@pytest.mark.parametrize("expected,got,flaw", [
    ("Обычный табак стоит дорого.", "Обчный табак стоит дорого.", "обчный"),
    ("Рублей выручки с баночки.", "Рублей воручки с баночки.", "воручки"),
    ("С килограмма обычного табака.", "С килограмма обочного табака.", "обочного"),
])
def test_catches_swallowed_vowel(expected: str, got: str, flaw: str) -> None:
    assert garbled_words(expected, heard(got)) == [flaw]


@pytest.mark.parametrize("expected,got", [
    # Окончание — не брак: так слышит расшифровка, слово настоящее.
    ("Двадцать три грамма стоят двести рублей.", "23 грамма стоит 200 рублей."),
    ("Прибыль с килограмма втрое выше.", "Прибыль с килограммов трое выше."),
    ("Но чаша дешевле.", "Но чаши дешевле."),
    # Цифры расшифровка пишет цифрами — сравнивать их нельзя.
    ("Восемь грамм на чашу.", "8 грамм на чашу."),
    # «ё» расшифровка пишет как «е».
    ("У дешёвого табака расчёт другой.", "У дешевого табака расчет другой."),
])
def test_no_false_positive_on_real_words(expected: str, got: str) -> None:
    assert garbled_words(expected, heard(got)) == []


def test_words_from_script_are_trusted() -> None:
    """Жаргон сценария словарь не знает — но он есть в тексте, значит не брак."""
    assert garbled_words("Закажи прокур на вечер.", heard("Закажи прокур на вечер.")) == []


def test_short_words_ignored() -> None:
    """На коротких расшифровка шумит сама — их не судим."""
    assert garbled_words("Это так и есть.", heard("Это тык и есть.")) == []


def test_empty_heard() -> None:
    assert garbled_words("Любой текст.", []) == []


# --- Числа: сверка по значению, а не по написанию ---

from app.voice_qc import numbers, wrong_numbers  # noqa: E402


@pytest.mark.parametrize("text,want", [
    ("двадцать три грамма", [23]),
    ("восемьдесят одну тысячу шестьсот рублей", [81600]),
    ("81 600 рублей", [81600]),
    ("от четырёх тысяч четырёхсот до шести тысяч шестисот", [4400, 6600]),
    ("от 4 400 до 6 600", [4400, 6600]),
    ("десяти, пятнадцати процентов", [10, 15]),
    ("10-15%", [10, 15]),
    ("двести сорок четыре тысячи", [244000]),
    # «стоят» начинается на «сто», но числительным не является.
    ("двадцать три грамма стоят двести девяносто девять рублей", [23, 299]),
    ("23 грамма стоит 299 рублей", [23, 299]),
    ("без единого числа", []),
])
def test_numbers_by_value(text: str, want: list[int]) -> None:
    assert numbers(text) == want


def test_wrong_numbers_catches_misread_price() -> None:
    """«восемь грамм» прочитано как «во семь» — расшифровка дала «во 7»."""
    expected = ("Двадцать три грамма стоят двести девяносто девять рублей. "
                "Восемь грамм стоят двести сорок восемь рублей.")
    got = heard("23 грамма стоит 299 рублей. ВТО во 7 грамм стоит 248 рублей.")
    assert wrong_numbers(expected, got) == ["[23, 299, 8, 248] → [23, 299, 7, 248]"]


def test_wrong_numbers_silent_when_numbers_match() -> None:
    expected = ("Двадцать три грамма стоят двести девяносто девять рублей. "
                "Восемь грамм стоят двести сорок восемь рублей.")
    got = heard("23 грамма стоит 299 рублей. ВТО 8 грамм стоит 248 рублей.")
    assert wrong_numbers(expected, got) == []


def test_wrong_numbers_ignores_textless_shots() -> None:
    """В тексте чисел нет — сверять нечего."""
    assert wrong_numbers("Килограмм дороже, чаша дешевле.", heard("Килограмм дороже")) == []


# --- Спор двух расшифровок ---

from app.voice_qc import asr_disagreement  # noqa: E402


def test_asr_disagreement_flags_disputed_word() -> None:
    """Замер 26.09: движки разошлись ровно там, где синтез смазал «восемь»."""
    whisperx = heard("ВТО 8 грамм на чашу стоят 248 рублей")
    whisper1 = heard("ВТО во 7 грамм на чашу стоит 248 рублей")
    spots = asr_disagreement(whisperx, whisper1)
    assert any("во" in s for s in spots)


def test_asr_disagreement_silent_when_engines_agree() -> None:
    words = heard("Килограмм дороже, но чаша дешевле")
    assert asr_disagreement(words, words) == []


def test_asr_disagreement_needs_both_sides() -> None:
    """Второй движок мог не ответить — тогда сигнала нет, а не ложный брак."""
    words = heard("Килограмм дороже")
    assert asr_disagreement(words, []) == []
    assert asr_disagreement([], words) == []


@pytest.mark.parametrize("got", [
    # WhisperX ставит вместо слова знак «%»...
    "закрывать потребности 10-15% аудитории",
    # ...а whisper-1 в пословном выводе теряет и знак.
    "закрывать потребности 10 15 аудитории",
])
def test_percent_word_is_never_a_missing_word(got: str) -> None:
    """«процентов» ни один движок не отдаёт словом — судить его нельзя.

    Замер 26.09: из-за этого кадр 7 ролика не мог стать чистым ни на одном
    дубле из четырёх — на каждом висело «лишние слова: -процентов».
    """
    from app.voice_qc import extra_words
    expected = "закрывать потребности десяти, пятнадцати процентов аудитории"
    assert extra_words(expected, heard(got)) == []


# --- Слова не по сценарию ---

from app.voice_qc import off_script_words  # noqa: E402


@pytest.mark.parametrize("expected,got,flaws", [
    # «с килогра́мма втро́е» синтез склеивает — оба слова настоящие, оба не из текста.
    ("а чистая прибыль с килограмма втрое выше",
     "а чистая прибыль с килограммов трое выше", ["килограммов", "трое"]),
    # «сто́ят» прочитано как «стоит»: слово настоящее, грамматика правдоподобная.
    ("двадцать три грамма стоят двести рублей сырья",
     "23 грамма стоит 200 рублей сырья", ["стоит"]),
])
def test_off_script_catches_plausible_substitutions(expected, got, flaws) -> None:
    assert off_script_words(expected, heard(got)) == flaws


@pytest.mark.parametrize("expected,got", [
    # «ё» расшифровка пишет как «е» — не расхождение.
    ("у дешёвого табака расчёт другой", "у дешевого табака расчет другой"),
    # Бренд приводится к «вто» с обеих сторон.
    ("Вэ-Тэ-О дешевле за чашу", "ВТО дешевле за чашу"),
    # Числа и «процентов» отброшены до сравнения.
    ("потребности десяти, пятнадцати процентов аудитории",
     "потребности 10-15% аудитории"),
    # Короткие слова не судим.
    ("это так и есть сейчас", "это тык и есть сейчас"),
])
def test_off_script_quiet_on_transcription_quirks(expected, got) -> None:
    assert off_script_words(expected, heard(got)) == []
