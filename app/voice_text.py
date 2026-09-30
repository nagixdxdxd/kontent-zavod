"""Подготовка текста к озвучке: убрать то, на чём синтез спотыкается.

Заказчик слушал ролик задачи 14 и назвал места по секундам: 0:14 и 1:12 —
«прокур» звучит неправильно; 0:41 и 1:22 — обрыв слова посреди фразы; 0:50–0:51
— «дорого» сказано дважды. Разбор показал общее:

  · «прокур» — жаргон, синтез его коверкает;
  · три обрыва из пяти пришлись на ТИРЕ: на нём модель делает резкую отбивку,
    и это слышно как «не договорил и начал заново»;
  · «дорого» стояло в кавычках — на них синтез запнулся и повторил слово
    (проверено по звуку: два одинаковых участка на 49.85 и 50.95 секунде).

Здесь только текст. Проверка готовой озвучки — в `app/voice_qc.py`, а
ударения по всему словарю языка расставляет `app/stress.py` — он же держит
«ма́ржу» и «маржина́льность» (предметный словарь `app/data/stress_extra.tsv`).
"""
from __future__ import annotations

import re

from app import stress
from app.config import settings

# Слова, которые синтез читает неверно. Замена — на то, что звучит правильно и
# не меняет смысла для сотрудника. Только замены по СМЫСЛУ: ударения без
# подмены слова — работа app/stress.py, сюда их больше не добавляем.
REPLACEMENTS: dict[str, str] = {
    # Жаргон закупщиков: синтез читает его как случайный набор звуков.
    "прокур": "пробный вечер",
    "прокура": "пробного вечера",
    "прокуре": "пробном вечере",
    "прокур.": "пробный вечер.",
    # Бренд: аббревиатуру синтез читает как слово «вто». Правило есть в задании
    # сценаристу, но модель его забывает — заказчик 07.09 услышал «ВТО» в ролике.
    "вто": "Вэ-Тэ-О",
}


# Дефисы внутри бренда склеивают его в слово: в озвучке v16 (кадр 3) «Вэ-Тэ-О»
# прозвучало как «ветео» — расшифровка вернула латинское «Veteo». На пробелах
# gpt-4o-mini-tts читает три буквы раздельно. ElevenLabs, наоборот, одобрен
# заказчиком именно на дефисном варианте (anton_bto_2.mp3), поэтому правило
# применяется только на пути OpenAI.
_BRAND_DASHED = re.compile(r"Вэ\s*[-–—]\s*Тэ\s*[-–—]\s*О", re.IGNORECASE)


def spaced_brand(text: str) -> str:
    """«Вэ-Тэ-О» → «Вэ Тэ О»: три буквы, а не одно слово."""
    return _BRAND_DASHED.sub("Вэ Тэ О", text)


# Ударная «е», которую голос истории (Leonid, multilingual_v2) тянет к «и»:
# «Открытая смина» — заказчик 12.09 по ролику 62 услышал сам. Метка ударения не
# помогает, «э» делает «м» твёрдым («смэна»). Заглавная «Е» без метки дала
# «смену» в 8 дублях из 8 (проверка на слух 12.09). Ставится ПОСЛЕ разметки
# ударений: иначе модель ударений снова повесит метку на эту «е».
_HELD_VOWELS = (
    (re.compile(r"\b([Сс]м)е\u0301(н)"), r"\1Е\2"),
)


def hold_vowels(text: str) -> str:
    """Ударная «е» там, где синтез читает её как «и», — заглавной буквой."""
    for pattern, repl in _HELD_VOWELS:
        text = pattern.sub(repl, text)
    return text


# Цифры синтез читает в именительном падеже и невпопад: «против 43» прозвучало
# как «против сорок трёх» (заказчик 07.09). Число словами ставит код: после
# предлогов родительного падежа — в родительном («против сорока трёх»),
# иначе — в именительном («двести сорок восемь рублей»).
_GEN_PREPS = ("против", "от", "до", "из", "у", "без", "для", "около", "после",
              "вместо", "кроме", "среди", "свыше", "более", "менее", "больше",
              "меньше", "вокруг", "с", "со", "из-за", "вроде", "порядка")
_GEN_UNITS = {1: "одного", 2: "двух", 3: "трёх", 4: "четырёх", 5: "пяти", 6: "шести",
              7: "семи", 8: "восьми", 9: "девяти", 10: "десяти", 11: "одиннадцати",
              12: "двенадцати", 13: "тринадцати", 14: "четырнадцати", 15: "пятнадцати",
              16: "шестнадцати", 17: "семнадцати", 18: "восемнадцати", 19: "девятнадцати"}
# Ударения проставлены здесь же: словарь ударений знает птицу «соро́ку», а не
# числительное «сорока́», и после «против сорока́» ставил бы птичье ударение.
_GEN_TENS = {20: "двадцати́", 30: "тридцати́", 40: "сорока́", 50: "пяти́десяти",
             60: "шести́десяти", 70: "семи́десяти", 80: "восьми́десяти", 90: "девяно́ста"}
_GEN_HUNDREDS = {100: "ста", 200: "двухсо́т", 300: "трёхсо́т", 400: "четырёхсо́т",
                 500: "пятисо́т", 600: "шестисо́т", 700: "семисо́т", 800: "восьмисо́т",
                 900: "девятисо́т"}
# Существительные женского рода, с которыми «1/2» звучат как «одна/две».
_FEMININE = ("тысяч", "чаш", "банк", "коробк", "смен", "минут", "недел", "копе",
             "порци", "пачк", "точк", "скидк", "цен", "позици", "партии", "парти")


def _gen_under_thousand(n: int) -> list[str]:
    parts: list[str] = []
    if n >= 100:
        parts.append(_GEN_HUNDREDS[n // 100 * 100])
        n %= 100
    if n >= 20:
        parts.append(_GEN_TENS[n // 10 * 10])
        n %= 10
    if n:
        parts.append(_GEN_UNITS[n])
    return parts


def _genitive(n: int, following: str = "") -> str:
    """Родительный падеж количественного числительного, 1…999 999."""
    if n == 0:
        return "нуля"
    parts: list[str] = []
    thousands, rest = divmod(n, 1000)
    if thousands:
        if thousands == 1:
            parts += ["одной", "тысячи"]
        else:
            parts += _gen_under_thousand(thousands) + ["тысяч"]
    parts += _gen_under_thousand(rest)
    if parts[-1] == "одного" and following.lower().startswith(_FEMININE):
        parts[-1] = "одной"   # «у одной чаши», а не «у одного чаши»
    return " ".join(parts)


def _nominative(num: str, following: str) -> str:
    from num2words import num2words

    value = float(num.replace(",", ".")) if ("," in num or "." in num) else int(num)
    words = num2words(value, lang="ru")
    if isinstance(value, int) and following.lower().startswith(_FEMININE):
        # num2words склоняет только «тысячу»; «2 чаши» иначе выйдут «два чаши».
        words = re.sub(r"\bодин$", "одна", words)
        words = re.sub(r"\bдва$", "две", words)
    return words


_NUMBER = re.compile(r"(?<![\w-])(\d+(?:[.,]\d+)?)(%?)(?=[^\w]|$)")


def _numbers_to_words(text: str) -> str:
    def swap(m: re.Match) -> str:
        num, percent = m.group(1), m.group(2)
        before = text[:m.start()].rstrip()
        prev = before.split()[-1].lower() if before else ""
        after = text[m.end():].lstrip()
        following = after.split()[0] if after else ""
        if percent:
            following = "процент"
        genitive = prev in _GEN_PREPS and "," not in num and "." not in num
        words = _genitive(int(num), following) if genitive else _nominative(num, following)
        if percent:
            n = int(num) if num.isdigit() else 5
            tail = ("процентов" if genitive or n % 100 in range(11, 20) or n % 10 in (0, 5, 6, 7, 8, 9)
                    else "процент" if n % 10 == 1 else "процента")
            words = f"{words} {tail}"
        return words

    return _NUMBER.sub(swap, text)

_WORD = re.compile(r"[А-Яа-яЁёA-Za-z]+[.,!?;:]?")


def _replace_words(text: str) -> str:
    def swap(m: re.Match) -> str:
        raw = m.group(0)
        tail = raw[-1] if raw[-1] in ".,!?;:" else ""
        body = raw[:-1] if tail else raw
        fixed = REPLACEMENTS.get(body.lower())
        if fixed is None:
            return raw
        # Сохраняем заглавную букву, если слово стояло в начале предложения.
        if body[:1].isupper():
            fixed = fixed[:1].upper() + fixed[1:]
        return fixed + tail

    return _WORD.sub(swap, text)


def _fix_dashes(text: str) -> str:
    """Тире — в точку или запятую, смотря по месту.

    «Вторая — это маржа» превращаем в «Вторая. Это маржа»: смысловой акцент
    сохраняется, а резкой отбивки посреди фразы больше нет. Тире в перечислении
    («три-четыре чаши») не трогаем — это дефис, он в слове.
    """
    text = re.sub(r"\s+[—–]\s+(это|значит)\b",
                  lambda m: ". " + m.group(1).capitalize(), text, flags=re.IGNORECASE)
    text = re.sub(r"([.!?])\s*[—–]\s*", r"\1 ", text)
    return re.sub(r"\s+[—–]\s+", ", ", text)


def _drop_quotes(text: str) -> str:
    """Кавычки вокруг одного-двух слов убираем.

    На них синтез спотыкается и повторяет слово: «дорого» прозвучало дважды
    подряд. Смысл от снятых кавычек не страдает — это не цитата, а выделение.
    """
    return re.sub(r"[«\"„]([^«»\"“”]{1,40})[»\"“”]", r"\1", text)


def for_speech(text: str) -> str:
    """Текст, готовый к синтезу."""
    out = _drop_quotes(text)
    out = _fix_dashes(out)
    out = _numbers_to_words(out)
    out = _replace_words(out)
    if settings.voice_stress_marks:
        out = stress.mark(out)
    return re.sub(r"\s{2,}", " ", out).strip()
