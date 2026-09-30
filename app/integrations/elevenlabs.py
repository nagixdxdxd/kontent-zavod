from __future__ import annotations

import httpx
from loguru import logger
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.config import settings

_BASE = "https://api.elevenlabs.io/v1"


class ElevenLabsError(RuntimeError):
    pass


class ElevenLabsRateLimit(ElevenLabsError):
    """Raised on HTTP 429 — used as a retry trigger."""


class ElevenLabsGeoBlock(ElevenLabsError):
    """Raised on a 3xx country-restriction redirect. Retriable: under a leaky/
    split-tunnel VPN a fresh connection often re-routes through the tunnel."""


# Per-speaker voice settings. ElevenLabs:
#   stability         — higher = calmer, less expressive variation
#   style             — higher = more dramatic intonation (0 = neutral)
#   similarity_boost  — higher = closer to original voice timbre
_VOICE_SETTINGS: dict[str, dict[str, float]] = {
    # Ambassador: calmer, no shouting — explicit feedback from review.
    "ambassador": {"stability": 0.78, "style": 0.15, "similarity_boost": 0.8, "use_speaker_boost": True},
    "trainer":    {"stability": 0.6,  "style": 0.25, "similarity_boost": 0.75, "use_speaker_boost": True},
    "partner":    {"stability": 0.55, "style": 0.3,  "similarity_boost": 0.75, "use_speaker_boost": True},
    # 20.09: для WTO-Anton (TpZlRcB7rTBboAYWa2DC) подняли до спокойного
    # профиля — stability=0.85, style=0.0 (sett_3.mp3 одобрен заказчиком
    # 20.09 после сравнения 4 вариантов). similarity_boost 0.80 держит
    # узнаваемость тембра при максимальной ровности подачи.
    # 30.09: диктор — WTO-Mikhail (a2cWmGM4AUuNsHwInFjF) на eleven_v4. Профиль
    # оставлен как есть: сверка на слух через аудио-модель прошла на нём чисто
    # (метки U+0301 голос слушается, «Вэ-Тэ-О» читает тремя буквами, «сорока
    # трёх» в родительном, «себестоимость» без разрыва). stability 1.0 пробовали
    # рядом — на правилах не выиграл, а подача суше.
    "narrator":   {"stability": 0.78, "style": 0.15, "similarity_boost": 0.80, "use_speaker_boost": True},
}
_DEFAULT_VOICE_SETTINGS = {"stability": 0.5, "similarity_boost": 0.75}


def _settings_for(model: str, voice_settings: dict[str, float]) -> dict[str, float]:
    """Настройки голоса под модель.

    У v3 stability — три режима, а не шкала: 0 (creative), 0.5 (natural),
    1 (robust); любое другое значение API отбивает. Наши 0.55–0.78 округляем
    к ближайшему режиму, остальные поля v3 принимает как есть.

    У v4 stability снова шкала: замер 30.09 — 0.5 и 0.78 дают разный звук,
    оба принимаются с кодом 200, поэтому квантование сюда не распространяем.
    """
    if not model.startswith("eleven_v3"):
        return voice_settings
    out = dict(voice_settings)
    stab = float(out.get("stability", 0.5))
    out["stability"] = min((0.0, 0.5, 1.0), key=lambda v: abs(v - stab))
    return out


async def _post(url: str, headers: dict, payload: dict) -> httpx.Response:
    """Запрос к ElevenLabs. Прокси — если задан, но он не единственный путь.

    Прокси уже ложился целиком (проверено 15.08: соединение не проходило ни с
    машины, ни с сервера), и вместе с ним вставала вся озвучка. С сервера
    ElevenLabs при этом открывался напрямую — значит падение прокси не повод
    останавливать работу: пробуем прямой путь и продолжаем.
    """
    proxy = settings.elevenlabs_proxy or None
    if proxy:
        try:
            async with httpx.AsyncClient(timeout=120.0, proxy=proxy) as client:
                return await client.post(url, headers=headers, json=payload)
        except httpx.TransportError as exc:
            logger.warning("elevenlabs: прокси не отвечает ({}), иду напрямую", str(exc)[:80])
    async with httpx.AsyncClient(timeout=120.0) as client:
        return await client.post(url, headers=headers, json=payload)


@retry(
    reraise=True,
    stop=stop_after_attempt(30),
    wait=wait_exponential(multiplier=0.5, min=1, max=6),
    retry=retry_if_exception_type(
        (httpx.TransportError, ElevenLabsRateLimit, ElevenLabsGeoBlock)
    ),
)
async def synthesize(text: str, voice_id: str, speaker: str | None = None,
                    seed: int | None = None) -> bytes:
    if not settings.elevenlabs_api_key:
        raise ElevenLabsError("elevenlabs_api_key not set")
    if not voice_id:
        raise ElevenLabsError("voice_id is required")
    voice_settings = _VOICE_SETTINGS.get(speaker or "", _DEFAULT_VOICE_SETTINGS)
    logger.info("elevenlabs.synthesize: {} chars, voice={}, speaker={}, seed={}",
                len(text), voice_id, speaker or "default", seed)
    headers = {
        "xi-api-key": settings.elevenlabs_api_key,
        "Accept": "audio/mpeg",
        "Content-Type": "application/json",
    }
    payload = {
        "text": text,
        "model_id": settings.elevenlabs_model,
        "voice_settings": _settings_for(settings.elevenlabs_model, voice_settings),
    }
    # Seed фиксирует тембр между дублями — без него ElevenLabs v3 дрейфует
    # даже при stability=1.0 (синтез каждый раз звучит немного по-другому).
    # При фиксированном seed одинаковый текст → одинаковый тембр.
    if seed is not None:
        payload["seed"] = int(seed)
    r = await _post(f"{_BASE}/text-to-speech/{voice_id}", headers, payload)
    if r.status_code == 429:
        logger.warning(
            "elevenlabs.synthesize: 429 rate-limit, will retry with backoff: {}",
            r.text[:200],
        )
        raise ElevenLabsRateLimit(f"synthesize 429: {r.text[:200]}")
    if r.status_code >= 400:
        raise ElevenLabsError(f"synthesize {r.status_code}: {r.text[:300]}")
    if r.status_code >= 300:
        # 3xx is a geo-block/auth redirect (e.g. ElevenLabs country restriction),
        # not audio. Retriable — under a leaky VPN a fresh connection often
        # re-routes through the tunnel and succeeds.
        logger.warning(
            "elevenlabs.synthesize: {} redirect (geo-block?), retrying: {}",
            r.status_code, r.headers.get("location"),
        )
        raise ElevenLabsGeoBlock(
            f"synthesize {r.status_code} redirect to {r.headers.get('location')!r} "
            "— ElevenLabs unreachable (geo-block?)"
        )
    ctype = r.headers.get("content-type", "")
    if not ctype.startswith("audio"):
        raise ElevenLabsError(f"synthesize returned non-audio content-type {ctype!r}")
    data = r.content
    logger.info("elevenlabs.synthesize: done, {} bytes", len(data))
    return data
