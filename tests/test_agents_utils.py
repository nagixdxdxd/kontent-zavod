"""Tests for shared agent helpers and QC verdict shape."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest


def test_parse_llm_json_bare() -> None:
    from app.agents._utils import parse_llm_json

    assert parse_llm_json('{"a": 1}') == {"a": 1}
    assert parse_llm_json('[1, 2, 3]') == [1, 2, 3]


def test_parse_llm_json_fenced() -> None:
    from app.agents._utils import parse_llm_json

    payload = "```json\n{\"passed\": true, \"score\": 0.9}\n```"
    assert parse_llm_json(payload) == {"passed": True, "score": 0.9}


def test_parse_llm_json_with_prose() -> None:
    from app.agents._utils import parse_llm_json

    payload = 'Here is the verdict:\n```json\n{"passed": false}\n```\nDone.'
    assert parse_llm_json(payload) == {"passed": False}


def test_parse_llm_json_bare_fence() -> None:
    from app.agents._utils import parse_llm_json

    payload = "```\n{\"x\": 42}\n```"
    assert parse_llm_json(payload) == {"x": 42}


def test_parse_llm_json_slicing_fallback() -> None:
    from app.agents._utils import parse_llm_json

    payload = "Sure! {\"ok\": true} cheers"
    assert parse_llm_json(payload) == {"ok": True}


def test_parse_llm_json_raises_on_garbage() -> None:
    from app.agents._utils import parse_llm_json

    with pytest.raises(ValueError):
        parse_llm_json("definitely not json")


def test_load_prompt_utf8() -> None:
    from app.agents._utils import load_prompt

    text = load_prompt("qc")
    assert "QC" in text or "qc" in text.lower()
    assert "{scene_plans}" in text
    assert "{video_meta}" in text


def test_qc_check_falls_back_without_video() -> None:
    """qc_check without video_bytes does scene-plan-only review via text model."""
    from app.agents import qc

    mocked = '{"passed": true, "score": 0.9, "issues": [], "recommendation": "OK"}'
    with patch.object(qc, "complete", new=AsyncMock(return_value=mocked)) as text_call, \
         patch.object(qc, "complete_with_images", new=AsyncMock()) as vision_call:
        result = asyncio.run(
            qc.qc_check(
                scene_plans=[{"idx": 0, "type": "avatar", "speech": "test", "duration_sec": 10.0}],
                final_video_meta={"render_key": "tasks/1/render.mp4", "task_id": 1},
                video_bytes=None,
            )
        )

    text_call.assert_awaited_once()
    vision_call.assert_not_awaited()
    assert result["passed"] is True
    assert result["score"] == 0.9
    assert "inspected" in result
    assert result["inspected"]["frames_extracted"] == 0


def test_qc_check_uses_vision_when_frames_available() -> None:
    """When ffprobe + frames succeed, qc_check should call the multimodal API."""
    from app.agents import qc

    mocked = '{"passed": false, "score": 0.4, "issues": ["чёрный кадр"], "recommendation": "rework"}'
    fake_probe = {
        "duration_sec": 90.0,
        "size_bytes": 1234,
        "video": {"codec": "h264", "width": 1280, "height": 720, "fps": 30.0},
        "audio": {"codec": "aac", "channels": 2, "sample_rate": 44100},
    }
    fake_frames = [b"\xff\xd8jpegbytes1", b"\xff\xd8jpegbytes2"]

    with patch.object(qc, "probe", new=AsyncMock(return_value=fake_probe)), \
         patch.object(qc, "extract_frames", new=AsyncMock(return_value=fake_frames)), \
         patch.object(qc, "complete_with_images", new=AsyncMock(return_value=mocked)) as vision_call, \
         patch.object(qc, "complete", new=AsyncMock()) as text_call:
        result = asyncio.run(
            qc.qc_check(
                scene_plans=[{"idx": 0, "type": "avatar", "duration_sec": 10.0}],
                final_video_meta={"render_key": "k", "task_id": 2},
                video_bytes=b"FAKEMP4",
            )
        )

    vision_call.assert_awaited_once()
    text_call.assert_not_awaited()
    _, kwargs = vision_call.call_args
    # second positional arg is the list of image bytes
    assert vision_call.call_args.args[1] == fake_frames
    assert result["passed"] is False
    assert result["score"] == 0.4
    assert result["issues"] == ["чёрный кадр"]
    assert result["inspected"]["frames_extracted"] == 2
    assert result["inspected"]["video"]["height"] == 720


def test_qc_check_handles_bad_llm_output() -> None:
    """Garbage from the LLM should produce a structured fail verdict, not crash."""
    from app.agents import qc

    with patch.object(qc, "complete", new=AsyncMock(return_value="totally not json")):
        result = asyncio.run(
            qc.qc_check(
                scene_plans=[],
                final_video_meta={"render_key": "k", "task_id": 3},
                video_bytes=None,
            )
        )

    assert result["passed"] is False
    assert result["score"] == 0.0
    assert any("parser" in i for i in result["issues"])


def test_complete_disables_reasoning_and_retries() -> None:
    """llm.complete should send reasoning: {effort: none} for openrouter and retry on errors."""
    from unittest.mock import MagicMock
    from app.agents import llm

    fake_resp = MagicMock()
    fake_choice = MagicMock()
    fake_choice.message.content = '{"ok": true}'
    fake_resp.choices = [fake_choice]

    mock_create = AsyncMock(side_effect=[Exception("transient network error"), fake_resp])

    with patch.object(llm._client.chat.completions, "create", new=mock_create):
        res = asyncio.run(llm.complete("test prompt", max_tokens=1000, retries=2))

    assert res == '{"ok": true}'
    assert mock_create.await_count == 2
    # Verify reasoning: effort: none is sent in extra_body
    call_kwargs = mock_create.call_args_list[0].kwargs
    assert call_kwargs.get("extra_body") == {"reasoning": {"effort": "none"}}


def test_complete_raises_on_empty_choices() -> None:
    """llm.complete should raise RuntimeError when choices list is empty."""
    from unittest.mock import MagicMock
    from app.agents import llm

    fake_resp = MagicMock()
    fake_resp.choices = []
    fake_resp.error = {"message": "provider rejected input"}

    mock_create = AsyncMock(return_value=fake_resp)

    with patch.object(llm._client.chat.completions, "create", new=mock_create):
        with pytest.raises(RuntimeError, match="провайдер|модель не ответила"):
            asyncio.run(llm.complete("test prompt", max_tokens=1000, retries=1))


def test_scriptwriters_use_dedicated_model() -> None:
    """Сценаристы (история/диалог) идут через settings.scriptwriter_model —
    младший Sonnet, а не общий openrouter_model (задача #46)."""
    from app.agents import dialog, story

    captured: dict[str, str | None] = {}

    async def fake_complete(prompt: str, *, max_tokens: int, model: str | None = None) -> str:
        captured["model"] = model
        return "[]"  # пустой список — агент упадёт валидацией, модель уже записана

    with patch.object(story, "complete", new=fake_complete), \
         patch.object(story, "notes_block", new=AsyncMock(return_value="")):
        with pytest.raises(ValueError):
            asyncio.run(story.make_story("тема", min_shots=1, max_shots=2))
    assert captured["model"] == "anthropic/claude-sonnet-4.5"

    with patch.object(dialog, "complete", new=fake_complete), \
         patch.object(dialog, "notes_block", new=AsyncMock(return_value="")):
        with pytest.raises(ValueError):
            asyncio.run(dialog.make_dialog("тема", min_turns=1, max_turns=2))
    assert captured["model"] == "anthropic/claude-sonnet-4.5"



def test_story_script_is_asked_again_after_a_cut_answer() -> None:
    """Задача 62 (12.09): ответ сценариста оборвался посреди JSON — просим заново."""
    from app.agents import story

    replies = ['```json\n[\n  {"text": "Амбассадор выходит в зал", "image": "A ', "[]"]

    async def fake_complete(prompt: str, *, max_tokens: int, model: str | None = None) -> str:
        return replies.pop(0)

    with patch.object(story, "complete", new=fake_complete), \
         patch.object(story, "notes_block", new=AsyncMock(return_value="")):
        with pytest.raises(ValueError):
            asyncio.run(story.make_story("тема", min_shots=1, max_shots=2))
    assert replies == []
