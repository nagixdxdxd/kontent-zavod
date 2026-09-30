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

import asyncio
import tempfile
from pathlib import Path

from loguru import logger

from app import stress_context, voice_check, voice_qc
from app.config import settings
from app.integrations import elevenlabs, openai_tts, whisper, whisperx
from app.voice_check import bto_specialist
from app.voice_check import fixer as voice_fixer
from app.voice_check.issues import Issue
from app.voice_lexicon import apply_caps_stress
from app.voice_text import for_speech, hold_vowels, spaced_brand


async def _synthesize(prepared: str, voice_id: str, speaker: str | None,
                      take: int = 1) -> bytes:
    """Синтез через выбранный TTS-провайдер. Возвращает mp3 bytes.

    Провайдер задаётся `settings.tts_provider`:
      - "elevenlabs" (по умолчанию) — синтез через ElevenLabs. `voice_id`
        это идентификатор голоса ElevenLabs, `speaker` определяет пресет
        настроек (narrator/partner/...). `seed` фиксирует тембр между
        дублями — без него ElevenLabs v3 дрейфует даже при stability=1.0.
      - "openai" — синтез через gpt-4o-mini-tts. `voice_id` в этом случае
        игнорируется, голос берётся из `settings.openai_tts_voice` (echo
        по умолчанию, одобрен заказчиком 20.09). Этот путь стабильнее для
        русских ударений, если в тексте уже проставлены U+0301 через
        stress.py и переданы `openai_tts_instructions`.
    """
    if settings.tts_provider == "openai":
        return await openai_tts.synthesize(
            prepared,
            voice=settings.openai_tts_voice,
            model=settings.openai_tts_model,
        )
    # Seed сдвигается от дубля к дублю. С фиксированным 42 пересъём возвращал
    # ПОБАЙТОВО тот же файл, если auto-fix не менял текст, — то есть механизм
    # пересъёма не работал вовсе. Замер 25.09 на кадре 2: seed 42 стабильно
    # давал «вОсемь» как «во семь», а 41, 43 и 44 читали слово верно. Первый
    # дубль по-прежнему 42 — тембр, одобренный заказчиком, не меняется.
    return await elevenlabs.synthesize(prepared, voice_id, speaker=speaker,
                                       seed=41 + take)


# Приведение громкости к вещательной норме. Разные голоса ElevenLabs звучат с
# разной громкостью, и разброс огромный: замер 04.09 по двадцати пробам дал от
# 0.007 до 0.19 RMS — двадцатишестикратная разница. Нынешний голос владельца
# как раз из тихих, и в ролике его приходилось выкручивать вручную. Один и тот
# же фильтр на обоих форматах: выбор голоса не должен решать за громкость.
LOUDNORM = "loudnorm=I=-16:TP=-1.5:LRA=11"


def _noise_key(word: str) -> str:
    """Слово без того, что аудитор всё равно не передаёт: метки и «ё».

    Метку U+0301 промпт от него не требует: поле `heard` описано как «как
    фактически прозвучало», без слова о разметке (`voice_check/prompts.py`).
    Поэтому «килогра́мм» → «килограмм» не сообщает, какой слог прозвучал
    ударным, — это то же слово в обычном написании. Буква «ё» туда же:
    «четырёхсот» → «четырехсот» это орфография расшифровки, а не брак.
    """
    return (word.lower().strip(" .,!?«»")
            .replace("\u0301", "").replace("ё", "е"))


def _useful_issues(issues: list[Issue]) -> list[Issue]:
    """Отсеивает вердикты аудитора, которые ничего не сообщают.

    Классы шума:

      * `number` — аудитор требует заменить верно произнесённое «двадцать три»
        на «23», то есть жалуется на правильное поведение: цифр в озвучке быть
        и не должно, их раскрывает `voice_text`. Числа теперь сверяет
        `voice_qc.wrong_numbers` по ЗНАЧЕНИЮ, и делает это точно — на том же
        дубле (26.09, кадр 2) она поймала настоящую подмену 8 на 7.
      * пары, где услышанное совпадает с ожидаемым с точностью до метки
        ударения и «ё»: «рублей» → «рублей», «килогра́мм» → «килограмм»,
        «четырёхсот» → «четырехсот». Сказать им нечего — см. `_noise_key`.

        До 30.09 метка в сравнении участвовала, потому что «деше́вле» →
        «дешевле» считалось законной жалобой: написано с ударением, прочитано
        без. Полный прогон минуты v13 показал, что это не так. Аудитор выдаёт
        такие пары ПАЧКОЙ — на одном дубле сразу «килогра́мм», «доро́же»,
        «ча́ша», «деше́вле», «втро́е», «вы́ше», то есть каждое размеченное слово
        фразы, — и это его манера писать `heard` без метки, а не семь
        одновременных ошибок ударения. Из двенадцати дублей того прогона семь
        отбито аудитором, и почти все — так.

    Настоящее ударение он всё ещё ловит: там `heard` написан ДРУГИМИ буквами
    («маржа» → «моржа», «восемь» → «во семь»), и такая пара проходит фильтр.

    Шум этот не безобиден: из-за него ни один дубль не объявлялся чистым, цикл
    всегда доходил до последней попытки, а auto-fix правил текст по пустому
    поводу.
    """
    out: list[Issue] = []
    for issue in issues:
        if issue.kind == "number":
            continue
        want = _noise_key(issue.word)
        got = _noise_key(issue.heard)
        if got and want == got:
            continue
        out.append(issue)
    return out


class NotClean(RuntimeError):
    """Чистый дубль не вышел за отведённые попытки — в strict-режиме.

    Отдельное исключение, а не общий RuntimeError: вызывающий должен уметь
    отличить «озвучка не получилась» от «упал API» и решить сам — переснять
    ещё, разбить фразу короче или позвать человека.
    """


async def speak(text: str, voice_id: str, *, speaker: str | None = None,
                attempts: int | None = None,
                strict: bool | None = None) -> bytes:
    """Озвучка с проверкой и auto-fix. Возвращает mp3.

    Цикл (до `attempts` итераций):
      1. Синтез через ElevenLabs.
      2. Проверка: voice_qc + voice_check (Gemini).
      3. Если есть фатальные issues — применить auto-fix к тексту, повторить.
      4. Иначе — вернуть дубль.

    `strict` (по умолчанию из `settings.voice_strict`, с 26.09 включён):
    наружу уходит только чистый дубль, иначе `NotClean`. Это и есть разница
    между «почти без дефектов» и «без дефектов»: пока функция возвращает
    лучший-из-плохих, брак уходит в ролик молча, сколько бы проверок мы ни
    добавили. `strict=False` — прежнее поведение, берём лучший дубль и ролик
    собирается всегда. Auto-fix логируется чтобы видеть, какие правила
    сработали и в каком дубле.
    """
    if strict is None:
        strict = settings.voice_strict
    if attempts is None:
        attempts = (settings.voice_check_max_attempts
                    if settings.voice_check_enabled else 3)
    prepared = for_speech(text)
    # Омографы и слова, которых нет в словаре, — по смыслу фразы (11.09).
    prepared = await stress_context.fill(prepared)
    # Разметка ставится ПОСЛЕДНЕЙ, иначе следующий шаг дописывает вторую
    # метку поверх первой. Так и было: лексикон ставил «назвАл», а идущий
    # следом stress_context не видел в CAPS ударения и добавлял свой U+0301 —
    # в ElevenLabs уходило «назвА́л», «владЕ́льцу», «килогрА́мм».
    #
    # 25.09: метка одна на обоих провайдерах — U+0301. Заказчик сравнил на
    # слух шесть проб (два голоса × три разметки: U+0301, заглавная гласная,
    # удвоение гласной «килограамм») и выбрал Fuad с U+0301. Заглавные
    # остались в `style="caps"` как запасной вариант 22.09, но в конвейере
    # не используются — у них своя морока с «Ы» и «Ё». Удвоение отклонено:
    # оно ломает текстовые проверки, «килограамм» для voice_qc.extra_words
    # уже не слово.
    prepared = apply_caps_stress(prepared, style="acute")
    if settings.tts_provider == "openai":
        prepared = spaced_brand(prepared)
    else:
        # «Смену» ElevenLabs тянет к «смине» — правило ставит заглавную «Е».
        prepared = hold_vowels(prepared)
    # 20.09 v4 (отменено): text_normalize добавлял дефисы и break-теги в
    # длинные слова. Заказчик отверг — звучит «ужасно». Оставили только
    # stress.py + stress_context + лексикон, остальное не трогаем.
    if prepared != text:
        logger.info("voice: текст подготовлен к озвучке ({} → {} знаков)",
                    len(text), len(prepared))

    # (оценка, audio) — кандидат на лучший дубль.
    best: tuple[tuple[int, int], bytes] | None = None
    # Текст, который реально пойдёт в следующую попытку. На первой итерации —
    # это `prepared`, дальше может меняться через auto-fix.
    current_text = prepared
    # Какие правила auto-fix уже применялись — не повторяем то же самое.
    applied_rules: set[str] = set()
    # Описание брака последнего дубля — для сообщения в strict-режиме.
    last_where = ""

    async def _second_opinion(audio: bytes) -> list[tuple[float, float, str]]:
        """Вторая расшифровка, другим движком (OpenAI whisper-1).

        Одного ASR недостаточно: его языковая модель достраивает правдоподобный
        текст из смазанного звука и прячет брак. Замер 26.09 на кадре 2 — из
        трёх слушателей дефект «во семь» вместо «во́семь» увидели whisper-1 и
        Gemini, а WhisperX выдал «8 грамм», и все текстовые проверки поверх
        него промолчали. Молчим об ошибках: проверка не должна ронять сборку.
        """
        try:
            transcript = await whisper.transcribe_words(audio, filename="take.mp3")
            return [(w.start, w.end, w.text) for w in transcript.words]
        except Exception as exc:                       # noqa: BLE001 — любая
            logger.warning("voice: вторая расшифровка не вышла ({})", exc)
            return []

    async def _audit(audio: bytes) -> tuple[tuple[int, int], str, list[Issue]]:
        """Возвращает (оценка брака, описание для лога, issues).

        Оценка — пара (твёрдые улики, мягкие).

        ТВЁРДЫЕ блокируют дубль: слово не из языка, слово не из сценария,
        разошедшееся число, лишнее или пропавшее слово — и вердикт аудитора,
        который слушает звук. Аудитор здесь потому, что ударение больше никто
        не видит: по расшифровке его нет в принципе.

        МЯГКИЕ только помогают выбрать между дублями и никогда не блокируют:
        тишина без слов и спор двух расшифровок — у обоих известны ложные
        срабатывания. Замер 26.09: кадр 7 не прошёл ворота восемь дублей
        подряд из-за «ASR спорят: — / и», то есть одного лишнего союза у
        одного движка, — хотя по твёрдым уликам все восемь были чисты.

        Сравниваются по порядку, поэтому дубль с настоящим браком никогда не
        обойдёт чистый, которому померещилась пауза: раньше из четырёх дублей
        кадра 2 конвейер выбирал первый — единственный с «во семь» вместо
        «восемь», — потому что трём чистым насчитали ложных пропусков больше.
        """
        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
            f.write(audio)
            probe = Path(f.name)
        try:
            heard, second = await asyncio.gather(
                whisperx.words(audio, "take.mp3"), _second_opinion(audio))
            holes = voice_qc.unheard_speech(str(probe), heard) if heard else []
            # Твёрдые проверки — по ОБЕИМ расшифровкам: что скрыла одна,
            # показывает другая. Брак берём объединением, а не пересечением.
            strange, garbled, bad_nums, off_script = [], [], [], []
            # Пропавшие слова (`-слово`) держим отдельно от лишних. Лишнее
            # слово берём от любой расшифровки — его кто-то да услышал. А
            # пропажу признаём только если её увидели ОБЕ: на кадре 4 сценария
            # v13 (прогон 30.09) «-рублей» показала одна расшифровка, вторая
            # слово слышала, и дубль уходил в брак из-за спора движков, а не
            # из-за озвучки. Спор движков — мягкий сигнал, у него своя графа.
            dropped: list[set[str]] = []
            for words in (heard, second):
                if not words:
                    continue
                found = voice_qc.extra_words(current_text, words)
                strange += [w for w in found if not w.startswith("-")]
                dropped.append({w for w in found if w.startswith("-")})
                garbled += voice_qc.garbled_words(current_text, words)
                bad_nums += voice_qc.wrong_numbers(current_text, words)
                off_script += voice_qc.off_script_words(current_text, words)
            # Пропавшее слово блокирует дубль, только если его не услышали ОБА
            # движка — в этом и смысл двух расшифровок. С одним движком
            # пересечения не существует: множество пересекается само с собой, и
            # промах единственного распознавателя становится жёстким браком.
            # 30.09: WhisperX отвалился по деньгам, и ворота забраковали десять
            # дублей подряд за «-рублей», пометив саму озвучку чистой.
            if len(dropped) >= 2:
                strange += sorted(set.intersection(*dropped))
            elif dropped and dropped[0]:
                logger.info("voice: движок один, пропажи {} не блокируют",
                            " ".join(sorted(dropped[0])[:5]))
            disagree = voice_qc.asr_disagreement(heard, second)
            report = voice_qc.check(str(probe)) if not heard else voice_qc.Report()
        finally:
            probe.unlink(missing_ok=True)

        off_script = list(dict.fromkeys(off_script))
        hard = (len(strange) + len(garbled) + len(set(bad_nums))
                + len(off_script))
        soft = (len(holes) + len(report.repeats) + len(report.breaks)
                + len(disagree))
        where = ", ".join(f"{a:.1f}–{b:.1f}с" for a, b in holes) or report.human()
        if strange:
            where += " | лишние слова: " + " ".join(strange[:5])
        if garbled:
            where += " | не слова: " + " ".join(garbled[:5])
        if bad_nums:
            where += " | числа: " + "; ".join(dict.fromkeys(bad_nums))
        if off_script:
            where += " | не по сценарию: " + " ".join(off_script[:5])
        if disagree:
            where += " | ASR спорят: " + "; ".join(disagree[:4])

        ai_issues: list[Issue] = []
        if settings.voice_check_enabled:
            ai_report = await voice_check.audit(audio, current_text)
            ai_issues = _useful_issues(ai_report.issues)
            ai_fatal = sum(1 for i in ai_issues if i.is_fatal())
            if ai_fatal:
                where += " | GPT-аудит: " + "; ".join(
                    f"[{i.kind}] {i.start:.1f}–{i.end:.1f}с «{i.word}» → «{i.heard}»"
                    for i in ai_issues if i.is_fatal()
                )
            # Вердикт аудитора — твёрдая улика: он единственный слышит
            # ударение, а по расшифровке его не видно.
            return (hard + ai_fatal, soft), where, ai_issues
        return (hard, soft), where, []

    for take in range(1, attempts + 1):
        audio = await _synthesize(current_text, voice_id, speaker=speaker, take=take)
        flaws, where, ai_issues = await _audit(audio)
        last_where = where

        # Чистый = нет твёрдых улик. Мягкие сигналы (ложная тишина, спор
        # движков об окончании) в лог идут, но дубль не держат.
        if flaws[0] == 0:
            if take > 1:
                logger.info("voice: дубль {} чистый", take)
            if flaws[1]:
                logger.info("voice: мягкие сигналы на чистом дубле — {}", where)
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

    if strict:
        raise NotClean(
            f"чистого дубля не вышло за {attempts} попыток: {last_where}"
        )
    logger.warning("voice: чистого дубля не вышло, беру с наименьшим браком")
    return best[1] if best else b""
