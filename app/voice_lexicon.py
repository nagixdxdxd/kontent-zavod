"""Лексикон ударений — автоматически собран из Wiktionary (539k) + OpenRussian (446k).

Использует:
  · app/stress.py (дамп OpenRussian 526k словоформ + stress_extra) для основного корпуса
  · Wiktionary (550k русских словоформ) для форм склонения/спряжения
  · pymorphy3 для морфологического анализа форм

Файл разбит на 10 частей (voice_lexicon_part_1..10.py), потому что Python не может
компилировать .py файлы больше ~50k строк (OverflowError: line number table).

В значениях ударение хранится заглавной гласной («килогрАмм»). На выходе метка
ставится в том виде, который понимает провайдер: U+0301 для OpenAI (его
instructions описывают именно этот знак) или CAPS для ElevenLabs.

Лексикон ДОПОЛНЯЕТ app/stress.py, а не спорит с ним: слово, которому stress.py
уже поставил ударение, не трогаем. Причина (проверено 23.09 на сценарии v13):
из 79 знаменательных слов источники разошлись в пяти, и во всех пяти прав был
stress.py («доро́же», «табака́», «це́ну», «бо́льше», «десяти́»), а Wiktionary брал
первый омограф. При этом лексикон закрыл три слова, которых stress.py не знает
(«пятна́дцати», «са́мой», «стоя́т») — ради этого он и нужен.
"""
from __future__ import annotations

import re

from app.voice_lexicon_part_1 import LEXICON_PART_1
from app.voice_lexicon_part_2 import LEXICON_PART_2
from app.voice_lexicon_part_3 import LEXICON_PART_3
from app.voice_lexicon_part_4 import LEXICON_PART_4
from app.voice_lexicon_part_5 import LEXICON_PART_5
from app.voice_lexicon_part_6 import LEXICON_PART_6
from app.voice_lexicon_part_7 import LEXICON_PART_7
from app.voice_lexicon_part_8 import LEXICON_PART_8
from app.voice_lexicon_part_9 import LEXICON_PART_9
from app.voice_lexicon_part_10 import LEXICON_PART_10


# Омографы, на которых Wiktionary выбрал не ту форму. Сверено со stress.py и
# проверено на слух 23.09: в контексте кальяна верны именно эти.
_CORRECTIONS: dict[str, str] = {
    "больше": "бОльше",
    "десяти": "десятИ",
    "дороже": "дорОже",
    "табака": "табакА",
    "цену": "цЕну",
}

LEXICON: dict[str, str] = {
    **LEXICON_PART_1,
    **LEXICON_PART_2,
    **LEXICON_PART_3,
    **LEXICON_PART_4,
    **LEXICON_PART_5,
    **LEXICON_PART_6,
    **LEXICON_PART_7,
    **LEXICON_PART_8,
    **LEXICON_PART_9,
    **LEXICON_PART_10,
    **_CORRECTIONS,
}

ACUTE = "́"
_VOWELS = "аеёиоуыэюя"

# Слово целиком, вместе с метками ударения. Без U+0301 в классе символов regex
# рвал размеченное слово пополам («ни́же» → «ни» + «же»), и каждый обломок
# отдельно искался в словаре: выходило «нИ́жЕ» с двумя ударениями.
_WORD_FINDER = re.compile(r"[а-яёА-ЯЁ́]+")


def _syllables(word: str) -> int:
    return sum(1 for ch in word.lower() if ch in _VOWELS)


def _to_acute(marked: str) -> str:
    """«килогрАмм» → «килогра́мм». В значениях словаря заглавная ровно одна."""
    out: list[str] = []
    for ch in marked:
        if ch.isupper() and ch.lower() in _VOWELS:
            out.append(ch.lower() + ACUTE)
        else:
            out.append(ch)
    return "".join(out)


# Заглавная «Ы» ломает ElevenLabs: он съедает гласную. Замер 24.09 на
# multilingual_v2 с одним seed — одна и та же фраза, разница только в метке:
# «ОбЫчный табАк» → «Обчный табак», «рублЕй вЫручки» → «рублей воручки»,
# а с U+0301 оба слова звучат верно. Русские слова с «ы» не начинаются, и
# заглавная в середине для модели, похоже, не буква. Остальные гласные
# CAPS держат — их и оставляем, как одобрено 22.09.
_CAPS_UNSAFE = "ы"


def _mark_vowel_caps(vowel: str) -> str:
    """Ударная гласная в CAPS-виде.

    «ё» и без метки читается ударной — заглавная «Ё» лишь добавляет тот же риск,
    что и «Ы», поэтому метку снимаем совсем. «ы» отдаём через U+0301.
    """
    low = vowel.lower()
    if low == "ё":
        return low
    if low in _CAPS_UNSAFE:
        return low + ACUTE
    return vowel.upper()


def _to_caps(marked: str) -> str:
    """«килогра́мм» → «килогрАмм»: метку U+0301 переводим в заглавную гласную."""
    out: list[str] = []
    for ch in marked:
        if ch == ACUTE and out:
            out[-1] = _mark_vowel_caps(out[-1])
        else:
            out.append(ch)
    return "".join(out)


def _mark_token(token: str, style: str) -> str:
    if ACUTE in token:
        # stress.py уже высказался — он точнее словаря на омографах.
        return _to_caps(token) if style == "caps" else token
    marked = LEXICON.get(token.lower())
    if marked is None or _syllables(token) < 2:
        # Односложным метка не нужна, а в тексте она читается как сбой.
        return token
    if "ё" in token.lower() and "Ё" not in marked:
        # «ё» и так читается ударной, вторая метка ломает слово: словарь
        # давал «дЕшёвого» → «де́шёвого». Таких записей 657 из 985 020, все
        # из Wiktionary. Без метки TTS читает такое слово верно.
        return token
    if style == "caps":
        marked = "".join(
            _mark_vowel_caps(ch) if ch.isupper() and ch.lower() in _VOWELS else ch
            for ch in marked
        )
    else:
        marked = _to_acute(marked)
    if token[:1].isupper():
        marked = marked[:1].upper() + marked[1:]
    return marked


def apply_caps_stress(text: str, *, style: str = "acute") -> str:
    """Доставляет ударения словам, которых не знает app/stress.py.

    style="acute" — метка U+0301 (OpenAI gpt-4o-mini-tts, его instructions
    описывают именно её). style="caps" — заглавная гласная (ElevenLabs
    multilingual_v2 читает её как ударение, одобрено заказчиком 22.09).

    В обоих случаях в слове остаётся ровно одна метка, регистр исходного
    слова сохраняется.
    """
    if not LEXICON:
        return text

    out: list[str] = []
    pos = 0
    for m in _WORD_FINDER.finditer(text):
        start, end = m.start(), m.end()
        if start > pos:
            out.append(text[pos:start])
        out.append(_mark_token(text[start:end], style))
        pos = end
    if pos < len(text):
        out.append(text[pos:])
    return "".join(out)


if __name__ == "__main__":
    import sys
    sample = sys.argv[1] if len(sys.argv) > 1 else (
        "Килограмм дороже, чаша дешевле, а прибыль с килограмма втрое выше. "
        "Себестоимость забивки ниже. Расход втрое меньше."
    )
    from app import stress
    print("IN   :", sample)
    print("ACUTE:", apply_caps_stress(stress.mark(sample)))
    print("CAPS :", apply_caps_stress(stress.mark(sample), style="caps"))
