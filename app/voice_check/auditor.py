"""GPT-аудитор озвучки через OpenRouter.

Отправляет синтезированный mp3 в openai/gpt-audio и получает структурированный
отчёт о проблемах произношения. Это основной слой аудита: GPT реально СЛЫШИТ
фонетику, а не только текст, поэтому ловит то, что текстовые правила
(`app/voice_qc.py`) пропускают — неправильные ударения, разрывы слов, числа.

Стоимость: $32/1M токенов audio input. На ролик ~90с это ≈ $0.05–0.15 за
аудит. Дороже, чем старый voice_qc, но дешевле, чем час ручной правки.

Технические нюансы:
  - OpenAI gpt-audio принимает audio только в формате WAV (PCM 24kHz mono).
    MP3 формально поддерживается, но на практике провайдер чаще отдаёт 400
    или игнорирует аудио. Поэтому конвертируем mp3 → wav через ffmpeg.
  - Нужно явно указать `modalities: ["text", "audio"]` — без этого OpenAI
    модель не понимает, что ей шлют аудио, и отвечает «пришлите файл».
  - base64 — ЧИСТЫЙ, без data: URL префикса. Префикс ломает парсинг.
"""
from __future__ import annotations

import asyncio
import base64
import json
import re
import tempfile
from pathlib import Path

import httpx
from loguru import logger

from app.config import settings
from app.voice_check import gigaam_helper
from app.voice_check.bto_filter import filter_bto_false_positives
from app.voice_check.issues import Issue, IssueKind, Report
from app.voice_check.prompts import SYSTEM, user_message


_AUDIO_FORMAT = "wav"           # WAV — надёжнее всего для OpenAI audio
_WAV_SR = 24000                  # 24 kHz — родная частота OpenAI gpt-audio
# Маппинг kind'ов, которые иногда выдаёт Gemini / другие модели, на наши
# внутренние. Gemini часто пишет "Removed" вместо "missing" и "Added"
# вместо "extra" — это правильно по смыслу, но в нашем коде должны быть
# наши имена, иначе severity() и is_fatal() не сработают.
_KIND_ALIASES: dict[str, str] = {
    "removed": "missing",
    "missing_word": "missing",
    "added": "extra",
    "extra_word": "extra",
    "replaced": "wrong_word",
    "wrong_stress": "stress",
    "wrongstress": "stress",
    "stress_error": "stress",
    "number_error": "number",
    "mispronounced": "wrong_word",
    "mispronunciation": "wrong_word",
    "replacement": "wrong_word",
    "repetition": "extra",
    "pace_warning": "pace",
    "pace_issue": "pace",
}
_VALID_KINDS = {"stress", "break", "missing", "extra",
                "number", "wrong_word", "pace"}


async def _to_wav(audio: bytes) -> bytes:
    """mp3/aiff/whatever → WAV 24kHz mono PCM через ffmpeg.

    Если на входе уже WAV и частота та — пропускаем конвертацию.
    Если ffmpeg недоступен — отдаём как есть (провайдер может принять mp3).
    """
    # Быстрый путь: если конвертация не нужна и формат уже wav, всё равно
    # пережимаем через ffmpeg — нужно гарантировать PCM 24kHz mono, иначе
    # OpenAI ругается.
    with tempfile.NamedTemporaryFile(suffix=".in", delete=False) as fi:
        fi.write(audio)
        src = Path(fi.name)
    dst = src.with_suffix(".wav")
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-y", "-i", str(src),
            "-ar", str(_WAV_SR), "-ac", "1", "-f", "wav", str(dst),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
        if proc.returncode != 0:
            err = stderr.decode("utf-8", errors="replace")[:200]
            logger.warning("voice_check: ffmpeg конвертация не удалась: {}", err)
            return audio  # отдадим как есть — может mp3 прокатит
        return dst.read_bytes()
    except FileNotFoundError:
        logger.warning("voice_check: ffmpeg не найден, шлём исходный формат")
        return audio
    finally:
        src.unlink(missing_ok=True)
        dst.unlink(missing_ok=True)


def _audio_data_url(audio: bytes) -> str:
    """mp3 → base64 строка для OpenRouter input_audio.

    OpenRouter (как и OpenAI Audio API) ждёт ЧИСТЫЙ base64 в поле `data`,
    без data URL-префикса (`data:audio/mp3;base64,...`). С префиксом провайдер
    возвращает 400 «invalid base64-encoded value».
    """
    return base64.b64encode(audio).decode("ascii")


def _parse_report(payload: dict, model: str, audio_seconds: float) -> Report:
    """GPT любит оборачивать JSON в ```json … ```. Достаём что есть."""
    issues: list[Issue] = []
    raw_issues = payload.get("issues") or []
    if not isinstance(raw_issues, list):
        raw_issues = []
    for it in raw_issues:
        if not isinstance(it, dict):
            continue
        kind = str(it.get("kind", "")).strip().lower()
        # Алиасы для моделей, которые пишут kind по-своему (Gemini: Removed/
        # Added/Replaced). Нормализуем к нашему enum'у.
        kind = _KIND_ALIASES.get(kind, kind)
        if kind not in _VALID_KINDS:
            continue
        try:
            start = float(it.get("start", 0) or 0)
            end = float(it.get("end", 0) or 0)
        except (TypeError, ValueError):
            start = end = 0.0
        issues.append(Issue(
            kind=kind,  # type: ignore[arg-type]
            word=str(it.get("word", "")).strip(),
            heard=str(it.get("heard", "")).strip(),
            start=start,
            end=end,
            detail=str(it.get("detail", "")).strip(),
            fix=str(it.get("fix", "")).strip(),
        ))
    # Фильтруем false-positive issues про бренд В Т О. Gemini-классификатор
    # не различает варианты написания бренда (В Т О / ВТО / Вэ Тэ О) и
    # считает любое расхождение между текстом и звуком браком. Для бренда
    # это нормально — все варианты валидны.
    issues = filter_bto_false_positives(issues)
    transcript = str(payload.get("transcript", "")).strip()
    return Report(
        issues=issues,
        transcript=transcript,
        model=model,
        audio_seconds=audio_seconds,
    )


def _extract_json(text: str) -> dict | None:
    """Достаём первый валидный JSON-объект из текста.

    openai/gpt-audio через OpenRouter обычно возвращает чистый JSON, но иногда
    оборачивает в ```json … ``` или добавляет пояснение. Безопаснее всего
    найти первую «{» и парсить от неё через балансировку скобок.
    """
    if not text:
        return None
    text = text.strip()
    # Снимаем markdown-обёртку, если есть.
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```\s*$", "", text)
    # Быстрый путь — текст целиком JSON.
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # Ищем первую «{» и балансируем скобки.
    start = text.find("{")
    while start != -1:
        depth = 0
        for i in range(start, len(text)):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start:i + 1])
                    except json.JSONDecodeError:
                        break
        start = text.find("{", start + 1)
    return None


async def _probe_audio_seconds(audio: bytes) -> float:
    """Длина mp3 через ffprobe. 0.0 если ffprobe недоступен."""
    if not audio:
        return 0.0
    with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
        f.write(audio)
        path = Path(f.name)
    try:
        proc = await _run(["ffprobe", "-v", "error",
                            "-show_entries", "format=duration",
                            "-of", "default=noprint_wrappers=1:nokey=1",
                            str(path)])
        out = (proc.stdout or "").strip()
        return float(out) if out else 0.0
    except (ValueError, OSError):
        return 0.0
    finally:
        path.unlink(missing_ok=True)


async def _run(cmd: list[str]) -> "subprocess.CompletedProcess[str]":  # type: ignore[name-defined]
    import asyncio
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    stdout, stderr = await proc.communicate()
    return type("R", (), {
        "stdout": stdout.decode("utf-8", errors="replace"),
        "stderr": stderr.decode("utf-8", errors="replace"),
        "returncode": proc.returncode,
    })()


async def audit(audio: bytes, expected_text: str, *,
                gigaam_transcript: str | None = None) -> Report:
    """Главная функция: GPT слушает mp3 и возвращает отчёт о браке.

    Args:
        audio: mp3 bytes синтезированной речи.
        expected_text: текст, который должен был прозвучать.
        gigaam_transcript: транскрипт от GigaAM (если получили) — передаётся
            в промпт как фонетическая подсказка. Если None — аудитор слышит
            только mp3.

    Returns:
        Report с issues. ok=True если фатальных проблем нет.
        При любой ошибке возвращает Report с пустым issues (fail-open:
        лучше пропустить брак, чем ронять сборку ролика).
    """
    if not settings.openrouter_api_key:
        logger.warning("voice_check: openrouter_api_key пуст — аудит пропущен")
        return Report(model="(disabled)", audio_seconds=0.0)

    model = settings.voice_check_model
    audio_seconds = await _probe_audio_seconds(audio)
    # OpenAI gpt-audio принимает только WAV PCM 24kHz mono. MP3 формально
    # поддерживается, но на практике провайдер возвращает 400 или «не вижу
    # аудио». Конвертим заранее.
    wav_audio = await _to_wav(audio)
    data_b64 = _audio_data_url(wav_audio)

    # Если GigaAM ещё не звали — зовём. Это второй слой аудита: локальный ASR
    # для русской фонетики, чьи таймкоды помогают GPT точнее локализовать
    # брак. Опционально — если не установлен, вернёт None.
    if gigaam_transcript is None:
        try:
            gigaam_transcript = await gigaam_helper.transcribe(audio)
        except Exception as exc:  # noqa: BLE001
            logger.debug("voice_check: GigaAM недоступен ({})", exc)
            gigaam_transcript = None

    body = {
        "model": model,
        # Только текст на выходе — нам нужен JSON-отчёт, не аудио в ответ.
        # Если указать ["text", "audio"], провайдер требует stream: true.
        # modalities нужен потому, что OpenAI gpt-audio иначе игнорирует
        # input_audio в content и просит «пришлите файл».
        "modalities": ["text"],
        "messages": [
            {"role": "system", "content": SYSTEM},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": user_message(expected_text, gigaam_transcript)},
                    {"type": "input_audio",
                     "input_audio": {"data": data_b64, "format": _AUDIO_FORMAT}},
                ],
            },
        ],
        # Хватает для отчёта на 10–20 проблем; аудио-токены считаются отдельно.
        "max_tokens": 1500,
        "temperature": 0.0,
    }

    headers = {
        "Authorization": f"Bearer {settings.openrouter_api_key}",
        "Content-Type": "application/json",
    }
    if settings.openrouter_referer:
        headers["HTTP-Referer"] = settings.openrouter_referer
    if settings.openrouter_title:
        headers["X-Title"] = settings.openrouter_title

    url = settings.openrouter_base_url.rstrip("/") + "/chat/completions"
    try:
        async with httpx.AsyncClient(timeout=120) as client:
            r = await client.post(url, json=body, headers=headers)
    except httpx.HTTPError as exc:
        logger.error("voice_check: HTTP-ошибка к OpenRouter: {}", exc)
        return Report(model=model, audio_seconds=audio_seconds)

    if r.status_code != 200:
        logger.error("voice_check: OpenRouter вернул {} — {}", r.status_code, r.text[:300])
        return Report(model=model, audio_seconds=audio_seconds)

    try:
        data = r.json()
    except json.JSONDecodeError:
        logger.error("voice_check: ответ не JSON: {}", r.text[:200])
        return Report(model=model, audio_seconds=audio_seconds)

    # OpenRouter: choices[0].message.content — строка (или массив content parts).
    try:
        msg = data["choices"][0]["message"]
        text = msg.get("content", "")
        if isinstance(text, list):
            text = "".join(p.get("text", "") for p in text if isinstance(p, dict))
        text = str(text).strip()
    except (KeyError, IndexError, TypeError):
        logger.error("voice_check: странный ответ: {}", str(data)[:300])
        return Report(model=model, audio_seconds=audio_seconds)

    payload = _extract_json(text)
    if payload is None:
        # Не нашли JSON — логируем, что модель вернула, и не блокируем сборку.
        logger.warning("voice_check: не нашли JSON в ответе: {}", text[:200])
        return Report(model=model, audio_seconds=audio_seconds,
                      transcript=text[:500])

    report = _parse_report(payload, model=model, audio_seconds=audio_seconds)
    if not report.ok:
        logger.info("voice_check: аудитор нашёл {} проблем (фат {})",
                    len(report.issues), report.fatal_count)

    # ASR-проверка опасных паттернов (20.09 v2): если GigaAM расшифровал
    # что-то из DANGEROUS_PATTERNS (например, «Ухголь» вместо «Уголь»),
    # добавляем жёсткий wrong_word. Это второй слой после Gemini — Gemini
    # может пропустить, GigaAM поймает фонетически.
    if gigaam_transcript:
        dangerous_issues = _detect_dangerous_patterns(gigaam_transcript)
        if dangerous_issues:
            logger.warning(
                "voice_check: ASR-проверка поймала {} опасных паттернов: {}",
                len(dangerous_issues),
                [(i.word, i.heard) for i in dangerous_issues],
            )
            report.issues.extend(dangerous_issues)

    return report


def _detect_dangerous_patterns(asr_transcript: str) -> list[Issue]:
    """Ищет опасные фонетические паттерны в ASR-расшифровке.

    Каждый паттерн из `prompts.DANGEROUS_PATTERNS` — пара (эталон, опасные_варианты).
    Если в расшифровке встречается опасный вариант — возвращаем Issue с
    kind=wrong_word (фатальный).
    """
    from app.voice_check.prompts import DANGEROUS_PATTERNS
    issues: list[Issue] = []
    transcript_lower = asr_transcript.lower()
    for expected, dangerous_variants in DANGEROUS_PATTERNS:
        for variant in dangerous_variants:
            if variant.lower() in transcript_lower:
                # Эталон уже есть в тексте — Gemini мог не заметить,
                # но ASR поймал. Делаем фатальную wrong_word.
                issues.append(Issue(
                    kind="wrong_word",
                    word=expected,
                    heard=variant,
                    start=0.0,
                    end=0.0,
                    detail=f"ASR-проверка: в расшифровке «{variant}», "
                           f"ожидалось «{expected}»",
                    fix=f"заменить «{expected}» на фонетически простой синоним "
                        f"или добавить паузу между слогами",
                ))
                break  # один issue на эталонное слово
    return issues
