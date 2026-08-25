"""Транскрибация с пословными таймкодами.

Два провайдера: OpenAI Whisper и ElevenLabs Scribe. Выбор автоматический по
наличию ключа — Scribe ходит через тот же прокси, что и синтез речи, потому
что ElevenLabs режет российские адреса.
"""
from __future__ import annotations

import io
from dataclasses import dataclass, field

import httpx
from loguru import logger
from openai import AsyncOpenAI

from app.config import settings

_ELEVEN_STT_URL = "https://api.elevenlabs.io/v1/speech-to-text"


def _client() -> AsyncOpenAI:
    # Ленивая инициализация: SDK падает на пустом ключе прямо в конструкторе,
    # а модуль импортируется и там, где транскрибация не нужна.
    if not settings.openai_api_key:
        raise RuntimeError("OPENAI_API_KEY is not set — Whisper transcription unavailable")
    return AsyncOpenAI(api_key=settings.openai_api_key)


@dataclass
class Word:
    text: str
    start: float
    end: float


@dataclass
class Segment:
    text: str
    start: float
    end: float
    words: list[Word] = field(default_factory=list)


@dataclass
class Transcript:
    text: str
    segments: list[Segment] = field(default_factory=list)

    @property
    def words(self) -> list[Word]:
        out: list[Word] = []
        for seg in self.segments:
            out.extend(seg.words)
        return out


async def transcribe(audio_bytes: bytes) -> str:
    """Plain text transcript (used by the generation pipeline)."""
    result = await transcribe_words(audio_bytes)
    return result.text


async def transcribe_words(audio_bytes: bytes, *, filename: str = "audio.mp3") -> Transcript:
    """Transcript with word-level timestamps — the basis for cuts and subtitles.

    Word timestamps are what let the editor drop pauses without clipping
    speech; ``verbose_json`` is the only response format that carries them.
    """
    if not settings.openai_api_key and settings.elevenlabs_api_key:
        return await _transcribe_scribe(audio_bytes, filename=filename)

    buf = io.BytesIO(audio_bytes)
    buf.name = filename
    resp = await _client().audio.transcriptions.create(
        model=settings.whisper_model,
        file=buf,
        response_format="verbose_json",
        timestamp_granularities=["word", "segment"],
    )

    data = resp.model_dump() if hasattr(resp, "model_dump") else dict(resp)
    flat_words = [
        Word(text=str(w.get("word", "")).strip(), start=float(w.get("start", 0.0)), end=float(w.get("end", 0.0)))
        for w in (data.get("words") or [])
    ]

    segments: list[Segment] = []
    for s in data.get("segments") or []:
        start, end = float(s.get("start", 0.0)), float(s.get("end", 0.0))
        segments.append(
            Segment(
                text=str(s.get("text", "")).strip(),
                start=start,
                end=end,
                words=[w for w in flat_words if start - 1e-3 <= w.start < end + 1e-3],
            )
        )

    if not segments and flat_words:
        segments = [Segment(text=data.get("text", ""), start=flat_words[0].start, end=flat_words[-1].end, words=flat_words)]

    transcript = Transcript(text=str(data.get("text", "")).strip(), segments=segments)
    logger.info(
        "whisper.transcribe_words: {} chars, {} segments, {} words",
        len(transcript.text), len(segments), len(flat_words),
    )
    return transcript


async def _transcribe_scribe(audio_bytes: bytes, *, filename: str) -> Transcript:
    """ElevenLabs Scribe — резервный STT, когда ключа OpenAI нет.

    Прокси не единственный путь, как и у синтеза речи: на записи встречи он
    отказал по своему списку правил («Connection not allowed by ruleset»),
    хотя с сервера ElevenLabs открывается напрямую. Падение прокси не повод
    отменять расшифровку — пробуем прямой путь.
    """
    headers = {"xi-api-key": settings.elevenlabs_api_key}
    files = {"file": (filename, audio_bytes, "audio/mpeg")}
    data = {"model_id": "scribe_v1", "timestamps_granularity": "word"}
    proxy = settings.elevenlabs_proxy or None
    resp = None
    if proxy:
        try:
            async with httpx.AsyncClient(timeout=600.0, proxy=proxy) as client:
                resp = await client.post(_ELEVEN_STT_URL, headers=headers,
                                         files=files, data=data)
        except httpx.HTTPError as exc:
            logger.warning("scribe: прокси не пускает ({}), иду напрямую", str(exc)[:90])
    if resp is None:
        async with httpx.AsyncClient(timeout=600.0) as client:
            resp = await client.post(_ELEVEN_STT_URL, headers=headers,
                                     files=files, data=data)
    if resp.status_code >= 400:
        raise RuntimeError(f"scribe failed {resp.status_code}: {resp.text[:300]}")
    data = resp.json()

    words = [
        Word(text=str(w.get("text", "")).strip(), start=float(w.get("start", 0.0)), end=float(w.get("end", 0.0)))
        for w in (data.get("words") or [])
        # Scribe отдаёт пробелы отдельными токенами — они не слова.
        if str(w.get("type", "word")) == "word" and str(w.get("text", "")).strip()
    ]
    text = str(data.get("text", "")).strip()
    segments = [Segment(text=text, start=words[0].start, end=words[-1].end, words=words)] if words else []
    logger.info("whisper.transcribe_words (scribe): {} chars, {} words", len(text), len(words))
    return Transcript(text=text, segments=segments)
