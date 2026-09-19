"""Озвучка с проверкой: синтез, поиск брака, пересъём дубля + auto-fix.

Раньше конвейер брал первый же дубль и отдавал его в ролик. Заказчик потом
слушал и присылал таймкоды: «на 50-й и 51-й секунде дважды сказано „дорого"»,
«на 41-й обрыв слова». Правка занимала час на ролик и держалась на человеке.

Теперь брак ищет `app/voice_qc.py` по звуку, а текст заранее чистит
`app/voice_text.py`. Синтез недетерминирован: тот же текст со второй попытки
обычно звучит без сбоя, поэтому дубль просто переснимается.

С 19.09 добавлен второй слой проверки — `app/voice_check/`: Gemini через
OpenRouter реально СЛЫШИТ mp3 и ищет брак, который текстовая проверка
пропускает: неправильные ударения («полторы тысячи» → лишний слог),
разрывы длинных слов, числа-паразиты, обрезки бренда «В Т О». Если
включён — расширяет число попыток до `voice_check_max_attempts` (по
умолчанию 5).

С 19.09 также добавлен auto-fix (`app/voice_check/fixer.py`): если Gemini
нашёл проблему, перед пересинтезом применяется правило правки текста
(например, «В Т О» → «Вэ Тэ О», снять метку ударения U+0301 со спорного
слова, добавить дефис в разорванное). Это превращает детерминированный баг
синтеза в случайный и второй дубль почти всегда чистый.
"""
from __future__ import annotations

import tempfile
from pathlib import Path

from loguru import logger

from app import stress_context, voice_check, voice_qc
from app.config import settings
from app.integrations import elevenlabs, whisperx
from app.voice_check import bto_specialist
from app.voice_check import fixer as voice_fixer
from app.voice_check.issues import Issue
from app.voice_text import for_speech, hold_vowels


async def _synthesize(prepared: str, voice_id: str, speaker: str | None) -> bytes:
    """Синтез через ElevenLabs. Возвращает mp3 bytes.

    `seed` фиксирует тембр между дублями — без него ElevenLabs v3 дрейфует
    даже при stability=1.0. Используем 42 как базу — для каждого voice_id
    можно подобрать своё значение через voice_seed_override.
    """
    return await elevenlabs.synthesize(prepared, voice_id, speaker=speaker, seed=42)


# Приведение громкости к вещательной норме. Разные голоса ElevenLabs звучат с
# разной громкостью, и разброс огромный: замер 04.09 по двадцати пробам дал от
# 0.007 до 0.19 RMS — двадцатишестикратная разница. Нынешний голос владельца
# как раз из тихих, и в ролике его приходилось выкручивать вручную. Один и тот
# же фильтр на обоих форматах: выбор голоса не должен решать за громкость.
LOUDNORM = "loudnorm=I=-16:TP=-1.5:LRA=11"


async def speak(text: str, voice_id: str, *, speaker: str | None = None,
                attempts: int | None = None) -> bytes:
    """Озвучка с проверкой и auto-fix. Возвращает mp3.

    Цикл (до `attempts` итераций):
      1. Синтез через ElevenLabs.
      2. Проверка: voice_qc + voice_check (Gemini).
      3. Если есть фатальные issues — применить auto-fix к тексту, повторить.
      4. Иначе — вернуть дубль.

    Берём ЛУЧШИЙ дубль если чистого не вышло за attempts. Auto-fix логируется
    чтобы видеть, какие правила сработали и в каком дубле.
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

    # (flaws, audio) — кандидат на лучший дубль.
    best: tuple[int, bytes] | None = None
    # Текст, который реально пойдёт в следующую попытку. На первой итерации —
    # это `prepared`, дальше может меняться через auto-fix.
    current_text = prepared
    # Какие правила auto-fix уже применялись — не повторяем то же самое.
    applied_rules: set[str] = set()

    async def _audit(audio: bytes) -> tuple[int, str, list[Issue]]:
        """Возвращает (кол-во фатальных проблем, описание для лога, issues)."""
        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
            f.write(audio)
            probe = Path(f.name)
        try:
            heard = await whisperx.words(audio, "take.mp3")
            holes = voice_qc.unheard_speech(str(probe), heard) if heard else []
            strange = voice_qc.extra_words(current_text, heard) if heard else []
            report = voice_qc.check(str(probe)) if not heard else voice_qc.Report()
        finally:
            probe.unlink(missing_ok=True)

        old_fatal = len(holes) + len(strange) + len(report.repeats) + len(report.breaks)
        where = ", ".join(f"{a:.1f}–{b:.1f}с" for a, b in holes) or report.human()
        if strange:
            where += " | лишние слова: " + " ".join(strange[:5])

        ai_issues: list[Issue] = []
        if settings.voice_check_enabled:
            ai_report = await voice_check.audit(audio, current_text)
            if ai_report.fatal_count:
                where += f" | GPT-аудит: {ai_report.human()}"
            ai_issues = ai_report.issues
            return old_fatal + ai_report.fatal_count, where, ai_issues
        return old_fatal, where, []

    for take in range(1, attempts + 1):
        audio = await _synthesize(current_text, voice_id, speaker=speaker)
        flaws, where, ai_issues = await _audit(audio)

        if not flaws:
            if take > 1:
                logger.info("voice: дубль {} чистый", take)
            return audio
        logger.warning("voice: дубль {} из {} — брак: {}", take, attempts, where)
        if best is None or flaws < best[0]:
            best = (flaws, audio)

        # Auto-fix: если есть Gemini-issues и ещё не все правила испробованы,
        # пробуем править текст и переснимать.
        if ai_issues and settings.voice_check_enabled:
            # Сначала специалист по В Т О — на каждой попытке новый вариант.
            # Smoke-тест 19.09 показал что общий _rule_bto застревает в
            # замкнутом круге; специалист перебирает 14 вариантов по очереди.
            bto_result = bto_specialist.apply_bto_specialist(current_text, take)
            if bto_result is not None:
                applied_rules.add(bto_result.rule)
                logger.info(
                    "voice: В Т О specialist на дубле {} ({})",
                    take, bto_result.variant,
                )
                current_text = bto_result.new_text
                continue  # сразу следующая попытка с новым текстом

            # Затем общий fixer для остальных правил (stress, number, etc).
            new_text, fixes = voice_fixer.apply_fixes(current_text, ai_issues)
            new_rules = {f.rule for f in fixes if f.rule not in applied_rules}
            if new_text != current_text and new_rules:
                applied_rules.update(new_rules)
                logger.info(
                    "voice: auto-fix на дубле {} (правила {}): '{}...' → '{}...'",
                    take, sorted(new_rules),
                    current_text[:40], new_text[:40],
                )
                current_text = new_text
            # Если ни одно правило не сработало — оставляем текст, следующая
            # попытка будет с тем же текстом (надежда на недетерминированность).

    logger.warning("voice: чистого дубля не вышло, беру с наименьшим браком")
    return best[1] if best else b""
