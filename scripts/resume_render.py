"""Resume pipeline from step_render for a task whose assets are already in S3.

Used to recover when arq killed the worker after avatar generation finished but
before render/QC. Reads edit_plan + voice/avatar assets from S3, calls Remotion,
saves render, runs QC, marks task as review.

Usage:
    python -m scripts.resume_render --task 16
"""
from __future__ import annotations

import argparse
import asyncio
import json

from loguru import logger

from app.agents.editor import EditPlan
from app.config import settings
from app.db.models import Task, TaskStatus
from app.db.session import get_session
from app.pipelines.steps import step_mark_review, step_qc, step_render


async def main(task_id: int) -> None:
    logger.info("resume_render: task_id={}", task_id)

    async with get_session() as session:
        task = await session.get(Task, task_id)
        if task is None:
            raise SystemExit(f"task {task_id} not found")
        # Refresh status to in_progress so step_mark_review can transition it.
        task.status = TaskStatus.in_progress
        task.error = None

    from app.storage.s3 import storage

    # Load edit_plan from S3.
    edit_plan_bytes = storage.get(settings.s3_bucket_raw, f"tasks/{task_id}/edit_plan.json")
    edit_plan = EditPlan.model_validate_json(edit_plan_bytes.decode("utf-8"))
    logger.info("resume_render: loaded edit_plan with {} scenes", len(edit_plan.scenes))

    # Discover which voice/avatar/bg assets actually exist in S3 for this task.
    resp = storage._client.list_objects_v2(
        Bucket=settings.s3_bucket_raw, Prefix=f"tasks/{task_id}/"
    )
    keys: dict[str, str] = {}
    bg_keys: dict[int, str] = {}
    for obj in resp.get("Contents", []):
        k = obj["Key"]
        name = k.rsplit("/", 1)[-1]
        if name.startswith("voice_") and name.endswith(".mp3"):
            idx = int(name[len("voice_") : -len(".mp3")])
            keys[f"voice_{idx}"] = k
        elif name.startswith("avatar_") and name.endswith(".mp4"):
            idx = int(name[len("avatar_") : -len(".mp4")])
            keys[f"avatar_{idx}"] = k
        elif name.startswith("bg_") and name.endswith(".jpg"):
            idx = int(name[len("bg_") : -len(".jpg")])
            bg_keys[idx] = k

    # The edit_plan.json from S3 was saved BEFORE step_generate_backgrounds,
    # so background_image_key is null. Re-attach them from discovered bg files.
    for es in edit_plan.scenes:
        if es.background_image_key is None and es.idx in bg_keys:
            es.background_image_key = bg_keys[es.idx]

    logger.info(
        "resume_render: found {} voice + {} avatar keys, attached {} bg keys",
        sum(1 for k in keys if k.startswith("voice_")),
        sum(1 for k in keys if k.startswith("avatar_")),
        len(bg_keys),
    )

    # We need a fresh Task object (the previous session is closed). Re-load.
    async with get_session() as session:
        task = await session.get(Task, task_id)

    # Render via Remotion.
    render_key = await step_render(task, [], keys, edit_plan=edit_plan)
    logger.info("resume_render: render saved at {}", render_key)

    # QC against the actual rendered mp4.
    qc_result = await step_qc(task, edit_plan.scenes, render_key)
    logger.info(
        "resume_render: QC passed={} score={}",
        qc_result.get("passed"), qc_result.get("score"),
    )

    await step_mark_review(task_id, qc_result=qc_result)
    print(json.dumps({
        "task_id": task_id,
        "qc_passed": qc_result.get("passed"),
        "qc_score": qc_result.get("score"),
        "issues": qc_result.get("issues"),
        "recommendation": qc_result.get("recommendation"),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--task", type=int, required=True)
    args = p.parse_args()
    asyncio.run(main(args.task))
