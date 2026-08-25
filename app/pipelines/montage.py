"""AI-монтажёр: отснятый исходник → готовый ролик в стиле кита.

Отличается от ``video.py`` входом: там мы генерируем ролик из брифа, здесь
монтируем то, что уже сняли. Общее — стайл-кит, QC и приёмка через бота.
"""
from __future__ import annotations

import json
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from loguru import logger

from app.config import settings
from app.db.models import Asset, AssetKind, Task, TaskStatus
from app.db.session import get_session
from app.integrations import whisper
from app.montage import assemble, broll, clean, ffmpeg, rhythm, stylekit, subtitles, takes, watch
from app.pipelines.steps import step_mark_review
from app.storage.s3 import storage


@dataclass
class MontageReport:
    stylekit: str
    source_duration: float
    final_duration: float
    fragments: int
    removed_fillers: int
    tempo: str
    shots: int
    broll_used: int
    punch_zoom: float = 1.0
    takes_total: int = 0
    takes_dropped: int = 0
    takes_dropped_sec: float = 0.0
    takes_by_category: dict[str, int] = field(default_factory=dict)
    watch_notes: str = ""
    watch_issues: list[str] = field(default_factory=list)
    dead_spans: int = 0
    broll_queries: list[str] = field(default_factory=list)

    @property
    def tightened_pct(self) -> float:
        if self.source_duration <= 0:
            return 0.0
        return round((1 - self.final_duration / self.source_duration) * 100, 1)


async def montage_file(
    src: Path,
    *,
    out_path: Path,
    kit_name: str | None = None,
    work_dir: Path | None = None,
    use_broll: bool = True,
    use_takes: bool = True,
) -> MontageReport:
    kit = stylekit.load(kit_name)
    tmp_ctx: tempfile.TemporaryDirectory | None = None
    if work_dir is None:
        tmp_ctx = tempfile.TemporaryDirectory(prefix="montage_")
        work_dir = Path(tmp_ctx.name)
    work_dir.mkdir(parents=True, exist_ok=True)

    try:
        info = await ffmpeg.probe(src)
        logger.info(
            "montage: {} — {:.1f}s, {}x{}, {} fps",
            src.name, info.duration_sec, info.width, info.height, info.fps,
        )
        if not info.has_audio:
            raise ffmpeg.MontageError("в исходнике нет звуковой дорожки — монтировать нечего")

        # 1. Транскрибация с пословными таймкодами.
        audio = await ffmpeg.extract_audio(src, work_dir / "audio.mp3")
        transcript = await whisper.transcribe_words(audio.read_bytes(), filename=audio.name)

        # 2. Скилл Watch — разбор видеоряда.
        report_watch = await watch.analyze(src, work_dir)

        # 3. Отбор дублей: фальстарты, повторные заходы, реплики оператору.
        selection: takes.TakeSelection | None = None
        if use_takes and settings.montage_take_selection:
            selection = await takes.select(transcript)
            transcript = selection.transcript

        # 4. Очистка: паузы, вздохи, слова-паразиты.
        cleaned = clean.build_keep_ranges(
            transcript,
            source_duration=info.duration_sec,
            max_gap_sec=settings.montage_min_silence_sec,
            pad_sec=settings.montage_keep_pad_sec,
        )
        if not cleaned.keeps:
            raise ffmpeg.MontageError("после очистки не осталось ни одного фрагмента речи")

        # 5. Рез + ускорение.
        cut_path = await assemble.cut_and_speed(src, cleaned.keeps, kit, work_dir / "01_cut.mp4")
        final_words = clean.remap_words(transcript, cleaned.keeps, speed=kit.speed)
        final_duration = (await ffmpeg.probe(cut_path)).duration_sec

        # 6. Карта ритмов → наезды. Watch решает, безопасен ли наезд вообще.
        rhythm_map = rhythm.build(
            final_words,
            duration=final_duration,
            kit=kit,
            punch_safe=report_watch.punch_safe,
            max_zoom=report_watch.max_zoom,
        )
        current = await assemble.apply_rhythm(cut_path, rhythm_map.shots, kit, work_dir / "02_rhythm.mp4")

        # 7. Биролы. Мёртвые участки Watch переводим в таймкоды готового ролика.
        dead_spans = [
            mapped
            for span in report_watch.dead_spans
            if (mapped := clean.remap_span(span, cleaned.keeps, speed=kit.speed)) is not None
        ]
        slots: list[broll.BRollSlot] = []
        if use_broll and kit.broll.enabled:
            planned = await broll.plan(
                final_words, duration=final_duration, kit=kit, dead_spans=dead_spans
            )
            slots = await broll.fetch(planned, work_dir / "broll")
            current = await assemble.overlay_broll(current, slots, kit, work_dir / "03_broll.mp4")

        # 8. Субтитры.
        if kit.subtitles.enabled and final_words:
            ass_path = subtitles.build_ass(final_words, kit, work_dir / "subs.ass")
            current = await assemble.burn_subtitles(current, ass_path, kit, work_dir / "04_subs.mp4")

        # 9. Интро.
        current = await assemble.prepend_intro(current, kit, work_dir / "05_intro.mp4")

        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(current.read_bytes())

        report = MontageReport(
            stylekit=kit.name,
            source_duration=round(info.duration_sec, 2),
            final_duration=round((await ffmpeg.probe(out_path)).duration_sec, 2),
            fragments=len(cleaned.keeps),
            removed_fillers=cleaned.removed_fillers,
            tempo=rhythm_map.tempo,
            shots=len(rhythm_map.shots),
            broll_used=len(slots),
            punch_zoom=max((s.zoom for s in rhythm_map.shots), default=1.0),
            takes_total=len(selection.units) if selection else 0,
            takes_dropped=len(selection.dropped) if selection else 0,
            takes_dropped_sec=round(selection.dropped_duration, 1) if selection else 0.0,
            takes_by_category=selection.by_category if selection else {},
            watch_notes=report_watch.notes,
            watch_issues=report_watch.issues,
            dead_spans=len(dead_spans),
            broll_queries=[s.query for s in slots],
        )
        logger.info(
            "montage: готово — {:.1f}s → {:.1f}s (−{}%), кит {!r}",
            report.source_duration, report.final_duration, report.tightened_pct, kit.name,
        )
        return report
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


async def run_montage(task_id: int, *, kit_name: str | None = None) -> None:
    """Монтаж задачи из очереди: исходник из S3 → рендер обратно в S3."""
    async with get_session() as session:
        task = await session.get(Task, task_id)
        if task is None:
            logger.error("run_montage: task_id={} not found", task_id)
            return
        task.status = TaskStatus.in_progress
        source_asset_id = task.source_asset_id

    if not source_asset_id:
        async with get_session() as session:
            t = await session.get(Task, task_id)
            if t:
                t.status = TaskStatus.failed
                t.error = "montage: нет исходного видео"
        return

    try:
        async with get_session() as session:
            asset = await session.get(Asset, source_asset_id)
            s3_key = asset.s3_key if asset else None
        if not s3_key:
            raise ffmpeg.MontageError("исходный ассет не найден")

        with tempfile.TemporaryDirectory(prefix=f"montage_{task_id}_") as tmp:
            work_dir = Path(tmp)
            src = work_dir / "source.mp4"
            src.write_bytes(storage.get(settings.s3_bucket_raw, s3_key))
            out_path = work_dir / "render.mp4"

            report = await montage_file(
                src, out_path=out_path, kit_name=kit_name, work_dir=work_dir / "work"
            )

            render_key = f"tasks/{task_id}/render.mp4"
            storage.put(settings.s3_bucket_renders, render_key, out_path.read_bytes(), "video/mp4")
            report_key = f"tasks/{task_id}/montage_report.json"
            storage.put(
                settings.s3_bucket_raw,
                report_key,
                json.dumps(asdict(report), ensure_ascii=False, indent=2).encode(),
                "application/json",
            )

        async with get_session() as session:
            session.add(
                Asset(
                    task_id=task_id,
                    kind=AssetKind.render,
                    s3_key=render_key,
                    mime="video/mp4",
                    meta_json=_meta(report),
                )
            )
            session.add(
                Asset(
                    task_id=task_id,
                    kind=AssetKind.qc_report,
                    s3_key=report_key,
                    mime="application/json",
                    meta_json=_meta(report),
                )
            )

        await step_mark_review(task_id)
        logger.info("run_montage: task_id={} → review", task_id)

    except Exception as exc:
        logger.exception("run_montage: task_id={} failed: {}", task_id, exc)
        async with get_session() as session:
            t = await session.get(Task, task_id)
            if t:
                t.status = TaskStatus.failed
                t.error = str(exc)


def _meta(report: MontageReport) -> dict[str, Any]:
    return {
        "stylekit": report.stylekit,
        "source_duration": report.source_duration,
        "final_duration": report.final_duration,
        "tightened_pct": report.tightened_pct,
        "tempo": report.tempo,
        "broll_used": report.broll_used,
    }
