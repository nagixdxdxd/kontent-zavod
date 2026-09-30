"""Слой надписей поверх готового ролика: номер раздела и цифра из речи.

Заказчик 30.09: «темы и подтемы нужно всегда нумеровать, и где идёт речь о
цифрах, обязательно должно быть поле, где идёт текстовая строка или
закрепление этой информации коротко».

Раньше числа рисовала сама модель ВНУТРИ кадра — мелом на доске, маркером на
флип-чарте, от руки в блокноте. Отсюда и «244000», написанное в блокноте
дважды, и общее ощущение несовременности: поверх картинки не было ни одного
слоя, всё держалось на том, что сумела нарисовать модель.

Второе следствие, менее очевидное. Требование цифры в кадре спорило с запретом
реквизита с текстом рядом с нашей этикеткой, и 29.09 его пришлось снять для
товарных планов совсем: «нужна и банка, и цифра — разведи их по двум разным
планам». Слой поверх картинки с этим запретом не спорит вовсе — цифра может
стоять на любом плане, включая товарный.

Числа берём из РЕЧИ, а не из `image`: в сценарии они записаны словами
(«восемьдесят одну тысячу шестьсот»), потому что так их читает синтез.
`voice_qc.numbers` разбирает их обратно в значения.
"""
from __future__ import annotations

import re
from pathlib import Path

from loguru import logger

from app.config import settings
from app import voice_qc

# Первый существующий шрифт из списка. На маке — системный SF Pro, в образе
# воркера — PT Sans из `fonts-paratype` (стоит в Dockerfile ради субтитров).
# Оба содержат знак рубля U+20BD; Arial и Verdana рисуют на его месте пустой
# квадрат, поэтому их здесь нет.
_FONT_CANDIDATES = (
    "/System/Library/Fonts/SFNS.ttf",
    "/usr/share/fonts/truetype/paratype-pt-sans/PTS75F.ttf",
    "/usr/share/fonts/truetype/paratype/PTS75F.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
)

_GOLD = "0xC9A227"
_WHITE = "0xF2EFE9"
_FADE = 0.3
# Номер раздела висит столько и уходит: дальше он спорит с цифрой.
_CHAPTER_SEC = 2.6
# Цифра появляется, когда её уже произнесли, и держится до конца плана.
_VALUE_AT = 0.45
_VALUE_MAX_SEC = 3.6
# Больше двух чисел на план зритель не считывает.
_MAX_VALUES = 2
# Числа мельче показываем только с единицей измерения: «3» само по себе
# («иногда три чаши») на экране ничего не значит.
_BARE_FLOOR = 100

_RUB = re.compile(r"\bрубл", re.IGNORECASE)
_PCT = re.compile(r"\bпроцент", re.IGNORECASE)
_GRAM = re.compile(r"\bграмм", re.IGNORECASE)


def font_path() -> str | None:
    if settings.titles_font:
        return settings.titles_font if Path(settings.titles_font).exists() else None
    for p in _FONT_CANDIDATES:
        if Path(p).exists():
            return p
    return None


def _grouped(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def values_for(text: str) -> list[str]:
    """Что писать на экране для этого плана: до двух готовых строк.

    Единицу измерения вешаем ПО СОСЕДСТВУ, а не по наличию слова в плане.
    Иначе «из баночки двадцать грамм выходит две, иногда три чаши» даёт
    «2 г»: слово «грамм» в тексте есть, но относится оно к другому числу.
    Поэтому текст режется по словам-единицам, и числа берутся из того куска,
    который этой единицей заканчивается.
    """
    text = text or ""
    if not text.strip():
        return []
    marks = sorted(
        [(m.start(), settings.titles_currency) for m in _RUB.finditer(text)]
        + [(m.start(), "%") for m in _PCT.finditer(text)]
        + [(m.start(), "г") for m in _GRAM.finditer(text)]
    )
    out: list[str] = []
    seen: set[int] = set()
    cursor = 0
    for pos, unit in marks:
        for n in voice_qc.numbers(text[cursor:pos]):
            if n in seen:
                continue
            seen.add(n)
            out.append(f"{_grouped(n)} {unit}")
        cursor = pos
    # Хвост без единицы: сюда попадает «двести сорок четыре тысячи», где
    # «рублей» осталось в предыдущем предложении. Мелкие числа не выносим —
    # «три чаши» на экране ничего не закрепляет.
    for n in voice_qc.numbers(text[cursor:]):
        if n not in seen and n >= _BARE_FLOOR:
            seen.add(n)
            out.append(_grouped(n))
    return out[:_MAX_VALUES]


def _alpha(a: float, b: float) -> str:
    return (f"if(lt(t,{a:.2f}),0,"
            f"if(lt(t,{a + _FADE:.2f}),(t-{a:.2f})/{_FADE},"
            f"if(lt(t,{b - _FADE:.2f}),1,"
            f"if(lt(t,{b:.2f}),({b:.2f}-t)/{_FADE},0))))")


def _draw(text: str, *, font: str, size: int, color: str, x: str, y: str,
          a: float, b: float) -> str:
    # expansion=none обязателен: иначе drawtext разбирает текст как формат, и
    # одиночный «%» съедает строку целиком — молча, без ошибки.
    return (f"drawtext=expansion=none:fontfile='{font}':text='{text}':"
            f"fontsize={size}:fontcolor={color}:x={x}:y={y}:"
            f"shadowcolor=black@0.55:shadowx=2:shadowy=3:"
            f"alpha='{_alpha(a, b)}':enable='between(t,{a:.2f},{b:.2f})'")


def build(texts: list[str], durs: list[float]) -> str:
    """Цепочка фильтров для ffmpeg. Пустая строка — рисовать нечего."""
    if not settings.story_titles:
        return ""
    font = font_path()
    if font is None:
        logger.warning("titles: шрифт не найден, слой надписей пропущен")
        return ""

    chain: list[str] = []
    t = 0.0
    total = len(texts)
    for i, (text, dur) in enumerate(zip(texts, durs, strict=True), start=1):
        start, end = t, t + dur
        t = end

        ch_end = min(start + _CHAPTER_SEC, end)
        if ch_end - start > 2 * _FADE:
            chain.append(_draw(f"{i:02d}/{total:02d}", font=font, size=44, color=_GOLD,
                               x="110", y="96", a=start, b=ch_end))
            chain.append(f"drawbox=x=110:y=156:w=150:h=2:color={_GOLD}@0.8:t=fill:"
                         f"enable='between(t,{start:.2f},{ch_end:.2f})'")

        vals = values_for(text)
        if not vals:
            continue
        v_start = start + dur * _VALUE_AT
        span = min(end - v_start, _VALUE_MAX_SEC) / len(vals)
        if span <= 2 * _FADE:
            continue
        for k, val in enumerate(vals):
            a = v_start + k * span
            chain.append(_draw(val, font=font, size=88, color=_WHITE,
                               x="110", y="h-250", a=a, b=a + span))
            chain.append(f"drawbox=x=110:y=h-135:w=210:h=3:color={_GOLD}@0.9:t=fill:"
                         f"enable='between(t,{a + _FADE:.2f},{a + span - _FADE:.2f})'")

    logger.info("titles: {} надписей на {} планов", len(chain), total)
    return ",".join(chain)
