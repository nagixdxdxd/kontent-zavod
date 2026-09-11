"""Автоматические ударения для озвучки (app/stress.py).

Заказчик 20.08: «нужно поработать с ударениями, например маржинальность».
Механика — метка U+0301 после ударной гласной — выбрана A/B-прогоном
29.05 (scripts/stress_test.py): ElevenLabs читает по ней правильно.

Тесты держат три свойства: каверзные слова получают верную метку, омографы
без контекста НЕ размечаются (неверная метка хуже отсутствия), и разметка
идемпотентна — повторный прогон не ставит двойных меток.
"""
from __future__ import annotations

from app import stress
from app.voice_text import for_speech

ACC = "́"


def test_dictionary_covers_language() -> None:
    """Словарь на месте и полный: полмиллиона словоформ, не сотня."""
    assert stress.loaded_forms() > 500_000


def test_tricky_words_from_voice_complaints() -> None:
    """Слова, на которых синтез спотыкался в прогонах и приёмке."""
    got = stress.mark("Категория договоров, флагманы листа.")
    assert got == "Катего́рия догово́ров, фла́гманы листа́."


def test_domain_words_from_extra_dict() -> None:
    """Предметного жаргона нет в открытом словаре — он в stress_extra.tsv."""
    assert stress.mark("Считаем маржу.") == "Счита́ем ма́ржу."
    assert stress.mark("Забивка чаши.") == "Заби́вка ча́ши."
    assert stress.mark("Кальянный лаундж.") == "Калья́нный ла́ундж."


def test_numerals_in_words() -> None:
    """Цены в репликах идут словами — формы числительных обязаны звучать."""
    got = stress.mark("Одна банка, тремя углями, пятью чашами.")
    assert got == "Одна́ ба́нка, тремя́ у́глями, пя́тью ча́шами."


def test_hundreds_keep_the_dictionary_stress() -> None:
    """«Три́ста», как «две́сти». Раньше здесь закреплялось «триста́» — неверная правка
    поверх верного дампа; «тристА» звучало в каждом расчёте маржи (заказчик 11.09:
    «очень сильно страдают ударения»)."""
    got = stress.mark("Стоит триста рублей.")
    assert "три́ста" in got
    assert "Сто́ит" in got


def test_omograph_without_context_stays_unmarked() -> None:
    """«Замок» — за́мок/замо́к: без контекста не гадаем, синтез разберёт сам."""
    assert "Замок" in stress.mark("Замок на двери сломался.")


def test_stoit_with_price_is_costs() -> None:
    got = stress.mark("Баночка стоит шестьсот двадцать шесть рублей.")
    assert "сто́ит" in got


def test_stoit_with_long_price_in_words() -> None:
    got = stress.mark("Набор стоит две тысячи четыреста восемьдесят пять рублей.")
    assert "сто́ит" in got


def test_stoit_without_price_untouched() -> None:
    """«Стоит на полке» — стоИт; а препинание между словом и ценой («Стоит
    запомнить: триста рублей») тоже гасит правило."""
    assert "стоит" in stress.mark("Банка стоит на полке у окна.")
    assert "Стоит" in stress.mark("Стоит запомнить: триста рублей.")


def test_plachu_as_payment() -> None:
    assert "плачу́" in stress.mark("Я плачу за заказ переводом.")


def test_plachu_as_crying_untouched() -> None:
    assert "плачу" in stress.mark("От этой сцены я плачу каждый раз.")


def test_yo_words_need_no_mark() -> None:
    """«Ё» всегда ударная — метка не нужна ни ей, ни слову с ней."""
    assert stress.mark("Свёкла и разберём.") == "Свёкла и разберём."


def test_monosyllables_untouched() -> None:
    """Одна гласная — ударение очевидно, словарь их и не хранит."""
    assert stress.mark("Дом, стол, грамм.") == "Дом, стол, грамм."


def test_capitalization_preserved() -> None:
    assert stress.mark("МАРЖА растёт.") == "МА́РЖА растёт."
    assert stress.mark("Категория.") == "Катего́рия."


def test_hyphenated_parts_marked_separately() -> None:
    assert stress.mark("Три-четыре чаши.") == "Три-четы́ре ча́ши."


def test_latin_untouched() -> None:
    assert stress.mark("WTO и ElevenLabs.") == "WTO и ElevenLabs."


def test_idempotent() -> None:
    once = stress.mark("Считаем маржинальность стола.")
    assert stress.mark(once) == once
    assert once.count(ACC + ACC) == 0


def test_full_pipeline_price_sentence() -> None:
    """Сквозной случай из формата «история»: отработка с ценой."""
    got = for_speech(
        "Скажите: давайте разберём маржу, баночку двадцать грамм "
        "вы покупаете за шестьсот двадцать шесть рублей."
    )
    assert "ма́ржу" in got
    assert "рубле́й" in got
    assert got.replace(ACC, "").startswith("Скажите: давайте разберём маржу")


def test_ambassador_is_stressed_on_o() -> None:
    """Заказчик 12.09: «амбассадо́ра — ударение на „о“». До этого в словаре стояло
    «амбасса́дор» — я неверно понял его замечание по уроку 59."""
    from app import stress as _stress
    for word in ("амбассадор", "амбассадора", "амбассадору", "амбассадором", "амбассадоров"):
        assert _stress.mark(word) == word.replace("до", "до\u0301", 1)
