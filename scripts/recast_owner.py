"""Пересъём ракурсов диалога под настоящее лицо владельца.

Заказчик прислал три фотографии владельца кальянной и попросил, чтобы в
роликах говорил он. Раньше владельца выдумывала модель, и на каждом ракурсе
получался немного другой человек.

Лицо держится ДВУМЯ упорами сразу: фотографиями в ссылках и словесным
описанием в задании. Ссылок одних мало — на обратном ракурсе модель уже
омолаживала героя и сбривала ему бороду, пока описание не появилось в промте.

  docker exec kontent-zavod-worker-1 python -m scripts.recast_owner [ракурс ...]

Готовые кадры кладутся рядом с исходными, с суффиксом `_new` — старые не
затираются, пока заказчик не посмотрит.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from loguru import logger

from app.integrations import higgsfield_mcp

ROOT = Path(__file__).resolve().parents[1]
ANGLES = ROOT / "assets" / "angles"
FACES = ROOT / "assets" / "faces"

# Лицо владельца словами. Снято с трёх присланных фотографий: это тот же упор,
# что и ссылки, и без него обратный ракурс уезжает в другого человека.
FACE = (
    "His face must match the reference photographs exactly: a lean man of about forty-eight, "
    "olive Mediterranean complexion, dark hair combed back and clearly greying at the temples, "
    "thick dark eyebrows, deep-set brown eyes, a straight prominent nose, and a neatly trimmed "
    "salt-and-pepper beard — dark moustache, grey-white on the chin and cheeks. He is slim, "
    "not heavy."
)
KEEP = (
    "Keep EVERYTHING else in the frame exactly as it is in the last reference image: the same "
    "hookah lounge, the same couch, the same table with the glass jar of tobacco and the two "
    "tea glasses, the same lamps and warm lighting, the same guests in the background, the same "
    "framing and camera position, the same clothes, the same pose. Only the older man's face "
    "and build change. Photographic realism, natural skin texture."
)

SHOTS: dict[str, str] = {
    "wide_jar": (
        "Wide two-shot of two men on a couch in a dim hookah lounge. REPLACE the older man on "
        "the right with the man from the reference photographs. " + FACE + " " + KEEP
    ),
    "ots_left_fix": (
        "Over-the-shoulder shot: the older man sits facing the camera across the table, the "
        "younger man's shoulder and the back of his head are large and out of focus in the "
        "foreground. REPLACE the older man with the man from the reference photographs. "
        + FACE + " " + KEEP
    ),
    "ots_right_fix": (
        "Over-the-shoulder shot: the younger man in the grey t-shirt sits facing the camera, "
        "and the OLDER man's shoulder and the back of his head are large and out of focus in "
        "the foreground. REPLACE that foreground shoulder and head with the man from the "
        "reference photographs — his dark hair greying at the temples must be recognisable from "
        "behind. " + FACE + " " + KEEP
    ),
    "react_owner": (
        "Close-up of the older man listening in silence, his lips closed, his gaze on his "
        "companion. REPLACE him with the man from the reference photographs. " + FACE + " "
        + KEEP
    ),
}


async def _one(name: str) -> Path:
    refs = [(FACES / f"owner_{i}.jpg").read_bytes() for i in (1, 2, 3)]
    # Исходный ракурс идёт ПОСЛЕДНЕЙ ссылкой — на неё же указывает `KEEP`,
    # чтобы модель понимала, что именно нужно сохранить без изменений.
    refs.append((ANGLES / f"{name}.png").read_bytes())
    logger.info("recast: снимаю {}", name)
    data = await higgsfield_mcp.image(SHOTS[name], aspect="16:9", refs=refs)
    dest = ANGLES / f"{name}_new.png"
    dest.write_bytes(data)
    logger.info("recast: {} готов, {} КБ", dest.name, len(data) // 1024)
    return dest


async def main() -> None:
    names = sys.argv[1:] or list(SHOTS)
    for name in names:
        if name not in SHOTS:
            raise SystemExit(f"нет такого ракурса: {name}; есть {', '.join(SHOTS)}")
        await _one(name)


if __name__ == "__main__":
    asyncio.run(main())
