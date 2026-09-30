"""Тесты для app/voice_lexicon.py — разметка ударений.

Лексикон автоматически собирается через /tmp/build_lexicon.py из
app/stress.py (дамп OpenRussian + stress_extra). Слова, где ударение
на букве «ё» (она всегда ударная) или односложные, разметка
не применяется — TTS сам правильно их читает.

В словаре ударение хранится заглавной гласной, а на выходе принимает вид
по провайдеру: U+0301 (`style="acute"`, по умолчанию — OpenAI) или
заглавная гласная (`style="caps"` — ElevenLabs).
"""
from __future__ import annotations

import pytest

from app.voice_lexicon import LEXICON, apply_caps_stress


# --- Структура словаря ---


def test_lexicon_is_dict() -> None:
    assert isinstance(LEXICON, dict)
    assert all(isinstance(k, str) and isinstance(v, str) for k, v in LEXICON.items())


def test_lexicon_keys_lowercase() -> None:
    """Все ключи — в нижнем регистре (case-insensitive lookup)."""
    for k in LEXICON:
        assert k == k.lower(), f"Ключ '{k}' не в нижнем регистре"


def test_each_value_has_caps_or_yo() -> None:
    """Каждое CAPS-значение содержит либо заглавную гласную (CAPS-ударение),
    либо букву «ё»/«Ё» (она сама ударная, не требует CAPS)."""
    for word, caps in LEXICON.items():
        has_upper_vowel = any(c.isupper() and c in "АЕИОУЫЭЮЯ" for c in caps)
        has_yo = "ё" in caps or "Ё" in caps
        assert has_upper_vowel or has_yo, (
            f"{word!r} → {caps!r}: нет ни заглавной гласной, ни «ё»"
        )


def test_lexicon_size_reasonable() -> None:
    """Размер словаря — от 1500 до 1.5M (Wiktionary 550k + OpenRussian 446k).

    С 22.09.2026 лексикон расширен до ~985k уникальных словоформ:
    · Wiktionary 539k (фильтр: ≥3 символа, ≥2 гласных)
    · OpenRussian 446k уникальных (не пересекающихся с Wiktionary)
    · Отброшено 22 слова с битыми ударениями из OpenRussian
    Скорость держится за счёт оптимизации apply_caps_stress
    (re.finditer + dict lookup, ~13 мкс на слово).
    """
    assert 1500 < len(LEXICON) < 1_500_000, (
        f"Слов в словаре {len(LEXICON)}, ожидалось 1500–1.5M. "
        f"Скрипт сборки: scripts/build_stress_dict.py → /tmp/build_lexicon.py"
    )


# --- apply_caps_stress ---


def test_apply_caps_stress_basic() -> None:
    """Базовая замена: по умолчанию метка U+0301."""
    out = apply_caps_stress("Килограмм дороже, чаша дешевле.")
    assert out == "Килогра\u0301мм доро\u0301же, ча\u0301ша деше\u0301вле."


def test_apply_caps_stress_caps_style() -> None:
    """style="caps" — та же разметка заглавной гласной (путь ElevenLabs)."""
    out = apply_caps_stress("Килограмм дороже, чаша дешевле.", style="caps")
    assert out == "КилогрАмм дорОже, чАша дешЕвле."


def test_caps_never_capitalises_yery() -> None:
    """Заглавная «Ы» съедается ElevenLabs — эту гласную метим через U+0301.

    Замер 24.09 (multilingual_v2, один seed, разница только в метке):
    «ОбЫчный табАк» → «Обчный табак», «рублЕй вЫручки» → «рублей воручки».
    """
    out = apply_caps_stress("Обычный табак даёт выручку.", style="caps")
    assert "Ы" not in out
    assert "Обы\u0301чный" in out
    assert "вы\u0301ручку" in out


def test_caps_leaves_yo_unmarked() -> None:
    """«ё» и так ударная — метка на ней лишняя, а заглавная «Ё» так же рискованна."""
    out = apply_caps_stress("Баночка даёт три чаши.", style="caps")
    assert "даёт" in out
    assert "Ё" not in out and "ё\u0301" not in out


def test_apply_caps_stress_keeps_case() -> None:
    """Заглавная буква слова не теряется при разметке."""
    assert apply_caps_stress("Себестоимость ниже.").startswith("Себесто")


def test_apply_caps_stress_skips_marked_words() -> None:
    """Слово, уже размеченное stress.py, не получает вторую метку.

    Раньше regex рвал «ни\u0301же» на «ни» и «же», искал обломки в словаре и
    выдавал «нИ\u0301жЕ» с двумя ударениями — на этом озвучка и спотыкалась.
    """
    out = apply_caps_stress("ни\u0301же, чем у дешёвого табака\u0301")
    assert out == "ни\u0301же, чем у дешёвого табака\u0301"


def test_apply_caps_stress_skips_monosyllables() -> None:
    """Односложным метка не нужна."""
    assert apply_caps_stress("чем у нас") == "чем у нас"


@pytest.mark.parametrize("word,expected", [
    ("дороже", "доро\u0301же"),
    ("больше", "бо\u0301льше"),
    ("табака", "табака\u0301"),
    ("цену", "це\u0301ну"),
    ("десяти", "десяти\u0301"),
])
def test_corrected_homographs(word: str, expected: str) -> None:
    """Омографы, где Wiktionary брал первое значение, исправлены по stress.py."""
    assert apply_caps_stress(word) == expected


def test_apply_caps_stress_case_insensitive() -> None:
    """Замена не зависит от регистра исходного слова."""
    for input_form in ("Килограмм", "килограмм", "КИЛОГРАММ", "кИлОгрАмм"):
        out = apply_caps_stress(f"Цена {input_form}").lower()
        assert "килогра\u0301мм" in out, (
            f"input={input_form!r} → {out!r}: должно быть 'килогра\u0301мм'"
        )


def test_apply_caps_stress_word_boundary() -> None:
    """Подменяется только целое слово, не подстрока."""
    out = apply_caps_stress("У килограмма больше цена.")
    assert "килогра\u0301мма" in out
    assert out.count("\u0301") == 3  # по одной метке на знаменательное слово


def test_apply_caps_stress_preserves_unknown_words() -> None:
    """Слова вне словаря остаются как есть."""
    text = "Килограмм фьюжить втрое."
    out = apply_caps_stress(text)
    assert "фьюжить" in out
    assert "втро\u0301е" in out


def test_apply_caps_stress_empty() -> None:
    """Пустой текст → пустой результат, без падения."""
    assert apply_caps_stress("") == ""


def test_apply_caps_stress_idempotent() -> None:
    """Двойное применение не ломает результат."""
    text = "Килограмм дороже."
    once = apply_caps_stress(text)
    twice = apply_caps_stress(once)
    assert once == twice


# --- Покрытие корпуса ---


def test_lexicon_covers_top_v15_words() -> None:
    """Слова из top-20 v13–v15 (самые частые) должны быть в лексиконе.
    Односложные (грамм, рубль) могут отсутствовать — TTS знает ударение."""
    must_have = [
        "килограмм", "себестоимость", "дешевле", "дороже",
        "прибыли", "прибыль", "расход", "табак", "табака",
        "владелец", "владельцу", "восемь", "грамма",
        "чаша", "чашу", "магазин",
        "рублей", "двести", "килограмма",
    ]
    missing = [w for w in must_have if w not in LEXICON]
    assert not missing, (
        f"Топ-слова v13–v15 не в лексиконе: {missing}. "
        f"Проверьте — они должны быть в shots.json и stress_ru.tsv.gz"
    )


# --- Спорные ударения — ручная проверка для подмножества, где stress.py
#     даёт CAPS-вариант. Ё-слова и нечастые формы могут быть без CAPS,
#     это нормально (TTS их прочитает). ---


@pytest.mark.parametrize("word,expected_vowel", [
    ("килограмм",     "А"),  # килогрАмм
    ("себестоимость", "О"),  # себестОимость
    ("владелец",      "Е"),  # владЕлец
    ("кальян",        "Я"),  # кальЯн
    ("девяносто",     "О"),  # девянОсто
    ("восемь",        "О"),  # вОсемь
])
def test_stress_marks_manually_verified(word: str, expected_vowel: str) -> None:
    """Спорные ударения — ручная проверка подмножества. Если эталон
    поменяется, правьте LEXICON в app/voice_lexicon.py (или перегенерите
    через /tmp/build_lexicon.py)."""
    assert word in LEXICON, f"{word!r} нет в лексиконе"
    caps = LEXICON[word]
    assert any(c.isupper() and c == expected_vowel for c in caps), (
        f"{word!r} → {caps!r}: ударная буква должна быть {expected_vowel!r}"
    )


def test_apply_caps_stress_real_text() -> None:
    """Реальный текст v13 не падает и формирует ожидаемые замены."""
    text = (
        "Килограмм дороже, чаша дешевле, а чистая прибыль с килограмма "
        "втрое выше. Себестоимость забивки ниже. Расход втрое меньше."
    )
    out = apply_caps_stress(text)
    assert "килогра\u0301мм" in out
    assert "Себесто\u0301имость" in out
    assert "втро\u0301е" in out
    # Замена не должна была «съесть» остальной текст
    assert "расхо\u0301д" in out.lower()

# --- Разные формы одного слова должны иметь одинаковую ударную гласную ---

@pytest.mark.parametrize("forms,expected_vowel", [
    (["килограмм", "килограмма", "килограмме", "килограммов", "килограммы"], "А"),
    (["грамм", "грамма", "граммов"], "А"),
    (["мастера", "мастерам"], "А"),
    (["владелец", "владельца", "владельцу", "владельцем"], "Е"),
    (["себестоимость", "себестоимости"], "О"),
])
def test_word_forms_have_same_stress(forms, expected_vowel):
    """Все формы одного слова получают ударение на ту же гласную."""
    for word in forms:
        assert word in LEXICON, f"{word!r} нет в словаре"
        caps = LEXICON[word]
        assert any(c.isupper() and c == expected_vowel for c in caps), (
            f"{word!r} → {caps!r}: ударная должна быть {expected_vowel!r}"
        )

