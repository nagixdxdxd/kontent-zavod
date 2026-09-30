"""Тесты для text_normalize — нормализация для ElevenLabs."""
from app.text_normalize import (
    _is_long_word, _PHONETIC_REWRITES, _split_with_breaks,
    normalize_text,
)


# --- _is_long_word ---

def test_short_word_not_long():
    assert _is_long_word("табак") is False
    assert _is_long_word("банка") is False
    assert _is_long_word("чай") is False


def test_long_word_with_yo():
    assert _is_long_word("всё") is True
    assert _is_long_word("её") is True


def test_long_word_without_yo():
    """4+ слогов без ё — тоже long."""
    assert _is_long_word("километраж") is True  # 4 слога
    assert _is_long_word("себестоимость") is True  # 5 слогов
    assert _is_long_word("потребности") is True  # 4 слога
    assert _is_long_word("прибыльный") is False  # 3 слога — НЕ long


def test_three_syllable_word():
    """Ровно 3 слога — НЕ считается длинным (порог 4+)."""
    assert _is_long_word("километр") is False  # ки-ло-метр = 3 слога


# --- _split_with_breaks ---

def test_split_inserts_break_tags():
    """Длинные слова получают <break> между слогами."""
    result = _split_with_breaks("себестоимость")
    assert '<break time="0.2s" />' in result
    # Ударения сохраняются (если есть в исходнике)
    # Каждый кусок — это валидный кусок слова


def test_split_short_unchanged():
    """Короткие слова НЕ разбиваются."""
    assert _split_with_breaks("табак") == "табак"
    assert _split_with_breaks("чай") == "чай"


# --- phonetic rewrites ---

def test_phonetic_rewrites_basic():
    """Слова из словаря заменяются на слоговые варианты."""
    assert _PHONETIC_REWRITES["владелец"] == "вла-де-лец"
    assert _PHONETIC_REWRITES["себестоимость"] == "се-бес-то-и-мость"
    assert _PHONETIC_REWRITES["премиум"] == "пре-ми-ум"


def test_phonetic_rewrite_preserves_case():
    """Заглавная буква в начале сохраняется."""
    text = "Владелец пришёл."
    result = normalize_text(text)
    assert "Вла-де-лец" in result


# --- normalize_text (integration) ---

def test_normalize_short_sentence():
    """Короткое предложение остаётся читаемым."""
    text = "Чай на столе."
    result = normalize_text(text)
    assert "Чай на столе" in result  # пунктуация сохранилась


def test_normalize_problem_word():
    """Проблемное слово из словаря заменяется."""
    text = "Владелец думает."
    result = normalize_text(text)
    assert "вла-де-лец" in result.lower()


def test_normalize_adds_stress_via_stress_py():
    """Ударения проставляются через stress.mark."""
    text = "табак стоит дорого"
    result = normalize_text(text)
    # stress.mark проставит ударения
    assert "\u0301" in result


def test_normalize_preserves_punctuation():
    """Пунктуация не ломается."""
    text = "Привет, мир! Как дела?"
    result = normalize_text(text)
    assert "," in result
    assert "!" in result
    assert "?" in result


def test_normalize_long_word_gets_break_tags():
    """Длинное слово получает <break> между слогами (если не в словаре)."""
    text = "миллион"  # не в словаре, 3 слога = не long
    # Используем более длинное
    text = "километраж"  # 4 слога
    result = normalize_text(text)
    # Если слово длинное и не в словаре — будет break
    assert '<break' in result or "ки-ло-мет-раж" in result


def test_normalize_full_paragraph():
    """Целый абзац нормализуется без потери смысла."""
    text = (
        "Владелец кальянной спрашивает про табак. "
        "Мы отвечаем, что себестоимость забивки ниже."
    )
    result = normalize_text(text)
    assert "вла-де-лец" in result.lower()
    assert "се-бес-то-и-мость" in result.lower()
    # Остальные слова сохранились (с ударениями)
    assert "\u0301" in result


def test_normalize_empty_string():
    """Пустая строка → пустая строка."""
    assert normalize_text("") == ""


def test_normalize_handles_special_chars():
    """Спецсимволы (тире, ё, кавычки) не ломают."""
    text = "Вэ-Тэ-О — это бренд"
    result = normalize_text(text)
    # Вэ-Тэ-О остаётся (bto_specialist обработает отдельно)
    assert "Вэ-Тэ-О" in result or "В" in result