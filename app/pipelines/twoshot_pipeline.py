"""Two-shot dialogue pipeline (Higgsfield Speak) — the no-avatar path.

Reuses the front of the existing pipeline (transcribe → script → storyboard,
which already yields ambassador/partner turns) but replaces the avatar/background/
Remotion render with a single locked two-shot video (``app.integrations.twoshot``):
both speakers in one frame, hard-cut turns, 1920×1080.

Speaker mapping: ambassador/narrator → LEFT, partner → RIGHT. Trainer turns are
dropped (per product decision: two-shot is ambassador ↔ partner only).

The final mp4 is stored exactly like ``step_render`` (``tasks/{id}/render.mp4`` +
an ``Asset(kind=render)`` row) so QC / publish / Telegram delivery work unchanged.
"""
from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

from loguru import logger

from app.config import settings
from app.db.models import Asset, AssetKind, Task, TaskStatus
from app.db.session import get_session
from app.integrations import elevenlabs, twoshot, yandex_speechkit
from app.pipelines.steps import (
    step_mark_review,
    step_storyboard,
    step_transcribe,
    step_write_script,
)
from app.publish.telegram_channel import notify_publish, prepare_publish_parts
from app.storage.s3 import storage

# Two-shot background presets: each = ONE locked setting + matching cast, applied
# uniformly to every turn (the seamless hard-cut concat relies on an identical
# background across turns — so the format never changes mid-video, only the chosen
# preset differs between videos). Selected from the brief via _detect_setting().
_PRESETS: dict[str, dict[str, str]] = {
    "office": {
        "setting": (
            "in a modern premium corporate meeting room, large floor-to-ceiling glass wall with soft "
            "daylight, minimalist conference table, blurred contemporary office interior behind, "
            "cinematic framing, shallow depth of field, 50mm lens, ultra-detailed, photorealistic, 8k"
        ),
        "left": "confident mature male WTO sales ambassador, short dark hair, neat short beard, dark fitted shirt",
        "right": "thoughtful mature male business partner, short dark hair, clean-shaven, navy shirt",
    },
    "lounge": {  # кальянная / премиум-лаундж
        "setting": (
            "in a premium hookah lounge in the evening, warm amber tungsten light from low pendant lamps, "
            "dark walnut walls, brass fixtures, plush burgundy leather banquette behind, a polished walnut "
            "bar counter with an ornate brass hookah and a premium tobacco package, blurred upscale lounge "
            "interior behind, cinematic framing, shallow depth of field, 50mm lens, photorealistic, 8k"
        ),
        "left": "confident mature male WTO tobacco sales ambassador, short dark hair, neat short beard, dark fitted shirt",
        "right": "thoughtful mature male hookah lounge owner, short dark hair, clean-shaven, business-casual deluxe shirt",
    },
    "bar": {  # у барной стойки
        "setting": (
            "at a premium bar counter, warm moody low-key lighting, backlit shelves of bottles glowing behind, "
            "polished dark wood and brass, blurred upscale bar interior behind, "
            "cinematic framing, shallow depth of field, 50mm lens, photorealistic, 8k"
        ),
        "left": "confident mature male WTO sales ambassador, short dark hair, neat short beard, dark fitted shirt",
        "right": "thoughtful mature male bar owner buyer, short dark hair, clean-shaven, navy shirt",
    },
}
_DEFAULT_SETTING = "office"

# Brief-driven background selection: first preset whose keyword appears wins,
# otherwise the office default. Checked lounge → bar → office for specificity.
_SETTING_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("lounge", ("кальян", "лаундж", "lounge", "hookah", "шиша")),
    ("bar", ("барн", "барной", "барную", "стойк", "у бара", " bar ")),
    ("office", ("офис", "переговор", "office", "кабинет", "конференц")),
]


def _detect_setting(brief: str | None) -> str:
    """Pick a background preset from the brief text (default: office)."""
    text = (brief or "").lower()
    for key, kws in _SETTING_KEYWORDS:
        if any(kw in text for kw in kws):
            return key
    return _DEFAULT_SETTING


# ambassador/narrator speak from the left chair; partner from the right; trainer dropped.
_SIDE = {"ambassador": "L", "narrator": "L", "partner": "R"}


def _mp3_to_wav(mp3: bytes) -> bytes:
    """ElevenLabs returns mp3; the two-shot module works in wav (44.1k mono).

    Output goes to a real (seekable) temp file, NOT a pipe: when ffmpeg writes WAV
    to a pipe it cannot rewind to patch the RIFF/data size fields, so the header
    carries a bogus frame count and ``wave``/downstream read a garbage duration.
    """
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "in.mp3"
        dst = Path(td) / "out.wav"
        src.write_bytes(mp3)
        p = subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
             "-ar", "44100", "-ac", "1", str(dst)],
            capture_output=True,
        )
        if p.returncode != 0:
            raise RuntimeError(f"mp3→wav failed: {p.stderr.decode()[:300]}")
        return dst.read_bytes()


async def run_twoshot_pipeline(task_id: int) -> None:
    async with get_session() as session:
        task = await session.get(Task, task_id)
        if task is None:
            logger.error("twoshot_pipeline: task_id={} not found", task_id)
            return
        task.status = TaskStatus.in_progress

    logger.info("twoshot_pipeline: task_id={} start", task_id)

    try:
        async with get_session() as session:
            task = await session.get(Task, task_id)

        transcript = await step_transcribe(task)
        script = await step_write_script(task, transcript)
        scenes = await step_storyboard(task, script)

        # Build ordered dialogue turns: speaking scenes, trainer dropped.
        turns: list[tuple[str, bytes]] = []
        for sp in scenes:
            if sp.type != "avatar" or not sp.speech:
                continue
            side = _SIDE.get(sp.speaker or "ambassador")
            if side is None:  # trainer → skip
                logger.info("twoshot_pipeline: dropping {} scene {}", sp.speaker, sp.idx)
                continue
            voice_id = settings.voice_for(sp.speaker)
            if not voice_id:
                logger.warning("twoshot_pipeline: no voice for {!r}, skipping scene {}",
                               sp.speaker, sp.idx)
                continue
            if settings.yandex_speechkit_api_key and settings.yandex_speechkit_folder_id:
                # ElevenLabs voice_id невалиден для Yandex; передаём None.
                mp3 = await yandex_speechkit.synthesize(
                    sp.speech, None, speaker=sp.speaker,
                )
            else:
                mp3 = await elevenlabs.synthesize(
                    sp.speech, voice_id, speaker=sp.speaker,
                )
            turns.append((side, _mp3_to_wav(mp3)))

        if not turns:
            logger.warning("twoshot_pipeline: no usable turns for task_id={}, aborting", task_id)
            async with get_session() as session:
                t = await session.get(Task, task_id)
                if t:
                    t.status = TaskStatus.failed
                    t.error = "No dialogue turns generated"
            return

        # Safety cap: keep the dialogue to the reference ~4-5 turn format so a
        # runaway LLM script can't blow up render cost/length.
        if len(turns) > settings.twoshot_max_turns:
            logger.info(
                "twoshot_pipeline: task_id={} capping {} turns → {}",
                task_id, len(turns), settings.twoshot_max_turns,
            )
            turns = turns[: settings.twoshot_max_turns]

        setting_key = _detect_setting(task.brief_text)
        preset = _PRESETS[setting_key]
        logger.info(
            "twoshot_pipeline: task_id={} → generating {} turns, background={!r}",
            task_id, len(turns), setting_key,
        )
        if settings.twoshot_layout == "rev_shot":
            mp4 = await twoshot.generate_revshot(
                turns, preset["setting"], preset["left"], preset["right"]
            )
        else:
            mp4 = await twoshot.generate_twoshot(
                turns, preset["setting"], preset["left"], preset["right"]
            )

        # Store exactly like step_render so publish/QC find it unchanged.
        key = f"tasks/{task_id}/render.mp4"
        storage.put(settings.s3_bucket_renders, key, mp4, "video/mp4")
        async with get_session() as session:
            session.add(Asset(
                task_id=task_id, kind=AssetKind.render, s3_key=key, mime="video/mp4",
                meta_json={"size_bytes": len(mp4), "pipeline": "twoshot"},
            ))
        logger.info("twoshot_pipeline: task_id={} render stored ({} bytes)", task_id, len(mp4))

        await step_mark_review(task_id, qc_result={"passed": True, "pipeline": "twoshot"})

        if settings.telegram_channel_id:
            try:
                num_parts = await prepare_publish_parts(task_id)
                await notify_publish(task_id, num_parts)
            except Exception:
                logger.exception("twoshot_pipeline: auto-publish prep failed for task_id={}", task_id)

        logger.info("twoshot_pipeline: task_id={} complete → review", task_id)

    except Exception as exc:
        logger.exception("twoshot_pipeline: task_id={} failed: {}", task_id, exc)
        async with get_session() as session:
            t = await session.get(Task, task_id)
            if t:
                t.status = TaskStatus.failed
                t.error = str(exc)
