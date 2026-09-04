"""Перебивки монтажа под новых героев и новый зал.

Реакции и планы-детали снимаются ОДИН раз и переиспользуются во всех уроках:
липсинк им не нужен, герои и локация те же. Поэтому при смене лиц или зала их
надо переснять — иначе в ролике половина планов из старой выдуманной кальянной.

Берём по десять секунд, а не по пять, как было. Монтаж режет перебивку каждый
раз с нового места, и на пятисекундном исходнике места кончались за два реза —
дальше шёл повтор. Заказчик такой повтор уже ловил на «Презентации».

  docker exec kontent-zavod-worker-1 python -m scripts.recast_broll [имя ...]
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from loguru import logger

from app.integrations import higgsfield_mcp

ROOT = Path(__file__).resolve().parents[1]
ANGLES = ROOT / "assets" / "angles"
BROLL = ROOT / "assets" / "broll"

SECONDS = 10

_STILL = "Locked-off tripod, static camera, one continuous shot, documentary realism."

CLIPS: dict[str, tuple[str, str]] = {
    "react_owner": (
        "react_owner",
        "The older man LISTENS IN SILENCE: his lips stay CLOSED, he does not say a word, but "
        "he is alive — unhurried breathing, natural blinks, a small nod, a brief raise of the "
        "eyebrows, his gaze drifting between his companion and the table. " + _STILL,
    ),
    "react_manager": (
        "react_manager",
        "The young man LISTENS IN SILENCE: his lips stay CLOSED, he does not say a word, but "
        "he is alive — unhurried breathing, natural blinks, an attentive nod, his gaze on his "
        "companion. " + _STILL,
    ),
    "insert_jar": (
        "jar_insert",
        "The jar stands still on the table; nobody touches it. Faint hookah smoke drifts "
        "across the frame and the warm lamplight shifts slowly on the glass. " + _STILL,
    ),
    "insert_open": (
        "jar_open",
        "The hands unhook the clamp, lift the glass lid off the jar and set it down beside it, "
        "unhurried. " + _STILL,
    ),
}


async def _one(name: str) -> Path:
    still, prompt = CLIPS[name]
    dest = BROLL / f"{name}_new.mp4"
    # Уже снятое не переснимаем: прогон рвётся на сетевых ошибках провайдера, а
    # каждый клип — это деньги. 04.09 связь отвалилась после первой перебивки.
    if dest.exists():
        logger.info("broll: {} уже снят, пропускаю", dest.name)
        return dest
    src = ANGLES / f"{still}_new.png"
    if not src.exists():
        raise SystemExit(f"нет кадра {src.name} — сперва scripts.recast_scene")
    logger.info("broll: оживляю {} ({}с)", name, SECONDS)
    data = await higgsfield_mcp.animate(src.read_bytes(), prompt, duration=SECONDS)
    dest.write_bytes(data)
    logger.info("broll: {} готов, {} МБ", dest.name, len(data) // 1024 // 1024)
    return dest


async def main() -> None:
    for name in sys.argv[1:] or list(CLIPS):
        if name not in CLIPS:
            raise SystemExit(f"нет такой перебивки: {name}; есть {', '.join(CLIPS)}")
        await _one(name)


if __name__ == "__main__":
    asyncio.run(main())
