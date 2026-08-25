from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

_PROMPTS_DIR = Path(__file__).parent / "prompts"
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def load_prompt(name: str) -> str:
    """Read a prompt template by short name (without .md) as utf-8."""
    return (_PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8")


def parse_llm_json(raw: str) -> Any:
    """Best-effort extract JSON from an LLM reply.

    Handles ```json fences, bare ``` fences, leading/trailing prose,
    and falls back to slicing between the first '{'/'[' and matching last
    '}'/']'. Raises ValueError with the original payload on total failure.
    """
    if raw is None:
        raise ValueError("empty LLM response")
    text = raw.strip()
    if not text:
        raise ValueError("empty LLM response")

    fence = _FENCE_RE.search(text)
    if fence:
        candidate = fence.group(1).strip()
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            text = candidate

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        start = text.find(open_ch)
        end = text.rfind(close_ch)
        if start != -1 and end != -1 and end > start:
            try:
                return json.loads(text[start : end + 1])
            except json.JSONDecodeError:
                continue

    truncated = text.count("```") % 2 == 1
    raise ValueError(
        "could not parse JSON from LLM response "
        f"(len={len(raw)}, looks_truncated_fence={truncated}): "
        f"head={raw[:120]!r} tail={raw[-120:]!r}"
    )
