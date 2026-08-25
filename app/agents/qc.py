from __future__ import annotations

import json
from typing import Any

from loguru import logger

from app.agents._utils import load_prompt, parse_llm_json
from app.agents.llm import complete, complete_with_images
from app.integrations.ffprobe import FFmpegError, extract_frames, probe

_PROMPT_TEMPLATE = load_prompt("qc")
_FRAMES_PER_VIDEO = 10


def _empty_meta() -> dict[str, Any]:
    return {
        "duration_sec": None,
        "size_bytes": None,
        "video": None,
        "audio": None,
        "frames_extracted": 0,
        "probe_error": None,
    }


async def qc_check(
    scene_plans: list[dict[str, Any]],
    final_video_meta: dict[str, Any],
    *,
    video_bytes: bytes | None = None,
) -> dict[str, Any]:
    """Run QC on a rendered video.

    If ``video_bytes`` is provided, the agent actually inspects the file:
    runs ffprobe and samples N frames, then sends them as image attachments
    to a vision-capable model. Without video bytes (legacy / unit-test
    path) the agent falls back to scene-plan-only review.
    """
    inspected: dict[str, Any] = _empty_meta()
    frames: list[bytes] = []

    if video_bytes is not None:
        try:
            probe_meta = await probe(video_bytes)
            inspected.update(probe_meta)
        except FFmpegError as exc:
            logger.warning("qc: ffprobe failed: {}", exc)
            inspected["probe_error"] = str(exc)
        try:
            frames = await extract_frames(video_bytes, count=_FRAMES_PER_VIDEO)
        except FFmpegError as exc:
            logger.warning("qc: frame extraction failed: {}", exc)
            inspected["probe_error"] = inspected.get("probe_error") or str(exc)
        inspected["frames_extracted"] = len(frames)

    combined_meta = {**final_video_meta, "inspected": inspected}
    prompt = (
        _PROMPT_TEMPLATE
        .replace("{scene_plans}", json.dumps(scene_plans, ensure_ascii=False))
        .replace("{video_meta}", json.dumps(combined_meta, ensure_ascii=False))
    )

    logger.info(
        "qc: checking {} scenes, frames={}, duration={}s",
        len(scene_plans), len(frames), inspected.get("duration_sec"),
    )
    if frames:
        raw = await complete_with_images(prompt, frames, max_tokens=768)
    else:
        raw = await complete(prompt, max_tokens=512)

    try:
        result: dict[str, Any] = parse_llm_json(raw)
    except ValueError as exc:
        logger.error("qc: could not parse LLM verdict: {} | raw={!r}", exc, raw[:200])
        return {
            "passed": False,
            "score": 0.0,
            "issues": [f"qc parser failure: {exc}"],
            "recommendation": "Manual review required — QC agent returned non-JSON.",
            "inspected": inspected,
        }

    result.setdefault("passed", False)
    result.setdefault("score", 0.0)
    result.setdefault("issues", [])
    result.setdefault("recommendation", "")
    result["inspected"] = inspected
    logger.info(
        "qc: passed={} score={} issues={}",
        result.get("passed"), result.get("score"), len(result.get("issues") or []),
    )
    return result
