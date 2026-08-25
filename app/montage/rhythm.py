"""Карта ритмов: темп речи → частота смены кадра.

Исходник — одна говорящая голова, физической «смены кадра» в нём нет.
Ритм создаётся наездом (punch-in): чередованием общего плана и крупного.
Точки смены сажаются на паузы между словами, иначе рез рубит слово.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from loguru import logger

from app.integrations.whisper import Word
from app.montage.stylekit import StyleKit

Tempo = Literal["active", "moderate_active", "moderate"]


@dataclass
class Shot:
    start: float
    end: float
    zoom: float

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


@dataclass
class RhythmMap:
    tempo: Tempo
    interval_sec: float
    wpm: float
    shots: list[Shot]


def _snap_to_gap(t: float, words: list[Word], *, window: float = 0.6) -> float:
    """Сдвинуть точку реза в ближайшую паузу между словами."""
    best, best_dist = t, window
    for prev, cur in zip(words, words[1:], strict=False):
        if cur.start <= prev.end:
            continue
        mid = (prev.end + cur.start) / 2
        dist = abs(mid - t)
        if dist < best_dist:
            best, best_dist = mid, dist
    return best


def build(
    words: list[Word],
    *,
    duration: float,
    kit: StyleKit,
    punch_safe: bool = True,
    max_zoom: float | None = None,
) -> RhythmMap:
    """``punch_safe``/``max_zoom`` приходят из скилла Watch: если в кадре нет
    запаса, наезд обрежет голову — тогда ритм строится без наездов."""
    wpm = (len(words) / duration * 60) if duration > 0 else 0.0

    if wpm >= 150:
        tempo: Tempo = "active"
        interval = kit.rhythm.active_sec
    elif wpm >= 115:
        tempo = "moderate_active"
        interval = kit.rhythm.moderate_active_sec
    else:
        tempo = "moderate"
        interval = kit.rhythm.moderate_sec

    punch = kit.rhythm.punch_zoom
    if not punch_safe:
        punch = 1.0
    elif max_zoom is not None:
        punch = min(punch, max(1.0, max_zoom))

    shots: list[Shot] = []
    t = 0.0
    idx = 0
    while t < duration - 0.4:
        end = _snap_to_gap(min(t + interval, duration), words)
        if end - t < interval * 0.4:  # снап схлопнул слот — берём как есть
            end = min(t + interval, duration)
        zoom = 1.0 if idx % 2 == 0 else punch
        shots.append(Shot(start=t, end=min(end, duration), zoom=zoom))
        t = shots[-1].end
        idx += 1

    if not shots:
        shots = [Shot(0.0, duration, 1.0)]

    logger.info(
        "rhythm: {} ({:.0f} слов/мин) → смена кадра каждые {}s, {} планов, наезд ×{}",
        tempo, wpm, interval, len(shots), round(punch, 3),
    )
    return RhythmMap(tempo=tempo, interval_sec=interval, wpm=wpm, shots=shots)
