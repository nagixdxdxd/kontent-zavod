from __future__ import annotations

import base64
from typing import Sequence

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


async def complete(prompt: str, *, max_tokens: int, model: str | None = None) -> str:
    resp = await _client.chat.completions.create(
        model=model or settings.openrouter_model,
        max_tokens=max_tokens,
        messages=[{"role": "user", "content": prompt}],
    )
    # OpenRouter кладёт отказ в поле `error`, а `choices` оставляет пустым: без
    # этой проверки наружу летел «'NoneType' object is not subscriptable», по
    # которому не понять, что произошло (см. complete_with_images ниже).
    if not resp.choices:
        error = getattr(resp, "error", None) or {}
        raise RuntimeError(f"модель не ответила: {error.get('message') or resp}")
    return (resp.choices[0].message.content or "").strip()


async def complete_with_images(
    prompt: str,
    images: Sequence[bytes],
    *,
    max_tokens: int,
    model: str | None = None,
    image_mime: str = "image/jpeg",
) -> str:
    """Multimodal completion: text prompt + N inline images.

    Images are sent as base64 data URLs via the OpenAI-compatible
    ``image_url`` content blocks (supported by OpenRouter for vision models
    such as anthropic/claude-sonnet-4.5).
    """
    content: list[dict] = [{"type": "text", "text": prompt}]
    for img in images:
        b64 = base64.b64encode(img).decode("ascii")
        content.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:{image_mime};base64,{b64}"},
            }
        )
    resp = await _client.chat.completions.create(
        model=model or settings.openrouter_model,
        max_tokens=max_tokens,
        messages=[{"role": "user", "content": content}],
    )
    # OpenRouter кладёт отказ в поле `error`, а `choices` оставляет пустым: без
    # этой проверки наружу летело «'NoneType' object is not subscriptable», по
    # которому не понять, что вложение просто больше десяти мегабайт.
    if not resp.choices:
        error = getattr(resp, "error", None) or {}
        raise RuntimeError(f"модель не ответила: {error.get('message') or resp}")
    return (resp.choices[0].message.content or "").strip()
