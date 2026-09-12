"""Озвучка с проверкой: синтез, поиск брака, пересъём дубля.

Раньше конвейер брал первый же дубль и отдавал его в ролик. Заказчик потом
слушал и присылал таймкоды: «на 50-й и 51-й секунде дважды сказано „дорого“»,
«на 41-й обрыв слова». Правка занимала час на ролик и держалась на человеке.

Теперь брак ищет `app/voice_qc.py` по звуку, а текст заранее чистит
`app/voice_text.py`. Синтез недетерминирован: тот же текст со второй попытки
обычно звучит без сбоя, поэтому дубль просто переснимается.
"""
from __future__ import annotations

import tempfile
from pathlib import Path

from loguru import logger

from app import stress_context, voice_qc
from app.integrations import elevenlabs, whisperx
from app.voice_text import for_speech, hold_vowels


# Приведение громкости к вещательной норме. Разные голоса ElevenLabs звучат с
# разной громкостью, и разброс огромен: замер 04.09 по двадцати пробам дал от
# 0.007 до 0.19 RMS — двадцатишестикратная разница. Нынешний голос владельца
# как раз из тихих, и в ролике его приходилось выкручивать вручную. Один и тот
# же фильтр на обоих форматах: выбор голоса не должен решать за громкость.
LOUDNORM = "loudnorm=I=-16:TP=-1.5:LRA=11"


async def speak(text: str, voice_id: str, *, speaker: str | None = None,
                attempts: int = 3) -> bytes:
    """Озвучка, проверенная на повторы и обрывы. Возвращает mp3.

    Берём ЛУЧШИЙ дубль из сделанных, а не первый чистый: если чистого не
    вышло за отведённые попытки, отдаём тот, где брака меньше — ролик всё
    равно нужно собрать.
    """
    prepared = for_speech(text)
    # Омографы и слова, которых нет в словаре, — по смыслу фразы (11.09).
    prepared = await stress_context.fill(prepared)
    prepared = hold_vowels(prepared)
    if prepared != text:
        logger.info("voice: текст подготовлен к озвучке ({} → {} знаков)",
                    len(text), len(prepared))

    best: tuple[int, bytes] | None = None
    for take in range(1, attempts + 1):
        audio = await elevenlabs.synthesize(prepared, voice_id, speaker=speaker)
        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
            f.write(audio)
            probe = Path(f.name)
        try:
            # Главная проверка: где звучит речь, а слов в расшифровке нет —
            # это и есть запинка. Она поймала повтор «дорого» на 49.7–50.3,
            # который заказчик услышал, а обе расшифровки «склеили».
            heard = await whisperx.words(audio, "take.mp3")
            holes = voice_qc.unheard_speech(str(probe), heard) if heard else []
            # Лишнее слово в расшифровке — синтез что-то вставил или заело
            # («килограмма есть» вместо «килограмм», заказчик 08.09).
            strange = voice_qc.extra_words(prepared, heard) if heard else []
            # Без расшифровки (нет ключа, провайдер молчит) остаётся звуковая
            # проверка: она грубее, зато не зависит ни от чего.
            report = voice_qc.check(str(probe)) if not heard else voice_qc.Report()
        finally:
            probe.unlink(missing_ok=True)

        flaws = len(holes) + len(strange) + len(report.repeats) + len(report.breaks)
        if not flaws:
            if take > 1:
                logger.info("voice: дубль {} чистый", take)
            return audio
        where = ", ".join(f"{a:.1f}–{b:.1f}с" for a, b in holes) or report.human()
        if strange:
            where += " | лишние слова: " + " ".join(strange[:5])
        logger.warning("voice: дубль {} из {} — запинки: {}", take, attempts, where)
        if best is None or flaws < best[0]:
            best = (flaws, audio)

    logger.warning("voice: чистого дубля не вышло, беру с наименьшим браком")
    return best[1] if best else b""
