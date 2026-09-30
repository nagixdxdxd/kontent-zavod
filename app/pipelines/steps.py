from __future__ import annotations

import asyncio
import json
from typing import Any

from loguru import logger
from sqlalchemy import select

from app.agents.context import build_for_brief
from app.agents.editor import EditPlan, make_edit_plan
from app.agents.illustrator import make_image_prompts
from app.agents.qc import qc_check
from app.agents.scriptwriter import write_script
from app.agents.storyboard import ScenePlan, make_storyboard
from app.config import settings
from app import scenario_lint, storyboard_lint
from app.db.models import Asset, AssetKind, Scene, SceneStatus, Task, TaskStatus
from app.db.session import get_session
from app.integrations import elevenlabs, fal, heygen, higgsfield, kling, remotion, whisper, yandex_speechkit


async def _generate_background(prompt: str, aspect: str) -> bytes:
    """Dispatch image generation to the active provider."""
    provider = settings.active_illustrator
    if provider == "fal":
        return await fal.text_to_image(prompt, aspect=aspect)
    if provider == "higgsfield":
        return await higgsfield.text_to_image(prompt, aspect=aspect)
    raise RuntimeError(f"no illustrator provider configured (provider={provider!r})")
from app.storage.s3 import storage


async def step_transcribe(task: Task) -> str | None:
    if not task.source_asset_id:
        return None
    async with get_session() as session:
        asset = await session.get(Asset, task.source_asset_id)
        if asset is None or asset.kind == AssetKind.source_text:
            return None
        audio_bytes = storage.get(settings.s3_bucket_raw, asset.s3_key)
    transcript = await whisper.transcribe(audio_bytes)
    logger.info("step_transcribe: task_id={}, {} chars", task.id, len(transcript))
    return transcript


async def step_write_script(task: Task, transcript: str | None) -> str:
    from app.refs import notes_block

    brief = transcript or task.brief_text or task.title
    product_context = build_for_brief(brief) + await notes_block()
    script = await write_script(brief=brief, product_context=product_context)
    async with get_session() as session:
        asset = Asset(
            task_id=task.id,
            kind=AssetKind.script,
            s3_key=f"tasks/{task.id}/script.txt",
            mime="text/plain",
        )
        session.add(asset)
        await session.flush()
        storage.put(settings.s3_bucket_raw, asset.s3_key, script.encode(), "text/plain")
    logger.info("step_write_script: task_id={}", task.id)
    return script


async def step_storyboard(task: Task, script: str) -> list[ScenePlan]:
    scenes = await make_storyboard(script)
    # Линтер раскадровки: блокируем структурные нарушения ДО записи в БД и
    # генерации кадров. Это правила 6–9 промпта illustrator в виде кода
    # (крупный план лица, дублирование цифр, location↔speaker, длина сцен).
    scene_dicts = [sp.model_dump() for sp in scenes]
    sb_report = storyboard_lint.lint(scene_dicts)
    if not sb_report.ok:
        issue_summary = "; ".join(
            f"{i.code}@{i.scene_idx}:{i.message}" for i in sb_report.errors[:5]
        )
        logger.warning(
            "step_storyboard: task_id={} blocked by storyboard_lint: {}",
            task.id, issue_summary,
        )
        # Возвращаем пустой список — последующие шаги (озвучка, кадры) не
        # получат сцен для работы. Скрипт останется в очереди на переделку.
        return []
    if sb_report.warnings:
        logger.info(
            "step_storyboard: task_id={} warnings: {}",
            task.id,
            "; ".join(f"{i.code}@{i.scene_idx}" for i in sb_report.warnings[:5]),
        )
    async with get_session() as session:
        for sp in scenes:
            scene = Scene(task_id=task.id, idx=sp.idx, plan_json=sp.model_dump(), status=SceneStatus.pending)
            session.add(scene)
    logger.info("step_storyboard: task_id={}, {} scenes", task.id, len(scenes))
    return scenes


async def step_generate_backgrounds(task: Task, edit_plan: EditPlan) -> EditPlan:
    """Generate AI-illustrated background per avatar scene.

    Runs after the editor, so it mutates ``edit_plan.scenes[].background_image_key``
    directly — no risk of the editor LLM dropping the field. If the illustrator
    is disabled (no Higgsfield key) or a particular scene fails, the key stays
    None and Remotion falls back to the solid location-color background.
    """
    if not settings.has_illustrator:
        logger.info(
            "step_generate_backgrounds: no illustrator provider configured (set FAL_API_KEY or HIGGSFIELD_API_KEY), skipping"
        )
        return edit_plan
    logger.info(
        "step_generate_backgrounds: using provider={!r}", settings.active_illustrator
    )

    # Illustrator agent takes ScenePlan-shape — convert EditedScene by dict.
    proxy_scenes = [
        ScenePlan(
            idx=es.idx,
            type=es.type,
            speech=es.speech,
            visual_prompt=es.visual_prompt,
            duration_sec=es.duration_sec,
            speaker=es.speaker,
            role_label=es.role_label,
            location=es.location,
        )
        for es in edit_plan.scenes
    ]
    try:
        prompts = await make_image_prompts(proxy_scenes)
    except Exception as exc:
        logger.warning("step_generate_backgrounds: illustrator failed: {}", exc)
        return edit_plan

    prompts_by_idx = {p.idx: p for p in prompts}
    sem = asyncio.Semaphore(max(1, settings.illustrator_concurrency))

    async def _gen_one(scene_idx: int) -> tuple[int, str | None]:
        ip = prompts_by_idx.get(scene_idx)
        if ip is None:
            return scene_idx, None
        async with sem:
            try:
                img = await _generate_background(ip.full_prompt, ip.aspect)
            except Exception as exc:
                logger.warning(
                    "step_generate_backgrounds: scene {} failed: {}", scene_idx, exc,
                )
                return scene_idx, None
        key = f"tasks/{task.id}/bg_{scene_idx}.jpg"
        storage.put(settings.s3_bucket_raw, key, img, "image/jpeg")
        async with get_session() as session:
            session.add(
                Asset(
                    task_id=task.id,
                    kind=AssetKind.broll,
                    s3_key=key,
                    mime="image/jpeg",
                    meta_json={"scene_idx": scene_idx, "prompt": ip.full_prompt[:500]},
                )
            )
        return scene_idx, key

    avatar_scenes = [es for es in edit_plan.scenes if es.type == "avatar"]
    results = await asyncio.gather(*(_gen_one(es.idx) for es in avatar_scenes))
    by_idx = dict(results)
    for es in edit_plan.scenes:
        es.background_image_key = by_idx.get(es.idx)

    produced = sum(1 for _, k in results if k)
    logger.info(
        "step_generate_backgrounds: task_id={}, {}/{} backgrounds produced",
        task.id, produced, len(avatar_scenes),
    )

    # Re-persist edit_plan so resume_render picks up backgrounds.
    plan_json = edit_plan.model_dump_json(indent=2)
    storage.put(
        settings.s3_bucket_raw,
        f"tasks/{task.id}/edit_plan.json",
        plan_json.encode(),
        "application/json",
    )
    return edit_plan


async def step_edit_plan(task: Task, script: str, scenes: list[ScenePlan]) -> EditPlan:
    plan = await make_edit_plan(script, scenes)
    async with get_session() as session:
        asset = Asset(
            task_id=task.id,
            kind=AssetKind.scene_plan,
            s3_key=f"tasks/{task.id}/edit_plan.json",
            mime="application/json",
        )
        session.add(asset)
        await session.flush()
        plan_json = plan.model_dump_json(indent=2)
        storage.put(
            settings.s3_bucket_raw, asset.s3_key, plan_json.encode(), "application/json"
        )
    logger.info("step_edit_plan: task_id={}, {} scenes", task.id, len(plan.scenes))
    return plan


async def step_generate_voice(task: Task, scenes: list[ScenePlan]) -> dict[int, str]:
    sem = asyncio.Semaphore(max(1, settings.elevenlabs_concurrency))

    async def _one(sp: ScenePlan) -> tuple[int, str | None]:
        if not sp.speech:
            return sp.idx, None
        # Линтер сценария: блокируем синтез при ошибках (аббревиатуры, тире,
        # кавычки, латиница, мат. символы, многоточие). Предупреждения не
        # мешают — синтез их потерпит, но в логе видно.
        scenario_report = scenario_lint.lint(sp.speech)
        if not scenario_report.ok:
            logger.warning(
                "step_generate_voice: scene {} blocked by scenario_lint: {}",
                sp.idx,
                "; ".join(f"{i.code} {i.bad}" for i in scenario_report.errors),
            )
            return sp.idx, None
        if scenario_report.warnings:
            logger.info(
                "step_generate_voice: scene {} warnings: {}",
                sp.idx,
                "; ".join(f"{i.code} {i.bad}" for i in scenario_report.warnings),
            )
        voice_id = settings.voice_for(sp.speaker)
        if not voice_id:
            logger.warning(
                "step_generate_voice: no voice for speaker={!r} scene={}, skipping",
                sp.speaker, sp.idx,
            )
            return sp.idx, None
        async with sem:
            try:
                if settings.yandex_speechkit_api_key and settings.yandex_speechkit_folder_id:
                    # ElevenLabs voice_id невалиден для Yandex; передаём None —
                    # модуль возьмёт дефолт из .env.
                    audio = await yandex_speechkit.synthesize(
                        sp.speech, None, speaker=sp.speaker,
                    )
                else:
                    audio = await elevenlabs.synthesize(
                        sp.speech, voice_id, speaker=sp.speaker,
                    )
            except Exception as exc:
                logger.warning(
                    "step_generate_voice: scene {} failed: {}", sp.idx, exc,
                )
                return sp.idx, None
        key = f"tasks/{task.id}/voice_{sp.idx}.mp3"
        storage.put(settings.s3_bucket_raw, key, audio, "audio/mpeg")
        async with get_session() as session:
            asset = Asset(task_id=task.id, kind=AssetKind.voice, s3_key=key, mime="audio/mpeg")
            session.add(asset)
            await session.flush()
            scene_row = (
                await session.execute(
                    select(Scene).where(Scene.task_id == task.id, Scene.idx == sp.idx)
                )
            ).scalar_one_or_none()
            if scene_row:
                scene_row.voice_asset_id = asset.id
        return sp.idx, key

    results = await asyncio.gather(*(_one(sp) for sp in scenes))
    voice_keys = {idx: key for idx, key in results if key}
    logger.info(
        "step_generate_voice: task_id={}, {} voices (concurrency={})",
        task.id, len(voice_keys), settings.elevenlabs_concurrency,
    )
    return voice_keys


async def step_generate_avatar(
    task: Task, scenes: list[ScenePlan], voice_keys: dict[int, str]
) -> dict[int, str]:
    """Per-scene avatar via Kling 2.1 i2v + fal lipsync (replaces HeyGen).

    Output contract is the same: {scene_idx: s3_key} for ``tasks/{id}/avatar_{idx}.mp4``.
    """
    sem = asyncio.Semaphore(max(1, settings.kling_concurrency))

    async def _one(sp: ScenePlan) -> tuple[int, str | None]:
        if sp.type != "avatar" or not sp.speech:
            return sp.idx, None
        voice_key = voice_keys.get(sp.idx)
        if not voice_key:
            logger.warning(
                "step_generate_avatar: no voice for scene {} (ElevenLabs failed earlier), skipping",
                sp.idx,
            )
            return sp.idx, None
        speaker = sp.speaker or "ambassador"
        async with sem:
            try:
                voice_bytes = storage.get(settings.s3_bucket_raw, voice_key)
                video_bytes = await higgsfield.generate_avatar_clip(
                    task_id=task.id,
                    scene_idx=sp.idx,
                    speaker=speaker,
                    voice_bytes=voice_bytes,
                )
            except Exception as exc:
                logger.warning(
                    "step_generate_avatar: skipping scene {} for task_id={}: {}",
                    sp.idx, task.id, exc,
                )
                return sp.idx, None
        key = f"tasks/{task.id}/avatar_{sp.idx}.mp4"
        storage.put(settings.s3_bucket_raw, key, video_bytes, "video/mp4")
        async with get_session() as session:
            asset = Asset(task_id=task.id, kind=AssetKind.avatar, s3_key=key, mime="video/mp4")
            session.add(asset)
            await session.flush()
            scene_row = (
                await session.execute(
                    select(Scene).where(Scene.task_id == task.id, Scene.idx == sp.idx)
                )
            ).scalar_one_or_none()
            if scene_row:
                scene_row.avatar_asset_id = asset.id
        return sp.idx, key

    results = await asyncio.gather(*(_one(sp) for sp in scenes))
    avatar_keys = {idx: key for idx, key in results if key}
    logger.info(
        "step_generate_avatar: task_id={}, {} avatars via higgsfield (concurrency={})",
        task.id, len(avatar_keys), settings.kling_concurrency,
    )
    return avatar_keys


async def step_render(
    task: Task,
    scenes: list[ScenePlan],
    asset_keys: dict[str, Any],
    edit_plan: EditPlan | None = None,
) -> str:
    scene_dicts = (
        [s.model_dump() for s in edit_plan.scenes]
        if edit_plan is not None
        else [sp.model_dump() for sp in scenes]
    )
    asset_keys = dict(asset_keys)
    if edit_plan is not None:
        for es in edit_plan.scenes:
            if es.background_image_key:
                asset_keys[f"bg_{es.idx}"] = es.background_image_key
    # Kling-generated avatar clips already include the full scene (lounge or
    # studio). Skip bg_* keys so Lesson.tsx uses the avatar fullscreen instead
    # of compositing it as a tiny PIP inset over a separate background.
    asset_keys = {k: v for k, v in asset_keys.items() if not k.startswith("bg_")}
    presigned = {
        k: storage.presign_get(settings.s3_bucket_raw, v)
        for k, v in asset_keys.items()
    }
    plan_dict = edit_plan.model_dump() if edit_plan is not None else None
    render_bytes = await remotion.render(scene_dicts, presigned, edit_plan=plan_dict)
    key = f"tasks/{task.id}/render.mp4"
    storage.put(settings.s3_bucket_renders, key, render_bytes, "video/mp4")
    async with get_session() as session:
        asset = Asset(
            task_id=task.id,
            kind=AssetKind.render,
            s3_key=key,
            mime="video/mp4",
            meta_json={"size_bytes": len(render_bytes)},
        )
        session.add(asset)
    logger.info("step_render: task_id={}, {} bytes", task.id, len(render_bytes))
    return key


async def step_qc(task: Task, scenes: list[ScenePlan], render_key: str) -> dict[str, Any]:
    scene_dicts = [sp.model_dump() for sp in scenes]
    video_meta = {"render_key": render_key, "task_id": task.id}

    try:
        video_bytes: bytes | None = storage.get(settings.s3_bucket_renders, render_key)
    except Exception as exc:
        logger.warning("step_qc: failed to fetch render from S3: {}", exc)
        video_bytes = None

    result = await qc_check(scene_dicts, video_meta, video_bytes=video_bytes)

    report_key = f"tasks/{task.id}/qc_report.json"
    report_bytes = json.dumps(result, ensure_ascii=False, indent=2).encode("utf-8")
    storage.put(settings.s3_bucket_raw, report_key, report_bytes, "application/json")

    async with get_session() as session:
        db_task = await session.get(Task, task.id)
        if db_task is not None:
            db_task.qc_passed = bool(result.get("passed"))
            score = result.get("score")
            db_task.qc_score = float(score) if isinstance(score, (int, float)) else None
            db_task.qc_json = result
        session.add(
            Asset(
                task_id=task.id,
                kind=AssetKind.qc_report,
                s3_key=report_key,
                mime="application/json",
                meta_json={
                    "passed": bool(result.get("passed")),
                    "score": result.get("score"),
                    "issues_count": len(result.get("issues") or []),
                },
            )
        )
    return result


async def step_mark_review(task_id: int, qc_result: dict[str, Any] | None = None) -> None:
    async with get_session() as session:
        task = await session.get(Task, task_id)
        if task:
            task.status = TaskStatus.review
            if qc_result and not qc_result.get("passed", True):
                issues = qc_result.get("issues") or []
                note = "; ".join(str(i) for i in issues[:5]) or "QC failed without details"
                task.error = f"qc_failed: {note}"
    logger.info("step_mark_review: task_id={} → review", task_id)
