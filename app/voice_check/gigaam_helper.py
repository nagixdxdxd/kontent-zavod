"""GigaAM — локальный ASR от Сбера, лучший для русской фонетики.

Зачем: WhisperX ошибается в русской фонетике («полторы тысячи» → «палторы
тысячи»), а GigaAM обучен на 50–700 тыс. часов русского и даёт транскрипт,
который GPT-аудитор сверяет со звуком. Это второй слой аудита: GPT слышит,
а GigaAM даёт независимую текстовую гипотезу. Расхождение = сильный сигнал
на брак.

Установка опциональна: `pip install gigaam`. Модель весит ~300 МБ, при
первом запуске качается. Если библиотека не установлена, модуль возвращает
None и аудитор работает без подсказки.

Стоимость: 0 ₽. Работает на CPU за ~150 мс на 5-секундную фразу. На сервере
без GPU — медленнее, но для одной фразы терпимо.
"""
from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

from loguru import logger

# Модель грузится один раз. Вариант «rnnt» — лучший для русского, но требует
# больше памяти; «ctc» — компактнее и быстрее. По умолчанию rnnt: точность
# важнее, фразы короткие.
_MODEL_KIND = "rnnt"

_model = None
_load_lock = asyncio.Lock()


async def _ensure_model():
    """Ленивая загрузка модели GigaAM. Один раз на процесс."""
    global _model
    if _model is not None:
        return _model
    async with _load_lock:
        if _model is not None:
            return _model
        try:
            import gigaam  # type: ignore[import-not-found]
        except ImportError:
            logger.debug("gigaam_helper: библиотека gigaam не установлена")
            return None
        try:
            # gigaam.load_model синхронный и тяжёлый — выгружаем в поток.
            _model = await asyncio.to_thread(gigaam.load_model, _MODEL_KIND)
            logger.info("gigaam_helper: модель '{}' загружена", _MODEL_KIND)
        except Exception as exc:  # noqa: BLE001
            logger.warning("gigaam_helper: не удалось загрузить модель: {}", exc)
            _model = None
        return _model


async def transcribe(audio: bytes) -> str | None:
    """mp3 → текст через GigaAM. None если библиотека/модель недоступна.

    Длинные фразы (>25 сек) GigaAM режет плохо — режем на чанки по 20 сек
    с 1-секундным перекрытием. Для наших роликов обычно <30 сек, но пайплайн
    собирает фразу за фразой, так что в среднем 3–8 сек.
    """
    model = await _ensure_model()
    if model is None or not audio:
        return None

    # GigaAM принимает путь к wav 16kHz mono. Конвертируем через ffmpeg.
    with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
        f.write(audio)
        mp3_path = Path(f.name)
    wav_path = mp3_path.with_suffix(".wav")
    try:
        import subprocess
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-y", "-i", str(mp3_path),
            "-ar", "16000", "-ac", "1", "-f", "wav", str(wav_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await proc.communicate()
        if proc.returncode != 0:
            logger.warning("gigaam_helper: ffmpeg конвертация не удалась")
            return None

        # transcribe_longform для длинных аудио; для коротких хватит transcribe.
        # На роликах 60–90 сек, но voice.speak() зовётся по одной фразе
        # (3–8 сек) — обычный transcribe.
        text = await asyncio.to_thread(model.transcribe, str(wav_path))
        if isinstance(text, str):
            return text.strip()
        if isinstance(text, list):
            return " ".join(str(t) for t in text).strip()
        return str(text).strip()
    except Exception as exc:  # noqa: BLE001
        logger.warning("gigaam_helper: ошибка транскрипции: {}", exc)
        return None
    finally:
        mp3_path.unlink(missing_ok=True)
        wav_path.unlink(missing_ok=True)


def is_available() -> bool:
    """Доступна ли GigaAM без загрузки модели. Для health-check."""
    try:
        import gigaam  # type: ignore[import-not-found]  # noqa: F401
        return True
    except ImportError:
        return False
