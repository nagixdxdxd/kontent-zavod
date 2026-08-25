"""Карта биролов: где перекрыть спикера и чем.

Два источника, как в уроке: сток (бесплатно) и генерация Higgsfield
(уникально). Сначала сток — генерация только если сток пуст.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from app.agents._utils import load_prompt, parse_llm_json
from app.agents.llm import complete
from app.config import settings
from app.integrations import stock
from app.integrations.whisper import Word
from app.montage.stylekit import StyleKit

_PROMPT = load_prompt("broll")


@dataclass
class BRollSlot:
    start: float
    duration: float
    query: str
    reason: str = ""
    path: Path | None = None

    @property
    def end(self) -> float:
        return self.start + self.duration


def _transcript_lines(words: list[Word], *, window: float = 4.0) -> str:
    if not words:
        return ""
    lines: list[str] = []
    bucket: list[Word] = []
    anchor = words[0].start
    for w in words:
        if w.start - anchor >= window and bucket:
            lines.append(f"[{anchor:.1f}] " + " ".join(x.text for x in bucket).strip())
            bucket, anchor = [], w.start
        bucket.append(w)
    if bucket:
        lines.append(f"[{anchor:.1f}] " + " ".join(x.text for x in bucket).strip())
    return "\n".join(lines)


async def plan(
    words: list[Word],
    *,
    duration: float,
    kit: StyleKit,
    dead_spans: list[tuple[float, float]] | None = None,
) -> list[BRollSlot]:
    """``dead_spans`` — участки в таймкодах готового ролика, где картинка
    статична (из скилла Watch). Перебивки в первую очередь идут туда."""
    if not kit.broll.enabled:
        return []
    transcript = _transcript_lines(words)
    if not transcript:
        return []

    max_count = min(kit.broll.max_count, settings.montage_max_broll)
    spans_text = (
        "\n".join(f"- {s:.1f}–{e:.1f} сек" for s, e in dead_spans)
        if dead_spans
        else "не выявлены — ставь перебивки по смыслу речи"
    )
    prompt = _PROMPT.format(
        max_count=max_count,
        style_hints=", ".join(kit.broll.query_hints) or "нейтральный деловой визуал",
        dead_spans=spans_text,
        transcript=transcript,
    )
    try:
        raw = await complete(prompt, max_tokens=1200)
        items = parse_llm_json(raw)
    except Exception as exc:
        logger.warning("broll.plan: LLM failed: {}", exc)
        return []

    slots: list[BRollSlot] = []
    for item in items if isinstance(items, list) else []:
        try:
            start = float(item["start"])
            dur = float(item.get("duration") or kit.broll.clip_sec)
        except (KeyError, TypeError, ValueError):
            continue
        query = str(item.get("query") or "").strip()
        if not query or start < 2.0 or start + dur > duration - 2.0:
            continue
        if slots and start - slots[-1].start < 6.0:
            continue
        slots.append(
            BRollSlot(
                start=start,
                duration=max(1.5, min(dur, 4.0)),
                query=query,
                reason=str(item.get("reason") or ""),
            )
        )
        if len(slots) >= max_count:
            break

    logger.info("broll.plan: {} перебивок", len(slots))
    return slots


async def fetch(slots: list[BRollSlot], work_dir: Path) -> list[BRollSlot]:
    """Скачивает клипы под слоты. Слоты без клипа отбрасываются."""
    if not slots:
        return []
    if not stock.available():
        logger.info("broll.fetch: нет ключей PEXELS_API_KEY/PIXABAY_API_KEY, перебивки пропущены")
        return []

    work_dir.mkdir(parents=True, exist_ok=True)
    filled: list[BRollSlot] = []
    for i, slot in enumerate(slots):
        clips = await stock.search(slot.query, limit=3)
        clip = next((c for c in clips if c.duration_sec >= slot.duration), clips[0] if clips else None)
        if clip is None:
            continue
        try:
            data = await stock.download(clip)
        except Exception as exc:
            logger.warning("broll.fetch: не скачался {!r}: {}", slot.query, exc)
            continue
        path = work_dir / f"broll_{i}.mp4"
        path.write_bytes(data)
        slot.path = path
        filled.append(slot)

    logger.info("broll.fetch: {}/{} перебивок готовы", len(filled), len(slots))
    return filled
