"""Style Kit — контракт визуального стиля монтажа.

Один JSON-файл на бренд в ``stylekits/``. Монтажёр не решает, как выглядит
ролик — он читает кит. Отсюда же берётся масштабирование: один исходник,
прогнанный через N китов, даёт N разных роликов.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Literal

from loguru import logger
from pydantic import BaseModel, Field

from app.config import settings

_ROOT = Path(__file__).resolve().parents[2]


class Subtitles(BaseModel):
    enabled: bool = True
    font: str = "PT Sans"
    size_px: int = 64
    bold: bool = True
    uppercase: bool = False
    # &HAABBGGRR — ASS-порядок каналов (не RGB).
    primary_color: str = "&H00FFFFFF"
    highlight_color: str = "&H0000D7FF"
    outline_color: str = "&H00000000"
    outline_px: int = 3
    shadow_px: int = 2
    # 2 = снизу по центру (ASS numpad-нумерация).
    alignment: int = 2
    margin_v_px: int = 140
    max_chars: int = 32
    # Слова отрицания подаются визуальным разрывом — приём из урока.
    negation_strike: bool = True
    negation_words: list[str] = Field(
        default_factory=lambda: ["не", "нет", "никогда", "нельзя", "без"]
    )


class Transition(BaseModel):
    kind: Literal["cut", "fade", "glitch"] = "cut"
    # Полная длительность склейки; делится поровну на конец и начало кадров.
    duration_sec: float = 0.7

    @property
    def half_sec(self) -> float:
        return round(self.duration_sec / 2, 3)


class Rhythm(BaseModel):
    """Карта ритмов: темп определяет частоту смены кадра (punch-in)."""

    active_sec: float = 2.5
    moderate_active_sec: float = 3.5
    moderate_sec: float = 5.0
    # Сила наезда на смене кадра. 1.0 = без наезда.
    punch_zoom: float = 1.12


class BRoll(BaseModel):
    enabled: bool = True
    max_count: int = 6
    clip_sec: float = 2.5
    # Подсказки поиску по стокам — задают визуальный характер перебивок.
    query_hints: list[str] = Field(default_factory=list)


class Intro(BaseModel):
    # Путь относительно корня репозитория; пусто = без интро.
    clip_path: str = ""
    sound_path: str = ""


class StyleKit(BaseModel):
    name: str
    label: str = ""
    width: int = 1920
    height: int = 1080
    fps: int = 30
    speed: float = 1.15
    font_primary: str = "PT Sans"
    font_secondary: str = "PT Sans Narrow"
    color_accent: str = "#E8B84B"
    color_bg: str = "#0B0B0C"
    intro: Intro = Field(default_factory=Intro)
    subtitles: Subtitles = Field(default_factory=Subtitles)
    transition: Transition = Field(default_factory=Transition)
    rhythm: Rhythm = Field(default_factory=Rhythm)
    broll: BRoll = Field(default_factory=BRoll)

    def resolve(self, rel_path: str) -> Path | None:
        if not rel_path:
            return None
        p = Path(rel_path)
        if not p.is_absolute():
            p = _ROOT / p
        return p if p.exists() else None


def kits_dir() -> Path:
    d = Path(settings.montage_stylekits_dir)
    return d if d.is_absolute() else _ROOT / d


@lru_cache(maxsize=32)
def load(name: str | None = None) -> StyleKit:
    name = name or settings.montage_stylekit
    path = kits_dir() / f"{name}.json"
    if not path.exists():
        logger.warning("stylekit: {} not found, falling back to defaults", path)
        return StyleKit(name=name)
    kit = StyleKit.model_validate(json.loads(path.read_text(encoding="utf-8")))
    logger.info("stylekit: loaded {!r} ({})", kit.name, path)
    return kit


def available() -> list[str]:
    d = kits_dir()
    return sorted(p.stem for p in d.glob("*.json")) if d.exists() else []
