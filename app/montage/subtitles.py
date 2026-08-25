"""Субтитры в стиле кита: пословная подсветка, ASS.

Событие на слово, а не на строку: подсвечивается ровно то слово, которое
звучит, остальная строка остаётся на месте. Слова отрицания подаются
зачёркиванием — приём из стайл-кита.
"""
from __future__ import annotations

import re
from pathlib import Path

from loguru import logger

from app.integrations.whisper import Word
from app.montage.stylekit import StyleKit

_PUNCT_RE = re.compile(r"[^\w\s-]", re.UNICODE)
_REPEAT_RE = re.compile(r"(.)\1+", re.UNICODE)

# Междометия, которые не печатаются в титрах. Из звука они никуда не деваются —
# резать отдельные слова внутри фразы слышно, а в титрах это просто мусор.
# «а», «и», «о» поодиночке НЕ трогаем: это союзы, а не мычание.
_FILLER_TOKENS = {"э", "м", "н", "ам", "эм", "угу", "ага", "мхм", "мгм", "мда"}


def _is_filler(token: str) -> bool:
    bare = _PUNCT_RE.sub("", token.lower()).replace("-", "").strip()
    if not bare:
        return False
    # Растянутые формы («а-а-а», «эээ», «м-м-м») — один и тот же символ подряд.
    if len(bare) > 1 and len(set(bare)) == 1:
        return True
    return _REPEAT_RE.sub(r"\1", bare) in _FILLER_TOKENS


def _ts(seconds: float) -> str:
    seconds = max(0.0, seconds)
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "(").replace("}", ")")


def _group_lines(words: list[Word], max_chars: int) -> list[list[Word]]:
    lines: list[list[Word]] = []
    current: list[Word] = []
    length = 0
    for w in words:
        token = w.text.strip()
        if not token:
            continue
        # Новая строка по длине или по паузе — пауза значит новую мысль.
        gap = current and (w.start - current[-1].end) > 0.7
        if current and (length + len(token) + 1 > max_chars or gap):
            lines.append(current)
            current, length = [], 0
        current.append(w)
        length += len(token) + 1
    if current:
        lines.append(current)
    return lines


def build_ass(words: list[Word], kit: StyleKit, out_path: Path) -> Path:
    sub = kit.subtitles
    negations = {n.lower() for n in sub.negation_words}

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {kit.width}
PlayResY: {kit.height}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Main,{sub.font},{sub.size_px},{sub.primary_color},{sub.primary_color},{sub.outline_color},&H80000000,{-1 if sub.bold else 0},0,0,0,100,100,0,0,1,{sub.outline_px},{sub.shadow_px},{sub.alignment},80,80,{sub.margin_v_px},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    # Строки режутся по исходной речи — со всеми междометиями. Иначе выброшенное
    # «а-а-а» превращается в паузу, строка рвётся на этом месте и титр мигает.
    # Прячем междометия уже внутри строки: время они занимают, текста не дают.
    lines = _group_lines(words, sub.max_chars)
    # Событие тянется до начала следующего слова: иначе в паузах между словами
    # строка пропадает и субтитр мигает. Границы считаются сквозным списком —
    # если считать внутри строки, её хвост наезжает на начало следующей и обе
    # строки на мгновение висят вместе.
    flat = [w for line in lines for w in line]
    ends = [
        flat[i + 1].start if i + 1 < len(flat) else w.end + 0.35
        for i, w in enumerate(flat)
    ]
    span_of = {i: (w.start, ends[i]) for i, w in enumerate(flat)}
    pos = 0

    dropped = 0
    events: list[str] = []
    for line in lines:
        spans = [span_of[pos + i] for i in range(len(line))]
        pos += len(line)
        visible = [w for w in line if not _is_filler(w.text)]
        dropped += len(line) - len(visible)
        if not visible:
            continue

        for active, (ev_start, ev_end) in zip(line, spans, strict=True):
            parts: list[str] = []
            for w in visible:
                token = w.text.strip()
                if sub.uppercase:
                    token = token.upper()
                token = _escape(token)
                bare = _PUNCT_RE.sub("", w.text.lower()).strip()
                tags = ""
                if sub.negation_strike and bare in negations:
                    tags += r"{\s1}"
                # Пока звучит междометие, строка висит без подсветки.
                if w is active:
                    tags += "{\\c" + sub.highlight_color + "}"
                    parts.append(f"{tags}{token}" + "{\\r}")
                else:
                    parts.append(f"{tags}{token}" + ("{\\r}" if tags else ""))
            text = " ".join(parts)
            events.append(
                f"Dialogue: 0,{_ts(ev_start)},{_ts(ev_end)},Main,,0,0,0,,{text}"
            )

    out_path.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    logger.info(
        "subtitles: {} событий → {} (междометий не напечатано: {})",
        len(events), out_path.name, dropped,
    )
    return out_path
