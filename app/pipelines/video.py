from __future__ import annotations

from loguru import logger

from app.config import settings
from app.db.models import Task, TaskStatus
from app.db.session import get_session
from app.publish.telegram_channel import notify_publish, prepare_publish_parts
from app.pipelines.steps import (
    step_edit_plan,
    step_generate_avatar,
    step_generate_backgrounds,
    step_generate_voice,
    step_mark_review,
    step_qc,
    step_render,
    step_storyboard,
    step_transcribe,
    step_write_script,
)


# TODO(week-2): resume-from-stage. Сейчас пайплайн линейный, перезапуск всегда с начала.
async def run_pipeline(task_id: int) -> None:
    async with get_session() as session:
        task = await session.get(Task, task_id)
        if task is None:
            logger.error("run_pipeline: task_id={} not found", task_id)
            return
        task.status = TaskStatus.in_progress

    logger.info("run_pipeline: task_id={} start", task_id)

    try:
        async with get_session() as session:
            task = await session.get(Task, task_id)

        transcript = await step_transcribe(task)
        script = await step_write_script(task, transcript)
        scenes = await step_storyboard(task, script)

        if not scenes:
            logger.warning("run_pipeline: no scenes for task_id={}, aborting", task_id)
            async with get_session() as session:
                t = await session.get(Task, task_id)
                if t:
                    t.status = TaskStatus.failed
                    t.error = "No scenes generated"
            return

        edit_plan = await step_edit_plan(task, script, scenes)
        edit_plan = await step_generate_backgrounds(task, edit_plan)

        voice_keys = await step_generate_voice(task, scenes)
        avatar_keys = await step_generate_avatar(task, scenes, voice_keys)

        all_asset_keys = {
            **{f"voice_{k}": v for k, v in voice_keys.items()},
            **{f"avatar_{k}": v for k, v in avatar_keys.items()},
        }

        render_key = await step_render(task, scenes, all_asset_keys, edit_plan=edit_plan)
        qc_result = await step_qc(task, scenes, render_key)

        if not qc_result.get("passed", True):
            logger.warning(
                "run_pipeline: QC failed task_id={} score={} issues={}",
                task_id, qc_result.get("score"), qc_result.get("issues"),
            )

        await step_mark_review(task_id, qc_result=qc_result)
        logger.info(
            "run_pipeline: task_id={} complete → review (qc_passed={}, score={})",
            task_id, qc_result.get("passed"), qc_result.get("score"),
        )

        if qc_result.get("passed") and settings.telegram_channel_id:
            try:
                num_parts = await prepare_publish_parts(task_id)
                await notify_publish(task_id, num_parts)
            except Exception:
                logger.exception("run_pipeline: auto-publish prep failed for task_id={}", task_id)

    except Exception as exc:
        logger.exception("run_pipeline: task_id={} failed: {}", task_id, exc)
        async with get_session() as session:
            t = await session.get(Task, task_id)
            if t:
                t.status = TaskStatus.failed
                t.error = str(exc)
