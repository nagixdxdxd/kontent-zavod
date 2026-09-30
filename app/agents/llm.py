from __future__ import annotations

import asyncio
import base64
import re
from typing import Sequence

from loguru import logger
from openai import AsyncOpenAI

from app.config import settings

_client = AsyncOpenAI(
    api_key=settings.openrouter_api_key,
    base_url=settings.openrouter_base_url,
    default_headers={
        "HTTP-Referer": settings.openrouter_referer,
        "X-Title": settings.openrouter_title,
    },
)

_MAX_RETRIES = 3

# Сколько запросов с картинками держим в воздухе одновременно. У счёта
# OpenRouter есть in-flight-бюджет: замер 28.09 пустил 12 параллельных проверок
# (2 кандидата × 6 проверок) и получил `402 in_flight_budget_exhausted` — при
# годных кадрах. Для ворот это худший вид отказа: проверка не состоялась, а
# кадр из-за неё заблокирован. Лимит дешевле, чем повторы.
_IMAGES = asyncio.Semaphore(max(1, settings.vlm_max_parallel))

# Потолок ожидания по просьбе сервера. Сервер в 402/429 присылает
# `Retry-After` (в замере — 120 с), а повтор спал 1 и 2 секунды, то есть все
# три попытки укладывались в три секунды и били в ту же стену.
_RETRY_AFTER_CAP = 120.0


# Отказы, которые повтором не лечатся: они про остаток на счету, а не про
# темп. Замер 29.09 при пустом счёте: `Prompt tokens limit exceeded: 2028 >
# 1694 (limit_source: openrouter_credits)` и «This request's maximum cost
# exceeds your available credits» повторялись трижды с паузой 120 с по
# `Retry-After` — кадр 3 занял 564 с вместо 94 и всё равно упал. Ждать здесь
# нечего: нужно пополнить счёт, и об этом надо сказать сразу.
_NO_CREDITS = (
    "available credits",
    "prompt tokens limit exceeded",
    "openrouter_credits",
)


def _is_out_of_credits(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(marker in text for marker in _NO_CREDITS)


def _retry_after(exc: Exception) -> float | None:
    """Сколько сервер просит подождать, в секундах. None — не просил."""
    resp = getattr(exc, "response", None)
    headers = getattr(resp, "headers", None)
    raw = None
    if headers is not None:
        try:
            raw = headers.get("retry-after") or headers.get("Retry-After")
        except Exception:  # noqa: BLE001 — заголовки бывают чем угодно
            raw = None
    if raw is None:
        # Тело ошибки OpenRouter несёт заголовки внутри metadata, и до самого
        # `response` они не доходят — берём из текста.
        match = re.search(r"'Retry-After':\s*'?(\d+)'?", str(exc))
        raw = match.group(1) if match else None
    if raw is None:
        return None
    try:
        return min(float(raw), _RETRY_AFTER_CAP)
    except (TypeError, ValueError):
        return None


def build_extra_body(user_extra_body: dict | None = None) -> dict | None:
    extra = dict(user_extra_body or {})
    # OpenRouter: отключаем скрытое «размышление» (thinking/reasoning), так как
    # в моделях вроде Claude 3.7 / Sonnet оно съедает весь бюджет max_tokens,
    # не оставляя токенов на сам ответ (результат: finish_reason='length' и content=None).
    if "openrouter.ai" in settings.openrouter_base_url and "reasoning" not in extra:
        extra["reasoning"] = {"effort": "none"}
    return extra or None


async def complete(
    prompt: str,
    *,
    max_tokens: int,
    model: str | None = None,
    extra_body: dict | None = None,
    retries: int = _MAX_RETRIES,
) -> str:
    chosen_model = model or settings.openrouter_model
    curr_max_tokens = max_tokens
    last_err: Exception | None = None

    for attempt in range(1, retries + 1):
        try:
            req_extra = build_extra_body(extra_body)
            kwargs: dict = {
                "model": chosen_model,
                "max_tokens": curr_max_tokens,
                "messages": [{"role": "user", "content": prompt}],
            }
            if req_extra:
                kwargs["extra_body"] = req_extra

            resp = await _client.chat.completions.create(**kwargs)

            if not resp.choices:
                error = getattr(resp, "error", None) or {}
                msg = error.get("message") if isinstance(error, dict) else str(error)
                raise RuntimeError(f"модель не ответила: {msg or resp}")

            choice = resp.choices[0]
            content = (choice.message.content or "").strip()

            if not content:
                finish_reason = getattr(choice, "finish_reason", None)
                if finish_reason == "length" and attempt < retries:
                    curr_max_tokens = min(curr_max_tokens * 2, 16384)
                    logger.warning(
                        "llm.complete: пустой ответ из-за finish_reason=length (попытка {}/{}), "
                        "увеличиваю max_tokens до {}",
                        attempt, retries, curr_max_tokens,
                    )
                    await asyncio.sleep(0.5 * attempt)
                    continue

                raise ValueError(
                    f"empty LLM response (finish_reason={finish_reason}, model={chosen_model})"
                )

            return content

        except Exception as exc:
            last_err = exc
            if attempt < retries:
                logger.warning(
                    "llm.complete: ошибка LLM (попытка {}/{}): {} — повтор через {:.1f}с",
                    attempt, retries, exc, 1.0 * attempt,
                )
                await asyncio.sleep(1.0 * attempt)

    if last_err is not None:
        raise last_err
    raise RuntimeError("llm.complete failed without exception")


async def complete_with_images(
    prompt: str,
    images: Sequence[bytes],
    *,
    max_tokens: int,
    model: str | None = None,
    image_mime: str = "image/jpeg",
    extra_body: dict | None = None,
    retries: int = _MAX_RETRIES,
) -> str:
    """Multimodal completion: text prompt + N inline images.

    Images are sent as base64 data URLs via the OpenAI-compatible
    ``image_url`` content blocks (supported by OpenRouter for vision models
    such as anthropic/claude-sonnet-4.5).
    """
    chosen_model = model or settings.openrouter_model
    content: list[dict] = [{"type": "text", "text": prompt}]
    for img in images:
        b64 = base64.b64encode(img).decode("ascii")
        content.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:{image_mime};base64,{b64}"},
            }
        )

    curr_max_tokens = max_tokens
    last_err: Exception | None = None

    for attempt in range(1, retries + 1):
        try:
            req_extra = build_extra_body(extra_body)
            kwargs: dict = {
                "model": chosen_model,
                "max_tokens": curr_max_tokens,
                "messages": [{"role": "user", "content": content}],
            }
            if req_extra:
                kwargs["extra_body"] = req_extra

            async with _IMAGES:
                resp = await _client.chat.completions.create(**kwargs)

            if not resp.choices:
                error = getattr(resp, "error", None) or {}
                msg = error.get("message") if isinstance(error, dict) else str(error)
                raise RuntimeError(f"модель не ответила: {msg or resp}")

            choice = resp.choices[0]
            resp_content = (choice.message.content or "").strip()

            if not resp_content:
                finish_reason = getattr(choice, "finish_reason", None)
                if finish_reason == "length" and attempt < retries:
                    curr_max_tokens = min(curr_max_tokens * 2, 16384)
                    logger.warning(
                        "llm.complete_with_images: пустой ответ из-за finish_reason=length (попытка {}/{}), "
                        "увеличиваю max_tokens до {}",
                        attempt, retries, curr_max_tokens,
                    )
                    await asyncio.sleep(0.5 * attempt)
                    continue

                raise ValueError(
                    f"empty LLM response (finish_reason={finish_reason}, model={chosen_model})"
                )

            return resp_content

        except Exception as exc:
            last_err = exc
            if _is_out_of_credits(exc):
                logger.error(
                    "llm.complete_with_images: на счету OpenRouter нет денег "
                    "({}) — повторы не помогут, пополните счёт", str(exc)[:200],
                )
                raise
            if attempt < retries:
                # Если сервер сказал, когда возвращаться, — слушаем его, а не
                # свою лестницу 1-2-3 секунды.
                delay = _retry_after(exc) or 1.0 * attempt
                logger.warning(
                    "llm.complete_with_images: ошибка LLM (попытка {}/{}): {} — повтор через {:.1f}с",
                    attempt, retries, exc, delay,
                )
                await asyncio.sleep(delay)

    if last_err is not None:
        raise last_err
    raise RuntimeError("llm.complete_with_images failed without exception")

