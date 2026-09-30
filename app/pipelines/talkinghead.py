"""Говорящая голова: задача сотрудника → ролик с нашим голосом.

Та цепочка, которой собран `wto_history.mp4`: монологист пишет реплики,
ElevenLabs озвучивает их одним голосом с нужными ударениями, Higgsfield Speak
подгоняет мимику портрета под звук, ffmpeg склеивает.

Ключевое отличие от `twoshot_pipeline`: голос не зависит от видеомодели, поэтому
не меняется от реплики к реплике, а ударения и произношение бренда управляемы.
"""
from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path

import httpx
from loguru import logger
from sqlalchemy import select

from app.agents.monologue import make_monologue
from app.config import settings
from app.db.models import Asset, AssetKind, Scene, SceneStatus, Task, TaskStatus
from app.db.session import get_session
from app.integrations import elevenlabs, whisper, yandex_speechkit
from app.integrations.higgsfield import (
    _download_url,
    _round_duration,
    _speak_submit,
    _upload_bytes,
    _vheaders,
)
from app.montage import ffmpeg
from app.pipelines.steps import step_mark_review
from app.publish.telegram_channel import notify_publish, prepare_publish_parts
from app.storage.s3 import storage

_ROOT = Path(__file__).resolve().parents[2]


def _portrait_path() -> Path:
    p = Path(settings.talkinghead_portrait)
    return p if p.is_absolute() else _ROOT / p


async def _brief_text(task: Task) -> str:
    """Текст задачи: либо текстом от сотрудника, либо расшифровка голосового."""
    if task.brief_text:
        return task.brief_text
    if task.source_asset_id:
        async with get_session() as session:
            asset = await session.get(Asset, task.source_asset_id)
        if asset and asset.kind in (AssetKind.source_audio, AssetKind.source_video):
            audio = storage.get(settings.s3_bucket_raw, asset.s3_key)
            return await whisper.transcribe(audio)
    return task.title


async def _save_plan(task_id: int, lines: list[str]) -> None:
    """Сценарий и разбивку кладём как ассеты — по ним дашборд считает этапы."""
    script_key = f"tasks/{task_id}/monologue.txt"
    plan_key = f"tasks/{task_id}/replicas.json"
    storage.put(settings.s3_bucket_raw, script_key, "\n\n".join(lines).encode(), "text/plain")
    storage.put(
        settings.s3_bucket_raw, plan_key,
        json.dumps(lines, ensure_ascii=False, indent=2).encode(), "application/json",
    )
    async with get_session() as session:
        session.add(Asset(task_id=task_id, kind=AssetKind.script, s3_key=script_key, mime="text/plain"))
        session.add(
            Asset(task_id=task_id, kind=AssetKind.scene_plan, s3_key=plan_key, mime="application/json")
        )
        for i, line in enumerate(lines):
            session.add(
                Scene(task_id=task_id, idx=i, plan_json={"speech": line}, status=SceneStatus.pending)
            )


async def _speak_all(
    task_id: int, lines: list[str], work: Path
) -> list[Path]:
    """Озвучка + липсинк. Задачи отправляем пачкой: одна идёт 7-8 минут."""
    portrait = _portrait_path()
    if not portrait.exists():
        raise RuntimeError(f"нет портрета {portrait} — talking-head собрать нечем")

    voice_id = settings.voice_for(settings.talkinghead_speaker)
    if not voice_id:
        raise RuntimeError(f"не задан голос для {settings.talkinghead_speaker!r}")

    # id отправленных задач держим в S3: если воркер умрёт, повтор дождётся
    # уже оплаченных генераций вместо новых.
    jobs_key = f"tasks/{task_id}/speak_jobs.json"
    try:
        jobs: dict[str, str] = json.loads(storage.get(settings.s3_bucket_raw, jobs_key))
    except Exception:
        jobs = {}

    durations: dict[int, float] = {}
    async with httpx.AsyncClient(timeout=120.0) as client:
        image_url = await _upload_bytes(client, portrait.read_bytes(), "image/jpeg")

        for idx, line in enumerate(lines):
            mp3 = work / f"voice{idx:02d}.mp3"
            if not mp3.exists():
                if settings.yandex_speechkit_api_key and settings.yandex_speechkit_folder_id:
                    # ElevenLabs voice_id невалиден для Yandex; передаём None.
                    audio = await yandex_speechkit.synthesize(
                        line, None, speaker=settings.talkinghead_speaker,
                    )
                else:
                    audio = await elevenlabs.synthesize(
                        line, voice_id, speaker=settings.talkinghead_speaker,
                    )
                mp3.write_bytes(audio)
            total = (await ffmpeg.probe(mp3)).duration_sec
            durations[idx] = total
            key = f"tasks/{task_id}/voice_{idx}.mp3"
            storage.put(settings.s3_bucket_raw, key, mp3.read_bytes(), "audio/mpeg")
            async with get_session() as session:
                session.add(Asset(task_id=task_id, kind=AssetKind.voice, s3_key=key, mime="audio/mpeg"))

            if str(idx) in jobs:
                continue
            wav = work / f"voice{idx:02d}.wav"
            await ffmpeg.run_checked(
                "ffmpeg", "-y", "-i", str(mp3), "-ac", "1", "-ar", "16000",
                "-c:a", "pcm_s16le", str(wav),
            )
            audio_url = await _upload_bytes(client, wav.read_bytes(), "audio/x-wav")
            jobs[str(idx)] = await _speak_submit(
                client, image_url, audio_url, settings.talkinghead_prompt, _round_duration(total)
            )
            storage.put(
                settings.s3_bucket_raw, jobs_key,
                json.dumps(jobs, ensure_ascii=False).encode(), "application/json",
            )
        logger.info("talkinghead: task_id={}, {} задач липсинка отправлено", task_id, len(jobs))

        clips: list[Path] = []
        for idx, _line in enumerate(lines):
            clip = work / f"clip{idx:02d}.mp4"
            if not clip.exists():
                url = await _poll(client, jobs[str(idx)], f"task{task_id}/line{idx}")
                clip.write_bytes(await _download_url(client, url))
            key = f"tasks/{task_id}/avatar_{idx}.mp4"
            storage.put(settings.s3_bucket_raw, key, clip.read_bytes(), "video/mp4")
            async with get_session() as session:
                asset = Asset(task_id=task_id, kind=AssetKind.avatar, s3_key=key, mime="video/mp4")
                session.add(asset)
                await session.flush()
                scene = (await session.execute(
                    select(Scene).where(Scene.task_id == task_id, Scene.idx == idx)
                )).scalar_one_or_none()
                if scene:
                    scene.avatar_asset_id = asset.id
                    scene.status = SceneStatus.done
            # Higgsfield отдаёт клип на всю длину сегмента (5/10/15с), речь
            # короче — режем по звуку, иначе между репликами немая пауза.
            trimmed = work / f"trim{idx:02d}.mp4"
            await ffmpeg.run_checked(
                "ffmpeg", "-y", "-i", str(clip), "-t", f"{durations[idx] + 0.15:.2f}",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                "-c:a", "aac", "-ar", "48000", "-ac", "2", str(trimmed),
            )
            clips.append(trimmed)
            logger.info("talkinghead: реплика {}/{} готова", idx + 1, len(lines))

    return clips


async def _poll(client: httpx.AsyncClient, job_set_id: str, label: str) -> str:
    """Опрос job-set со своим таймаутом: очередь Higgsfield бывает длиннее,
    чем сама генерация, и десяти минут из ``higgsfield.py`` не хватает."""
    deadline = asyncio.get_event_loop().time() + settings.talkinghead_poll_timeout_sec
    last = ""
    while True:
        r = await client.get(
            f"{settings.higgsfield_base_url}/v1/job-sets/{job_set_id}",
            headers=_vheaders(),
            timeout=30.0,
        )
        if r.status_code >= 400:
            raise RuntimeError(f"job-set {r.status_code}: {r.text[:200]}")
        jobs = r.json().get("jobs") or []
        statuses = [(j.get("status") or "").lower() for j in jobs]
        snap = ",".join(statuses)
        if snap != last:
            logger.info("talkinghead {} status={}", label, snap)
            last = snap
        if jobs and all(s == "completed" for s in statuses):
            res = jobs[0].get("results") or {}
            url = (res.get("raw") or {}).get("url") or (res.get("min") or {}).get("url")
            if not url:
                raise RuntimeError(f"{label}: completed без url")
            return url
        if any(s in ("failed", "error", "nsfw") for s in statuses):
            raise RuntimeError(f"{label}: {statuses}")
        if asyncio.get_event_loop().time() > deadline:
            raise RuntimeError(f"{label}: таймаут, последний статус {last!r}")
        await asyncio.sleep(10.0)


async def run_talkinghead(task_id: int) -> None:
    async with get_session() as session:
        task = await session.get(Task, task_id)
        if task is None:
            logger.error("run_talkinghead: task_id={} не найдена", task_id)
            return
        task.status = TaskStatus.in_progress

    logger.info("run_talkinghead: task_id={} старт", task_id)
    try:
        async with get_session() as session:
            task = await session.get(Task, task_id)

        brief = await _brief_text(task)
        lines = await make_monologue(brief)
        await _save_plan(task_id, lines)

        with tempfile.TemporaryDirectory(prefix=f"th_{task_id}_") as tmp:
            work = Path(tmp)
            clips = await _speak_all(task_id, lines, work)
            if not clips:
                raise RuntimeError("ни одной реплики не собралось")

            lst = work / "concat.txt"
            lst.write_text("".join(f"file '{p}'\n" for p in clips), encoding="utf-8")
            out = work / "render.mp4"
            await ffmpeg.run_checked(
                "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(out)
            )
            info = await ffmpeg.probe(out)
            render_key = f"tasks/{task_id}/render.mp4"
            storage.put(settings.s3_bucket_renders, render_key, out.read_bytes(), "video/mp4")

        async with get_session() as session:
            session.add(Asset(
                task_id=task_id, kind=AssetKind.render, s3_key=render_key, mime="video/mp4",
                meta_json={"pipeline": "talkinghead", "replicas": len(clips),
                           "duration_sec": round(info.duration_sec, 2)},
            ))

        await step_mark_review(task_id, qc_result={"passed": True, "pipeline": "talkinghead"})
        logger.info(
            "run_talkinghead: task_id={} готово — {} реплик, {:.1f}s",
            task_id, len(clips), info.duration_sec,
        )

        if settings.telegram_channel_id:
            try:
                num_parts = await prepare_publish_parts(task_id)
                await notify_publish(task_id, num_parts)
            except Exception:
                logger.exception("run_talkinghead: подготовка публикации не удалась, task_id={}", task_id)

    except Exception as exc:
        logger.exception("run_talkinghead: task_id={} упало: {}", task_id, exc)
        async with get_session() as session:
            t = await session.get(Task, task_id)
            if t:
                t.status = TaskStatus.failed
                t.error = str(exc)
