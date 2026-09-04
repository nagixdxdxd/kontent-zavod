"""Пересъём сцены диалога: настоящие люди заказчика в настоящей кальянной.

До этого и герои, и локация были выдуманы моделью. Заказчик прислал фотографии
владельца кальянной, продавца табака WTO и четыре снимка самого заведения —
теперь снимаем по ним.

Лицо держится ДВУМЯ упорами сразу: фотографией в ссылках и словесным описанием
в задании. Ссылок одних мало — на обратном ракурсе модель уже омолаживала героя
и сбривала ему бороду, пока описание не появилось в промте.

Логотип заведения из кадра убираем — прямая просьба заказчика и заодно
единственное исключение из правила «никаких запретов в промте»: без явного
запрета модель дорисовывает вывеску чужого бренда.

  docker exec kontent-zavod-worker-1 python -m scripts.recast_scene wide_a wide_b

Кадры кладутся в `assets/angles/` с суффиксом `_new` — старые не затираются,
пока заказчик не посмотрит.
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
LOCATION = ROOT / "assets" / "location"
PRODUCT = ROOT / "assets" / "product"

OWNER = (
    "a lean man of about forty-eight, olive Mediterranean complexion, dark hair combed back "
    "and clearly greying at the temples, thick dark eyebrows, deep-set brown eyes, a straight "
    "prominent nose, and a neatly trimmed salt-and-pepper beard — dark moustache, grey-white "
    "on the chin and cheeks. He wears a dark green shirt."
)
SELLER_A = (
    "a young man of about twenty-six, olive Mediterranean complexion, thick dark wavy hair "
    "with short faded sides, dark brown eyes, a strong straight nose, and a short full dark "
    "beard trimmed close along the jaw. He wears a dark tailored jacket over an open shirt, "
    "no tie."
)
SELLER_B = (
    "a man of about thirty-three, fair skin, light brown hair swept back off the forehead, "
    "grey-blue eyes, a defined jaw, and a full neatly trimmed auburn beard. He wears a dark "
    "tailored jacket over an open shirt, no tie."
)

# Комната словами — по четырём снимкам заведения. Логотип запрещаем явно.
ROOM = (
    "The room is taken from the interior reference photographs: a premium dark hookah lounge — "
    "black panelled walls with slim gold trim, dark ribbed wood, marble inserts, a large "
    "crystal chandelier overhead, warm amber wall sconces, a dark herringbone floor. Deep "
    "shadows and warm pools of light, faint hookah smoke in the air, a quiet expensive evening. "
    "There is NO signage, NO logo and NO lettering anywhere in the room — not on the walls, "
    "not on the screens, not on the furniture."
)
# Банка задаётся В САНТИМЕТРАХ: без этого модель раздувала её до бочки.
JAR = (
    "On the low table in front of them stands the real product from the product photograph: a "
    "small glass jar of tobacco with a gold bail clamp and a cream label, about 12 cm tall, no "
    "bigger than the tea glass beside it. Two glasses of black tea stand next to it. Nobody "
    "touches the jar."
)
# Оба сидят ЛИЦОМ В КАМЕРУ на одном диване. Это не вкусовщина: в профиль
# липсинк ломается — рта почти не видно, и модель открывает его невпопад. На
# первой съёмке 04.09 модель развернула героев друг к другу, и кадр под речь
# не годился.
STAGE = (
    "Both men sit side by side on the SAME brown tufted leather Chesterfield couch, shoulders "
    "square to the camera and faces turned toward the lens, their mouths fully visible to the "
    "camera. They glance at each other only with their eyes and never turn their heads into "
    "profile. Relaxed posture, easy natural gestures, unforced expressions. Cinematic "
    "photographic realism, natural skin texture, shallow depth of field."
)


def _wide(seller: str) -> str:
    return (
        "Wide two-shot of two men talking on a couch in a hookah lounge, cinematic 16:9. "
        f"THE MAN ON THE RIGHT is the lounge owner: {OWNER} "
        f"THE MAN ON THE LEFT is the tobacco brand representative: {SELLER_A if seller == 'a' else SELLER_B} "
        "Each man's face must match his own reference photographs exactly; do not blend the two "
        f"men. {ROOM} {JAR} {STAGE}"
    )


def _refs(seller: str) -> list[bytes]:
    names = [FACES / f"owner_{i}.jpg" for i in (1, 2, 3)]
    names.append(FACES / f"seller_{seller}_1.jpg")
    names += [LOCATION / "lounge_1.jpg", LOCATION / "lounge_4.jpg"]
    jar = PRODUCT / "jar20_real_side.jpg"
    if jar.exists():
        names.append(jar)
    return [p.read_bytes() for p in names]


SHOTS = {
    "wide_a": ("a", _wide("a")),
    "wide_b": ("b", _wide("b")),
}


async def _one(name: str) -> Path:
    seller, prompt = SHOTS[name]
    logger.info("recast: снимаю {}", name)
    data = await higgsfield_mcp.image(prompt, aspect="16:9", refs=_refs(seller))
    dest = ANGLES / f"{name}_new.png"
    dest.write_bytes(data)
    logger.info("recast: {} готов, {} КБ", dest.name, len(data) // 1024)
    return dest


async def main() -> None:
    for name in sys.argv[1:] or list(SHOTS):
        if name not in SHOTS:
            raise SystemExit(f"нет такого кадра: {name}; есть {', '.join(SHOTS)}")
        await _one(name)


if __name__ == "__main__":
    asyncio.run(main())
