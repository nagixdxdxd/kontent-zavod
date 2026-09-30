"""OpenAI gpt-4o-mini-tts — синтез речи с инструкциями по ударениям.

Используется как альтернатива ElevenLabs. У русского в ElevenLabs системные
проблемы с ударениями (владелец→владЕлец, себестоимость→себестОимость и
т.п.), а gpt-4o-mini-tts хорошо слушает явные `instructions` и удерживает
произношение, если слова помечены знаком ударения U+0301.

Голоса (20.09 в13, заказчик одобрил echo):
  onyx — мужской, низкий, иногда слишком «дикторский»
  echo — мужской, спокойный, ровная подача (выбран для v13)
  nova — женский, мягкий
  shimmer — женский, тёплый
  alloy — нейтральный, безэмоциональный

API: POST https://api.openai.com/v1/audio/speech
  body: {model, voice, input, instructions}
  headers: Authorization: Bearer <OPENAI_API_KEY>

Возвращает mp3 bytes.
"""
from __future__ import annotations

import asyncio
from typing import Final

import httpx
from loguru import logger

from app.config import settings


# Голоса, поддерживаемые gpt-4o-mini-tts (актуально на 21.09.2026).
# Полный список см. https://platform.openai.com/docs/guides/text-to-speech
# 13 голосов: alloy, ash, ballad, coral, echo, fable, nova, onyx, sage,
# shimmer, verse, marin, cedar. OpenAI рекомендует marin/cedar как
# «best quality», но они новее и на русском не проверены.
_OPENAI_VOICES: Final[frozenset[str]] = frozenset({
    "alloy", "ash", "ballad", "coral", "echo", "fable",
    "nova", "onyx", "sage", "shimmer", "verse",
    "marin", "cedar",
})

# Инструкции по умолчанию — «broadcaster», одобрен заказчиком 21.09 (v14) и
# оставлен в v15 вместе с голосом echo. Раньше этот текст лежал только в
# `OPENAI_TTS_INSTRUCTIONS` в .env, а на сервере переменная оказалась пустой —
# и озвучка шла со старым «дикторским» вариантом, который заказчик не
# утверждал. Теперь одобренная подача — значение по умолчанию в коде.
# Деликатные моменты:
#  * ударения приходят одной меткой U+0301 (app/stress.py + app/voice_lexicon.py);
#  * числа прописью готовит voice_text.py — цифр в тексте уже не остаётся;
#  * бренд «В Т О» — три буквы, не слово: без этого echo слепляет «Вэ-Тэ-О»
#    в «ветео» (слышно в v16, кадр 3).
DEFAULT_INSTRUCTIONS: Final[str] = (
    "Ты — радиоведущий, ведёшь рекламный ролик в эфире деловой станции. "
    "Тон: уверенный, спокойный, без театральности, как будто объясняешь "
    "серьёзному человеку. "
    "Ритм — ровный, без всплесков. Между предложениями — короткая пауза. "
    "Ударения — по словарю русского языка; слова со знаком ´ (U+0301) — "
    "на эту гласную. "
    "Бренд «Вэ Тэ О» читай тремя отдельными буквами, с короткой паузой между "
    "ними, и никогда не как одно слово. "
    "Числа — прописью."
)


def available() -> bool:
    """Провайдер доступен: ключ OpenAI задан и TTS_PROVIDER=openai."""
    return (
        settings.tts_provider == "openai"
        and bool(settings.openai_api_key)
    )


def _validate_voice(voice: str) -> str:
    if voice not in _OPENAI_VOICES:
        # Не падаем — просто логируем и берём echo как безопасный default.
        logger.warning("openai_tts: голос '{}' не в списке {}, берём echo",
                       voice, sorted(_OPENAI_VOICES))
        return "echo"
    return voice


async def synthesize(text: str, voice: str = "echo",
                     *, model: str | None = None,
                     instructions: str | None = None) -> bytes:
    """Синтез русской речи через OpenAI gpt-4o-mini-tts.

    Args:
        text: исходный текст с проставленными ударениями (U+0301).
        voice: имя голоса (onyx/echo/nova/shimmer/...).
        model: модель TTS (по умолчанию `settings.openai_tts_model`).
        instructions: речевые инструкции (по умолчанию DEFAULT_INSTRUCTIONS).

    Returns:
        mp3 bytes.

    Raises:
        RuntimeError: если OpenAI вернул не-200 (с телом для диагностики).
    """
    if not settings.openai_api_key:
        raise RuntimeError(
            "OPENAI_API_KEY пустой — задайте в .env или отключите TTS_PROVIDER=openai"
        )
    voice = _validate_voice(voice)
    model = model or settings.openai_tts_model
    instructions = instructions or settings.openai_tts_instructions or DEFAULT_INSTRUCTIONS

    url = "https://api.openai.com/v1/audio/speech"
    payload = {
        "model": model,
        "voice": voice,
        "input": text,
        "instructions": instructions,
        "response_format": "mp3",
    }
    headers = {
        "Authorization": f"Bearer {settings.openai_api_key}",
        "Content-Type": "application/json",
    }

    # OpenAI TTS-инференс на 1000 символов русского ≈ 80 сек аудио,
    # реально отвечает за 30-90 сек. Даём таймаут с запасом.
    async with httpx.AsyncClient(timeout=httpx.Timeout(180.0, connect=20.0)) as client:
        resp = await client.post(url, json=payload, headers=headers)
        if resp.status_code != 200:
            body = resp.text[:500]
            raise RuntimeError(
                f"openai_tts: HTTP {resp.status_code} (model={model}, voice={voice}): "
                f"{body}"
            )
        mp3 = resp.content
        logger.info("openai_tts: синтез {} → {} байт mp3 ({:.1f} сек аудио ~{})",
                    voice, len(mp3), len(text) / 14, _estimate_duration(len(mp3)))
        return mp3


def _estimate_duration(mp3_bytes: int) -> str:
    """Грубая оценка длительности mp3 (gpt-4o-mini-tts ≈ 32 кбит/с)."""
    seconds = mp3_bytes / (32_000 / 8)
    if seconds < 60:
        return f"{seconds:.1f}с"
    return f"{seconds / 60:.1f}мин"


async def probe() -> dict:
    """Проверка доступности провайдера (для healthcheck)."""
    if not settings.openai_api_key:
        return {"ok": False, "reason": "OPENAI_API_KEY пустой"}
    if settings.tts_provider != "openai":
        return {"ok": False, "reason": f"TTS_PROVIDER={settings.tts_provider!r}"}
    return {
        "ok": True,
        "provider": "openai",
        "model": settings.openai_tts_model,
        "voice": settings.openai_tts_voice,
    }


def probe_sync() -> dict:
    """Синхронный probe — для вызовов вне async-контекста (CLI-тесты, healthcheck)."""
    if not settings.openai_api_key:
        return {"ok": False, "reason": "OPENAI_API_KEY пустой"}
    if settings.tts_provider != "openai":
        return {"ok": False, "reason": f"TTS_PROVIDER={settings.tts_provider!r}"}
    return {
        "ok": True,
        "provider": "openai",
        "model": settings.openai_tts_model,
        "voice": settings.openai_tts_voice,
    }


# Sync-обёртка для CLI-тестов.
def synthesize_sync(text: str, voice: str = "echo", **kwargs) -> bytes:
    return asyncio.run(synthesize(text, voice, **kwargs))


if __name__ == "__main__":
    import sys
    sample = sys.argv[1] if len(sys.argv) > 1 else "Приве́т, э́то те́ст."
    out = sys.argv[2] if len(sys.argv) > 2 else "/tmp/openai_tts_test.mp3"
    audio = synthesize_sync(sample, "echo")
    Path(out).write_bytes(audio)
    print(f"OK: {len(audio)} байт → {out}")