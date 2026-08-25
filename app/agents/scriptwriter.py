from __future__ import annotations

from loguru import logger

from app.agents._utils import load_prompt
from app.agents.llm import complete
from app.config import settings

_PROMPT_TEMPLATE = load_prompt("scriptwriter")


async def write_script(brief: str, product_context: str = "") -> str:
    prompt = _PROMPT_TEMPLATE.replace("{brief}", brief).replace("{product_context}", product_context)
    logger.info("scriptwriter: generating script for brief={!r}", brief[:80])
    script = await complete(prompt, max_tokens=4096,
                            model=settings.scriptwriter_model or None)
    logger.info("scriptwriter: done, {} chars", len(script))
    return script
