"""Скилл Watch — «глаза» монтажёра.

Раскадровка исходника и разбор vision-моделью. Вывод структурный, а не
текстовый: им управляются наезды (где нет запаса в кадре — не наезжаем) и
карта биролов (мёртвые участки перекрываем перебивкой).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from loguru import logger

from app.agents._utils import parse_llm_json
from app.agents.llm import complete_with_images
from app.config import settings
from app.montage import ffmpeg

# Потолок на число кадров в один запрос — иначе на часовом исходнике
# запрос раздувается до сотен картинок.
_MAX_FRAMES = 20

_PROMPT = """Ты — монтаж-режиссёр. Перед тобой раскадровка ролика. Кадры идут по
порядку, их таймкоды в секундах: {timestamps}.

Оцени материал и верни JSON:

```json
{{
  "summary": "2-4 предложения: композиция, жестикуляция, свет",
  "punch_safe": true,
  "max_zoom": 1.15,
  "dead_spans": [[30.0, 40.0]],
  "issues": ["смена света на 60-й секунде"]
}}
```

Правила:
- `punch_safe` — можно ли наезжать на кадр, не обрезая голову и руки. Если
  спикер снят крупно и запаса сверху нет — `false`.
- `max_zoom` — предельный коэффициент наезда, при котором композиция не
  разваливается. От 1.0 (наезд запрещён) до 1.3.
- `dead_spans` — участки, где визуально ничего не происходит: статичный кадр,
  спикер не жестикулирует, картинка не меняется. Кандидаты на перебивку.
  Границы — в секундах исходника, по таймкодам кадров. Если таких нет — [].
- `issues` — реальные проблемы съёмки. Если всё чисто — [].

Только JSON, без пояснений вокруг."""


@dataclass
class WatchReport:
    frames: list[Path]
    interval_sec: int
    notes: str = ""
    # Наезды разрешены и до какого предела.
    punch_safe: bool = True
    max_zoom: float = 1.3
    # Визуально мёртвые участки в таймкодах исходника.
    dead_spans: list[tuple[float, float]] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)


def _parse(raw: str) -> dict:
    data = parse_llm_json(raw)
    return data if isinstance(data, dict) else {}


async def analyze(video: Path, work_dir: Path) -> WatchReport:
    interval = settings.montage_watch_interval_sec
    frames = await ffmpeg.extract_frames(video, work_dir / "frames", interval_sec=interval)
    if not frames:
        return WatchReport(frames=[], interval_sec=interval)

    # Равномерная выборка, чтобы покрыть весь хронометраж, а не первые минуты.
    step = max(1, len(frames) // _MAX_FRAMES)
    indexed = list(enumerate(frames))[::step][:_MAX_FRAMES]
    timestamps = [round(i * interval, 1) for i, _ in indexed]

    try:
        raw = await complete_with_images(
            _PROMPT.format(timestamps=", ".join(f"{t}с" for t in timestamps)),
            [p.read_bytes() for _, p in indexed],
            max_tokens=900,
        )
        data = _parse(raw)
    except Exception as exc:
        logger.warning("watch.analyze: vision failed: {}", exc)
        data = {}

    spans: list[tuple[float, float]] = []
    for span in data.get("dead_spans") or []:
        try:
            start, end = float(span[0]), float(span[1])
        except (TypeError, ValueError, IndexError):
            continue
        if end > start:
            spans.append((start, end))

    try:
        max_zoom = min(1.3, max(1.0, float(data.get("max_zoom", 1.3))))
    except (TypeError, ValueError):
        max_zoom = 1.3

    report = WatchReport(
        frames=frames,
        interval_sec=interval,
        notes=str(data.get("summary") or "").strip(),
        punch_safe=bool(data.get("punch_safe", True)),
        max_zoom=max_zoom,
        dead_spans=spans,
        issues=[str(i) for i in (data.get("issues") or [])],
    )
    logger.info(
        "watch.analyze: {} кадров ({} в разборе), наезд={} до ×{}, мёртвых участков {}",
        len(frames), len(indexed), "да" if report.punch_safe else "нет",
        report.max_zoom, len(report.dead_spans),
    )
    if report.issues:
        logger.info("watch.analyze: замечания — {}", "; ".join(report.issues))
    return report
