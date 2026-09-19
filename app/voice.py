"""Озвучка с проверкой: синтез, поиск брака, пересъём дубля.

Раньше конвейер брал первый же дубль и отдавал его в ролик. Заказчик потом
слушал и присылал таймкоды: «на 50-й и 51-й секунде дважды сказано „дорого"»,
«на 41-й обрыв слова». Правка занимала час на ролик и держалась на человеке.

Теперь брак ищет `app/voice_qc.py` по звуку, а текст заранее чистит
`app/voice_text.py`. Синтез недетерминирован: тот же текст со второй попытки
обычно звучит без сбоя, поэтому дубль просто переснимается.

С 17.09 добавлен второй слой проверки — `app/voice_check/`: GPT через OpenRouter
реально СЛУШАЕТ mp3 и ищет брак, который текстовая проверка пропускает:
неправильные ударения («полторы тысячи» → лишний слог), разрывы длинных слов,
числа-паразиты, обрезки бренда «В Т О». Если включён — расширяет число попыток
до `voice_check_max_attempts` (по умолчанию 5).
"""
from __future__ import annotations

import tempfile
from pathlib import Path

from loguru import logger

from app import stress_context, voice_check, voice_qc
from app.config import settings
from app.integrations import elevenlabs, whisperx, yandex_speechkit
from app.voice_text import for_speech, hold_vowels


def _engine() -> str:
    """Какой TTS использовать. Yandex, если задан ключ — иначе ElevenLabs.

    Yandex SpeechKit даёт лучшую русскую фонетику, ElevenLabs ломает ударения
    в числах и омографах. Если заказчик жалуется на «неправильные ударения» —
    переключиться на Yandex, заполнив ключи в .env.
    """
    if settings.yandex_speechkit_api_key and settings.yandex_speechkit_folder_id:
        return "yandex"
    return "elevenlabs"


async def _synthesize(prepared: str, voice_id: str, speaker: str | None) -> bytes:
    """Синтез через активный движок. Возвращает mp3 bytes."""
    if _engine() == "yandex":
        # Для Yandex ElevenLabs voice_id невалиден (UIaC9QMb6UP5hfzy6uOD —
        # это ID ElevenLabs). Передаём voice_id=None — модуль берёт дефолт из .env.
        return await yandex_speechkit.synthesize(prepared, None, speaker=speaker)
    return await elevenlabs.synthesize(prepared, voice_id, speaker=speaker)


# Приведение громкости к вещательной норме. Разные голоса ElevenLabs звучат с
# разной громкостью, и разброс огромен: замер 04.09 по двадцати пробам дал от
# 0.007 до 0.19 RMS — двадцатишестикратная разница. Нынешний голос владельца
# как раз из тихих, и в ролике его приходилось выкручивать вручную. Один и тот
# же фильтр на обоих форматах: выбор голоса не должен решать за громкость.
LOUDNORM = "loudnorm=I=-16:TP=-1.5:LRA=11"


async def speak(text: str, voice_id: str, *, speaker: str | None = None,
                attempts: int | None = None) -> bytes:
    """Озвучка, проверенная на повторы и обрывы. Возвращает mp3.

    Берём ЛУЧШИЙ дубль из сделанных, а не первый чистый: если чистого не
    вышло за отведённые попытки, отдаём тот, где брака меньше — ролик всё
    равно нужно собрать.

    С GPT-аудитом (`voice_check_enabled=True`) число попыток поднимается до
    `voice_check_max_attempts` — синтез недетерминирован, и аудит после
    второго-третьего дубля почти всегда даёт чистый вариант.
    """
    if attempts is None:
        attempts = (settings.voice_check_max_attempts
                    if settings.voice_check_enabled else 3)
    prepared = for_speech(text)
    # Омографы и слова, которых нет в словаре, — по смыслу фразы (11.09).
    prepared = await stress_context.fill(prepared)
    prepared = hold_vowels(prepared)
    if prepared != text:
        logger.info("voice: текст подготовлен к озвучке ({} → {} знаков)",
                    len(text), len(prepared))

    # (a, audio) — кандидат на лучший дубль. Сравниваем по сумме фатальных
    # проблем от обоих слоёв проверки.
    best: tuple[int, bytes] | None = None

    async def _fatal_count(audio: bytes) -> tuple[int, str]:
        """Сколько фатальных проблем нашёл старый + GPT-аудит. + пояснение для лога."""
        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
            f.write(audio)
            probe = Path(f.name)
        try:
            heard = await whisperx.words(audio, "take.mp3")
            holes = voice_qc.unheard_speech(str(probe), heard) if heard else []
            strange = voice_qc.extra_words(prepared, heard) if heard else []
            report = voice_qc.check(str(probe)) if not heard else voice_qc.Report()
        finally:
            probe.unlink(missing_ok=True)

        old_fatal = len(holes) + len(strange) + len(report.repeats) + len(report.breaks)
        where = ", ".join(f"{a:.1f}–{b:.1f}с" for a, b in holes) or report.human()
        if strange:
            where += " | лишние слова: " + " ".join(strange[:5])

        # GPT-аудит — дополнительный слой поверх voice_qc. Стоит ~$0.05 за фразу,
        # зато ловит то, что текстовая проверка пропускает: неправильные
        # ударения, разрывы слов, числа. На каждой итерации — если вдруг
        # openrouter ключ пустой или модель лежит, audit() вернёт пустой
        # отчёт (fail-open: не блокируем сборку).
        if settings.voice_check_enabled:
            ai_report = await voice_check.audit(audio, prepared)
            ai_fatal = ai_report.fatal_count
            if ai_fatal:
                where += f" | GPT-аудит: {ai_report.human()}"
        else:
            ai_fatal = 0

        return old_fatal + ai_fatal, where

    for take in range(1, attempts + 1):
        audio = await _synthesize(prepared, voice_id, speaker=speaker)
        flaws, where = await _fatal_count(audio)

        if not flaws:
            if take > 1:
                logger.info("voice: дубль {} чистый", take)
            return audio
        logger.warning("voice: дубль {} из {} — брак: {}", take, attempts, where)
        if best is None or flaws < best[0]:
            best = (flaws, audio)

    logger.warning("voice: чистого дубля не вышло, беру с наименьшим браком")
    return best[1] if best else b""
