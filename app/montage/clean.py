"""Очистка исходника: паузы, вздохи, слова-паразиты.

Работает по пословным таймкодам Whisper, а не по одной только тишине:
silencedetect не отличает вдох перед словом от паузы между мыслями, а
пословная сетка даёт границы, по которым можно резать, не рубя речь.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from loguru import logger

from app.integrations.whisper import Transcript, Word

# Междометия и слова-паразиты, которые вырезаются, если стоят отдельным
# фрагментом. Внутри осмысленной фразы они не трогаются.
FILLERS = {
    "э", "ээ", "эээ", "а", "аа", "ааа", "м", "мм", "ммм", "мхм", "угу",
    "ну", "вот", "это", "как бы", "типа", "значит", "короче", "так",
    "ну вот", "ну это", "то есть",
}

_PUNCT_RE = re.compile(r"[^\w\s-]", re.UNICODE)


def _norm(text: str) -> str:
    return _PUNCT_RE.sub("", text.lower()).strip()


@dataclass
class KeepRange:
    start: float
    end: float
    text: str = ""

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


@dataclass
class CleanResult:
    keeps: list[KeepRange]
    source_duration: float
    kept_duration: float
    removed_fillers: int

    @property
    def removed_duration(self) -> float:
        return max(0.0, self.source_duration - self.kept_duration)


def build_keep_ranges(
    transcript: Transcript,
    *,
    source_duration: float,
    max_gap_sec: float,
    pad_sec: float,
    drop_fillers: bool = True,
) -> CleanResult:
    words = [w for w in transcript.words if w.end > w.start]
    if not words:
        logger.warning("clean: no word timestamps, keeping the source as-is")
        return CleanResult(
            keeps=[KeepRange(0.0, source_duration)],
            source_duration=source_duration,
            kept_duration=source_duration,
            removed_fillers=0,
        )

    runs: list[list[Word]] = [[words[0]]]
    for prev, cur in zip(words, words[1:], strict=False):
        if cur.start - prev.end >= max_gap_sec:
            runs.append([cur])
        else:
            runs[-1].append(cur)

    kept_runs: list[list[Word]] = []
    removed_fillers = 0
    for run in runs:
        tokens = [_norm(w.text) for w in run if _norm(w.text)]
        if drop_fillers and tokens and all(t in FILLERS for t in tokens):
            removed_fillers += 1
            continue
        kept_runs.append(run)

    keeps: list[KeepRange] = []
    for run in kept_runs:
        start = max(0.0, run[0].start - pad_sec)
        end = min(source_duration or run[-1].end + pad_sec, run[-1].end + pad_sec)
        text = " ".join(w.text for w in run).strip()
        if keeps and start <= keeps[-1].end:
            keeps[-1].end = max(keeps[-1].end, end)
            keeps[-1].text = f"{keeps[-1].text} {text}".strip()
        else:
            keeps.append(KeepRange(start, end, text))

    keeps = [k for k in keeps if k.duration > 0.12]
    kept = sum(k.duration for k in keeps)
    logger.info(
        "clean: {} фрагментов, {:.1f}s из {:.1f}s (вырезано {:.1f}s, паразитов {})",
        len(keeps), kept, source_duration, max(0.0, source_duration - kept), removed_fillers,
    )
    return CleanResult(
        keeps=keeps,
        source_duration=source_duration,
        kept_duration=kept,
        removed_fillers=removed_fillers,
    )


def remap_time(t: float, keeps: list[KeepRange], *, speed: float) -> float | None:
    """Момент исходника → момент готового ролика. None, если он вырезан."""
    speed = speed or 1.0
    offset = 0.0
    for keep in keeps:
        if keep.start <= t <= keep.end:
            return (offset + (t - keep.start)) / speed
        offset += keep.duration
    return None


def remap_span(
    span: tuple[float, float], keeps: list[KeepRange], *, speed: float
) -> tuple[float, float] | None:
    """Интервал исходника → интервал готового ролика.

    Границы, попавшие под нож, подтягиваются к ближайшему уцелевшему
    фрагменту: участок целиком выпадает только если от него ничего не осталось.
    """
    start, end = span
    speed = speed or 1.0
    offset = 0.0
    out_start: float | None = None
    out_end: float | None = None
    for keep in keeps:
        overlap_start = max(start, keep.start)
        overlap_end = min(end, keep.end)
        if overlap_end > overlap_start:
            mapped_start = (offset + (overlap_start - keep.start)) / speed
            mapped_end = (offset + (overlap_end - keep.start)) / speed
            out_start = mapped_start if out_start is None else min(out_start, mapped_start)
            out_end = mapped_end if out_end is None else max(out_end, mapped_end)
        offset += keep.duration
    if out_start is None or out_end is None or out_end <= out_start:
        return None
    return out_start, out_end


def remap_words(transcript: Transcript, keeps: list[KeepRange], *, speed: float) -> list[Word]:
    """Пересчёт таймкодов слов на таймлайн итогового ролика.

    После вырезаний и ускорения исходные таймкоды больше не совпадают с
    картинкой — субтитры и биролы обязаны жить в новой системе координат.
    """
    out: list[Word] = []
    offset = 0.0
    speed = speed or 1.0
    for keep in keeps:
        for w in transcript.words:
            if w.start >= keep.start and w.end <= keep.end:
                out.append(
                    Word(
                        text=w.text,
                        start=(offset + (w.start - keep.start)) / speed,
                        end=(offset + (w.end - keep.start)) / speed,
                    )
                )
        offset += keep.duration
    return out
