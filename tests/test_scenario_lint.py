"""Проверки линтера сценария.

Каждый тест — от реального брака из приёмки (или соседнего модуля, который
этот брак уже закрыл). Если правило сработает в обратную сторону — тест
пойман, и линтер либо шумит (поправить правило), либо молчит (дополнить).
"""
from __future__ import annotations

import pytest

from app.scenario_lint import (
    Issue,
    Report,
    lint,
)


# --- E001: запрещённая аббревиатура -----------------------------------------

def test_e001_flags_vto() -> None:
    """«ВТО» в нарративе — синтез читает как слово «вто» (заказчик 07.09)."""
    report = lint("ВТО дороже за килограмм.")
    codes = [i.code for i in report.errors]
    assert "E001" in codes
    issue = next(i for i in report.issues if i.code == "E001")
    assert issue.bad == "ВТО"
    assert issue.good == "Вэ-Тэ-О"


def test_e001_lowercase_variant() -> None:
    report = lint("вто дешевле за чашу.")
    assert any(i.code == "E001" and i.bad == "вто" for i in report.issues)


def test_e001_keeps_capital_when_source_caps() -> None:
    report = lint("Сравним ВТО и СПА.")
    vto = next(i for i in report.issues if i.bad == "ВТО")
    assert vto.good == "Вэ-Тэ-О"


def test_e001_does_not_match_inside_word() -> None:
    # «вторник» не должен ловиться как аббревиатура «вто».
    report = lint("Во вторник привезут заказ.")
    assert not any(i.code == "E001" for i in report.issues)


def test_e001_fixed_text() -> None:
    report = lint("ВТО дороже за килограмм.")
    fixed = report.fixed()
    assert "ВТО" not in fixed
    assert "Вэ-Тэ-О" in fixed


# --- E002: тире между словами ----------------------------------------------

def test_e002_plain_dash() -> None:
    report = lint("Вторая — маржа.")
    e002 = next(i for i in report.issues if i.code == "E002")
    assert e002.good == ", "


def test_e002_dash_eto_becomes_dot() -> None:
    """«Вторая — это маржа» → «Вторая. Это маржа»."""
    report = lint("Вторая — это маржа.")
    e002 = next(i for i in report.issues if i.code == "E002")
    assert e002.good.startswith(". ")
    # Span должен покрывать и «это», иначе автозамена оставит дубликат.
    bad = report.text[e002.span[0]:e002.span[1]]
    assert bad == " — это"


def test_e002_dash_eto_no_double_eto_after_fix() -> None:
    """После автозамены не должно появиться «Этоэто»."""
    report = lint("Вторая — это маржа.")
    fixed = report.fixed()
    assert "Этоэто" not in fixed
    assert fixed == "Вторая. Это маржа."


def test_e002_dash_znachit_becomes_dot() -> None:
    report = lint("Скидка — значит минус.")
    e002 = next(i for i in report.issues if i.code == "E002")
    assert e002.good.startswith(". ")


def test_e002_dash_after_period_removed() -> None:
    report = lint("Готово. — Продолжаем.")
    e002 = next(i for i in report.issues if i.code == "E002")
    assert e002.good == " "


def test_e002_dash_inside_word_ignored() -> None:
    # Дефис внутри слова (кино‑театр, светло‑зелёный) — не трогаем.
    report = lint("Светло-зелёный чай.")
    assert not any(i.code == "E002" for i in report.issues)


# --- E003: кавычки ----------------------------------------------------------

def test_e003_quotes_dropped() -> None:
    report = lint('Слово «дорого» звучит дважды.')
    e003 = next(i for i in report.issues if i.code == "E003")
    assert e003.bad == "«дорого»"
    assert e003.good == "дорого"


def test_e003_ascii_quotes() -> None:
    report = lint('Скажи "привет" клиенту.')
    e003 = next(i for i in report.issues if i.code == "E003")
    assert e003.good == "привет"


# --- E004: многоточие -------------------------------------------------------

def test_e004_unicode_ellipsis() -> None:
    report = lint("Думаю… стоит ли.")
    assert any(i.code == "E004" for i in report.issues)


def test_e004_three_dots() -> None:
    report = lint("Думаю... стоит ли.")
    assert any(i.code == "E004" for i in report.issues)


# --- E005: математические символы ------------------------------------------

def test_e005_plus_between_words() -> None:
    report = lint("Скидка плюс кэшбэк.")
    # «плюс» словой — не ловим; символ «+» — ловим.
    report2 = lint("Скидка + кэшбэк.")
    assert any(i.code == "E005" for i in report2.issues)


def test_e005_phone_prefix_allowed() -> None:
    # «+7» в начале телефона — не ловим.
    report = lint("Позвоните по +7 999 123-45-67.")
    assert not any(i.code == "E005" for i in report.issues)


def test_e005_math_signs() -> None:
    for sym in ("×", "÷", "=", "≠"):
        report = lint(f"Цена {sym} качество.")
        assert any(i.code == "E005" for i in report.issues), sym


# --- E006: латиница ---------------------------------------------------------

def test_e006_latin_word_flagged() -> None:
    report = lint("LPG — это массаж.")
    assert any(i.code == "E006" and i.bad == "LPG" for i in report.issues)


def test_e006_latin_inside_word_ignored() -> None:
    # Сокращение в одно букву не ловим.
    report = lint("В Y. едет курьер.")
    assert not any(i.code == "E006" for i in report.issues)


# --- W001: предлог + цифра --------------------------------------------------

def test_w001_prep_digit() -> None:
    report = lint("Против 43 рублей.")
    assert any(i.code == "W001" for i in report.warnings)


def test_w001_no_warning_without_prep() -> None:
    report = lint("Купили 43 кг.")
    assert not any(i.code == "W001" for i in report.warnings)


def test_w001_po_triggers() -> None:
    """«по 31 рублю» — известный баг, склонение неверное, warning полезен."""
    report = lint("По 31 рублю за штуку.")
    assert any(i.code == "W001" for i in report.warnings)


# --- W002: held vowels ------------------------------------------------------

def test_w002_smena() -> None:
    report = lint("Открытая смена.")
    assert any(i.code == "W002" for i in report.warnings)


def test_w002_smena_already_fixed_ignored() -> None:
    # Заглавная Е в середине слова (СмЕна) — предобработчик уже отработал.
    report = lint("Открытая СмЕна.")
    assert not any(i.code == "W002" for i in report.warnings)


# --- W003: длинное предложение ----------------------------------------------

def test_w003_long_sentence() -> None:
    long_sent = " ".join(["слово"] * 35) + "."
    report = lint(long_sent)
    assert any(i.code == "W003" for i in report.warnings)


def test_w003_short_sentence_ok() -> None:
    report = lint("Это не переплата. Это математика.")
    assert not any(i.code == "W003" for i in report.warnings)


# --- W004: терминальная пунктуация ------------------------------------------

def test_w004_missing_terminal() -> None:
    report = lint("Это математика")
    assert any(i.code == "W004" for i in report.warnings)


def test_w004_terminal_ok() -> None:
    report = lint("Это математика.")
    assert not any(i.code == "W004" for i in report.warnings)


# --- Report: ok, fixed, human ----------------------------------------------

def test_ok_when_no_errors() -> None:
    report = lint("Это математика.")
    assert report.ok
    assert report.errors == []


def test_not_ok_when_errors() -> None:
    report = lint("ВТО.")
    assert not report.ok
    assert report.errors


def test_human_clean() -> None:
    report = lint("Математика.")
    assert "чистый" in report.human()


def test_human_shows_fix() -> None:
    report = lint("ВТО.")
    out = report.human()
    assert "E001" in out
    assert "Вэ-Тэ-О" in out


def test_fixed_does_not_crash_on_unfixable() -> None:
    """Кавычка без .good (теоретически) не должна ломать fixed()."""
    report = lint("Слово «дорого» тут.")
    fixed = report.fixed()
    # fixed должен либо удалить кавычки, либо оставить текст как есть.
    assert "дорого" in fixed


def test_isinstance_check() -> None:
    with pytest.raises(TypeError):
        lint(123)  # type: ignore[arg-type]


# --- Интеграция с реальным транскриптом ------------------------------------

def test_lint_audio_transcript_finds_vto() -> None:
    """Транскрипт пробы диктора Leonid должен ловить оба «ВТО»."""
    text = (
        "ВТО дороже за килограмм, но дешевле за чашу.\n"
        "На 51 рубль дешевле.\n"
        "Себестоимость одной чаши ВТО.\n"
        "8 граммов по 31 рублю за грамм.\n"
        "248 рублей.\n"
        "Это не переплата.\n"
        "Это математика."
    )
    report = lint(text)
    abbr = [i for i in report.errors if i.code == "E001"]
    assert len(abbr) == 2
    assert not report.ok  # ошибки есть

    prep = [i for i in report.warnings if i.code == "W001"]
    # «На 51» — «на» не в NUMBER_PREPS, не ловим.
    # «по 31» — должно ловиться.
    assert any("по 31" in i.bad for i in prep)
