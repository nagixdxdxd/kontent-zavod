"""Тесты для OpenAI TTS-интеграции (app/integrations/openai_tts.py).

Не делают реальных HTTP-запросов: мокаем httpx.AsyncClient.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from app.integrations import openai_tts
from app.integrations.openai_tts import (
    DEFAULT_INSTRUCTIONS,
    available,
    probe_sync,
    synthesize,
)


# --- available / probe ---

def test_available_false_when_no_key(monkeypatch):
    """Без OPENAI_API_KEY провайдер недоступен."""
    monkeypatch.setattr("app.integrations.openai_tts.settings.openai_api_key", "")
    monkeypatch.setattr("app.integrations.openai_tts.settings.tts_provider", "openai")
    assert available() is False


def test_available_false_when_elevenlabs_provider(monkeypatch):
    """TTS_PROVIDER=elevenlabs — OpenAI провайдер недоступен."""
    monkeypatch.setattr("app.integrations.openai_tts.settings.openai_api_key", "sk-test")
    monkeypatch.setattr("app.integrations.openai_tts.settings.tts_provider", "elevenlabs")
    assert available() is False


def test_available_true(monkeypatch):
    monkeypatch.setattr("app.integrations.openai_tts.settings.openai_api_key", "sk-test")
    monkeypatch.setattr("app.integrations.openai_tts.settings.tts_provider", "openai")
    assert available() is True


def test_probe_no_key(monkeypatch):
    monkeypatch.setattr("app.integrations.openai_tts.settings.openai_api_key", "")
    monkeypatch.setattr("app.integrations.openai_tts.settings.tts_provider", "openai")
    out = probe_sync()
    assert out["ok"] is False
    assert "OPENAI_API_KEY" in out["reason"]


def test_probe_wrong_provider(monkeypatch):
    monkeypatch.setattr("app.integrations.openai_tts.settings.openai_api_key", "sk-test")
    monkeypatch.setattr("app.integrations.openai_tts.settings.tts_provider", "elevenlabs")
    out = probe_sync()
    assert out["ok"] is False
    assert "TTS_PROVIDER" in out["reason"]


def test_probe_ok(monkeypatch):
    monkeypatch.setattr("app.integrations.openai_tts.settings.openai_api_key", "sk-test")
    monkeypatch.setattr("app.integrations.openai_tts.settings.tts_provider", "openai")
    monkeypatch.setattr("app.integrations.openai_tts.settings.openai_tts_model", "gpt-4o-mini-tts")
    monkeypatch.setattr("app.integrations.openai_tts.settings.openai_tts_voice", "echo")
    out = probe_sync()
    assert out["ok"] is True
    assert out["voice"] == "echo"


# --- _validate_voice ---

def test_validate_voice_known():
    """Все 13 голосов из актуального списка gpt-4o-mini-tts проходят валидацию."""
    for v in ("alloy", "ash", "ballad", "coral", "echo", "fable",
              "nova", "onyx", "sage", "shimmer", "verse", "marin", "cedar"):
        assert openai_tts._validate_voice(v) == v


def test_validate_voice_unknown_falls_back(caplog):
    """Неизвестный голос → fallback на echo с warning."""
    out = openai_tts._validate_voice("hypothetical-voice")
    assert out == "echo"


# --- synthesize ---

@pytest.mark.asyncio
async def test_synthesize_success(monkeypatch):
    """Успешный синтез: 200 OK + mp3 bytes."""
    monkeypatch.setattr("app.integrations.openai_tts.settings.openai_api_key", "sk-test")
    monkeypatch.setattr("app.integrations.openai_tts.settings.openai_tts_model", "gpt-4o-mini-tts")
    monkeypatch.setattr("app.integrations.openai_tts.settings.openai_tts_voice", "echo")
    monkeypatch.setattr("app.integrations.openai_tts.settings.openai_tts_instructions", "")

    fake_mp3 = b"\xff\xfb\x90\x00" * 100  # fake mp3 payload
    fake_resp = AsyncMock()
    fake_resp.status_code = 200
    fake_resp.content = fake_mp3

    fake_client = AsyncMock()
    fake_client.__aenter__.return_value.post.return_value = fake_resp
    fake_client.__aexit__.return_value = None

    with patch("app.integrations.openai_tts.httpx.AsyncClient",
               return_value=fake_client):
        out = await synthesize("Приве́т, э́то те́ст.", voice="echo")
    assert out == fake_mp3
    # Проверяем что запрос пошёл правильный URL и JSON
    call = fake_client.__aenter__.return_value.post.call_args
    assert call.args[0] == "https://api.openai.com/v1/audio/speech"
    payload = call.kwargs["json"]
    assert payload["model"] == "gpt-4o-mini-tts"
    assert payload["voice"] == "echo"
    assert payload["input"] == "Приве́т, э́то те́ст."
    assert payload["response_format"] == "mp3"
    assert "Ударения" in payload["instructions"]      # DEFAULT_INSTRUCTIONS
    assert "радиоведущий" in payload["instructions"]  # одобренный broadcaster


@pytest.mark.asyncio
async def test_synthesize_uses_custom_instructions(monkeypatch):
    """Если `openai_tts_instructions` задан — используется он, а не DEFAULT."""
    custom = "Читай как диктор."
    monkeypatch.setattr("app.integrations.openai_tts.settings.openai_api_key", "sk-test")
    monkeypatch.setattr("app.integrations.openai_tts.settings.openai_tts_model", "gpt-4o-mini-tts")
    monkeypatch.setattr("app.integrations.openai_tts.settings.openai_tts_voice", "echo")
    monkeypatch.setattr("app.integrations.openai_tts.settings.openai_tts_instructions", custom)

    fake_resp = AsyncMock()
    fake_resp.status_code = 200
    fake_resp.content = b"OK"
    fake_client = AsyncMock()
    fake_client.__aenter__.return_value.post.return_value = fake_resp

    with patch("app.integrations.openai_tts.httpx.AsyncClient",
               return_value=fake_client):
        await synthesize("Тест", voice="echo")
    payload = fake_client.__aenter__.return_value.post.call_args.kwargs["json"]
    assert payload["instructions"] == custom


@pytest.mark.asyncio
async def test_synthesize_404_raises(monkeypatch):
    """OpenAI вернул 4xx — RuntimeError с диагностикой."""
    monkeypatch.setattr("app.integrations.openai_tts.settings.openai_api_key", "sk-test")
    monkeypatch.setattr("app.integrations.openai_tts.settings.openai_tts_model", "gpt-4o-mini-tts")
    monkeypatch.setattr("app.integrations.openai_tts.settings.openai_tts_voice", "echo")
    monkeypatch.setattr("app.integrations.openai_tts.settings.openai_tts_instructions", "")

    fake_resp = AsyncMock()
    fake_resp.status_code = 404
    fake_resp.text = "model not found"
    fake_client = AsyncMock()
    fake_client.__aenter__.return_value.post.return_value = fake_resp

    with patch("app.integrations.openai_tts.httpx.AsyncClient",
               return_value=fake_client):
        with pytest.raises(RuntimeError) as exc_info:
            await synthesize("x", voice="echo")
    assert "404" in str(exc_info.value)
    assert "model not found" in str(exc_info.value)


@pytest.mark.asyncio
async def test_synthesize_no_key_raises(monkeypatch):
    """Без ключа — RuntimeError до HTTP-запроса."""
    monkeypatch.setattr("app.integrations.openai_tts.settings.openai_api_key", "")
    monkeypatch.setattr("app.integrations.openai_tts.settings.tts_provider", "openai")
    with pytest.raises(RuntimeError) as exc_info:
        await synthesize("x", voice="echo")
    assert "OPENAI_API_KEY" in str(exc_info.value)


def test_default_instructions_contains_stress_marks():
    """DEFAULT_INSTRUCTIONS упоминает ударения U+0301."""
    assert "0301" in DEFAULT_INSTRUCTIONS
    assert "ударения" in DEFAULT_INSTRUCTIONS.lower()


# --- интеграция с voice.py: переключатель провайдера ---

@pytest.mark.asyncio
async def test_voice_synthesize_dispatches_to_openai(monkeypatch):
    """Если tts_provider=openai, _synthesize вызывает openai_tts, а не elevenlabs."""
    from app.voice import _synthesize
    monkeypatch.setattr("app.voice.settings.tts_provider", "openai")
    monkeypatch.setattr("app.voice.settings.openai_tts_voice", "echo")
    monkeypatch.setattr("app.voice.settings.openai_tts_model", "gpt-4o-mini-tts")

    fake_audio = b"OPENAI_MP3"
    with patch("app.voice.openai_tts.synthesize",
               AsyncMock(return_value=fake_audio)) as m:
        out = await _synthesize("тест", voice_id="any", speaker="narrator")
    assert out == fake_audio
    m.assert_awaited_once()
    # voice_id из pipeline игнорируется в openai-пути (голос из settings)
    _, kwargs = m.call_args
    assert kwargs.get("voice") == "echo" or m.call_args.args[1] == "echo"


@pytest.mark.asyncio
async def test_voice_synthesize_dispatches_to_elevenlabs(monkeypatch):
    """По умолчанию (tts_provider=elevenlabs) _synthesize зовёт elevenlabs."""
    from app.voice import _synthesize
    monkeypatch.setattr("app.voice.settings.tts_provider", "elevenlabs")

    fake_audio = b"EL_MP3"
    with patch("app.voice.elevenlabs.synthesize",
               AsyncMock(return_value=fake_audio)) as m:
        out = await _synthesize("тест", voice_id="vid", speaker="narrator")
    assert out == fake_audio
    m.assert_awaited_once()
    # seed=42 для стабильности тембра между дублями
    _, kwargs = m.call_args
    assert kwargs.get("seed") == 42