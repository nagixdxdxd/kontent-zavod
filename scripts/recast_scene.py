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
# Банка описана по съёмке 30.06: приземистая, золотая печать НА КРЫШКЕ,
# чёрно-золотая этикетка. Размер держим сравнением со стаканом — в сантиметрах
# модель считает плохо, а «крупно на переднем плане» раздувало её до бочки.
JAR = (
    "On the low table in front of them stands the real product from the product photographs: a "
    "small SQUAT glass jar of tobacco, wider than it is tall, no bigger than the tea glass "
    "beside it. A gold wire bail clamp holds its clear glass lid; on top of the lid sits a "
    "round gold medallion with a black ring reading WORLD TOBACCO ORIGINAL in gold and EXTRACT "
    "in red; its body wears a black label with ornate gold borders and gold serif capitals. "
    "Dark moist tobacco shows through the glass. Two glasses of black tea stand next to it. "
    "Nobody touches the jar."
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
    # Печать на крышке видна только на макро-кадре: на виде сбоку она лежит
    # плашмя и в ссылку не попадает — из-за этого банка в ролике выходила без
    # печати, и заказчик 05.09 сказал, что она «вообще не изменилась».
    for jar in (PRODUCT / "aa_wto_jar_lid_medallion.jpg", PRODUCT / "ac_wto_jar_side.jpg"):
        if jar.exists():
            names.append(jar)
    return [p.read_bytes() for p in names]


SHOTS = {
    "wide_a": ("a", _wide("a")),
    "wide_b": ("b", _wide("b")),
}

# Мастер-кадр, от которого пляшут остальные ракурсы. Заказчик выбрал вариант А
# (04.09): продавец — молодой с первой фотографии. Это уже боевой общий план —
# пересъём любого ракурса обязан попадать именно в него.
MASTER = ANGLES / "wide_jar.png"
SELLER = SELLER_A

_SAME = (
    "Same two men, same clothes, same couch, same room, same lamps and same warm lighting as "
    "in the first reference image — only the camera moves. Each man's face must match his own "
    "reference photographs exactly; do not blend the two men. "
)

# Ракурсы монтажа. Каждый снимается ОТ МАСТЕР-КАДРА: так зал и герои остаются
# теми же, а меняется только точка съёмки — без этого каждый рез читался бы
# джамп-катом.
ANGLE_SHOTS: dict[str, tuple[str, list[Path]]] = {
    "ots_left_fix": (
        "Over-the-shoulder shot in a dark premium hookah lounge. The lounge owner sits across "
        f"the low table facing the camera and speaks: {OWNER} The younger man's shoulder and "
        "the back of his head are large and out of focus in the foreground on the left. "
        + _SAME + JAR + " Cinematic photographic realism, natural skin texture, shallow depth "
        "of field. NO signage, NO logo, NO lettering anywhere in frame.",
        [MASTER, FACES / "owner_1.jpg", FACES / "owner_2.jpg", FACES / "seller_a_1.jpg"],
    ),
    "ots_right_fix": (
        "Over-the-shoulder shot in a dark premium hookah lounge. The young tobacco brand "
        f"representative sits across the low table facing the camera and speaks: {SELLER} "
        "The OLDER man's shoulder and the back of his head are large and out of focus in the "
        "foreground on the right — his dark hair greying at the temples is recognisable from "
        "behind. " + _SAME + JAR + " Cinematic photographic realism, natural skin texture, "
        "shallow depth of field. NO signage, NO logo, NO lettering anywhere in frame.",
        [MASTER, FACES / "seller_a_1.jpg", FACES / "owner_1.jpg", FACES / "owner_3.jpg"],
    ),
    "react_owner": (
        "Medium close-up of the lounge owner listening in silence, his lips closed, his gaze on "
        f"his companion off camera, unhurried breathing and small nods: {OWNER} " + _SAME
        + "Cinematic photographic realism, natural skin texture, shallow depth of field. NO "
        "signage, NO logo, NO lettering anywhere in frame.",
        [MASTER, FACES / "owner_1.jpg", FACES / "owner_2.jpg", FACES / "owner_3.jpg"],
    ),
    "react_manager": (
        "Medium close-up of the young tobacco brand representative listening in silence, his "
        "lips closed, his gaze on his companion off camera, a slight attentive nod: "
        f"{SELLER} " + _SAME + "Cinematic photographic realism, natural skin texture, shallow "
        "depth of field. NO signage, NO logo, NO lettering anywhere in frame.",
        [MASTER, FACES / "seller_a_1.jpg"],
    ),
    # Запасной мастер-кадр длинного плана (`assets/dialog_wide.png`). Здесь
    # герои развёрнуты В КАМЕРУ сильнее, чем на монтажном общем плане: по этому
    # кадру отмеряются рамки ртов, а в профиль рта не видно и разметка врёт.
    "wide_front": (
        "Wide two-shot in a dark premium hookah lounge: two men sit side by side on the same "
        "brown tufted leather Chesterfield couch, both turned THREE-QUARTERS TOWARD THE CAMERA "
        "with their faces and mouths fully visible to the lens; they glance at each other only "
        f"with their eyes and never turn into profile. On the right, the lounge owner: {OWNER} "
        f"On the left, the young tobacco brand representative: {SELLER} " + _SAME + JAR
        + " Locked-off tripod, static camera, cinematic photographic realism, natural skin "
        "texture. NO signage, NO logo, NO lettering anywhere in frame.",
        [MASTER, FACES / "owner_1.jpg", FACES / "owner_2.jpg", FACES / "seller_a_1.jpg"],
    ),
    # Планы-детали — единственное место, где банку видно вплотную, поэтому здесь
    # она описана до печати на крышке. Ссылки идут макро-съёмкой 30.06.
    "jar_insert": (
        "Close-up insert of the low table in the same dark premium hookah lounge: the real "
        "product from the product photographs stands on the wooden table beside a glass of "
        "black tea — a small SQUAT glass jar of tobacco, wider than it is tall, no bigger than "
        "the tea glass. A gold wire bail clamp holds its clear glass lid, and ON TOP OF THE LID "
        "sits a round gold medallion: a scalloped gold rim, a black ring reading WORLD TOBACCO "
        "ORIGINAL in gold serif capitals with EXTRACT in RED, a small crest in the centre. Its "
        "body wears a BLACK label with ornate gold borders reading CIGAR TOBACCO above, MEXICO "
        "large in the middle, HOOKAHCIGAR below. Warm lamplight catches the gold. No hands, no "
        "faces. Shallow depth of field, cinematic photographic realism. NO signage and NO "
        "lettering anywhere in frame except the jar's own label.",
        [PRODUCT / "aa_wto_jar_lid_medallion.jpg", PRODUCT / "unused" / "ab_wto_jar_top.jpg",
         PRODUCT / "ac_wto_jar_side.jpg", MASTER, LOCATION / "lounge_1.jpg"],
    ),
    "jar_open": (
        "Close-up insert: a man's hands lift the clear glass lid — the one with the round gold "
        "WORLD TOBACCO ORIGINAL medallion on it — off the small squat tobacco jar on the wooden "
        "table in the same dark premium hookah lounge, dark moist tobacco visible inside, the "
        "gold bail clamp swung open, the black-and-gold label facing the camera. Only hands in "
        "frame, no faces. Shallow depth of field, cinematic photographic realism. NO signage "
        "and NO lettering anywhere in frame except the jar's own label.",
        [PRODUCT / "aa_wto_jar_lid_medallion.jpg", PRODUCT / "unused" / "ad_wto_jar_hands.jpg",
         PRODUCT / "ac_wto_jar_side.jpg", MASTER],
    ),
}


# Второй вариант того же ракурса. Возврат на ракурс с ТОГО ЖЕ исходника даёт ту
# же картинку — на ролике задачи 53 разница кадров между заходами была 0.03 из
# единицы, и заказчик увидел зацикленную гифку. Вариант снимается чуть с другой
# точки, монтаж чередует его с основным.
_VARIANT = (
    " The camera stands a little further to the side and slightly lower than in the reference "
    "frame, so the background falls differently behind him — but it is the same room, the same "
    "couch, the same men and the same light."
)


async def _one(name: str) -> Path:
    base = name[:-3] if name.endswith("_v2") else name
    if base in SHOTS:
        seller, prompt = SHOTS[base]
        refs = _refs(seller)
    else:
        prompt, paths = ANGLE_SHOTS[base]
        refs = [p.read_bytes() for p in paths]
    if name.endswith("_v2"):
        prompt += _VARIANT
    logger.info("recast: снимаю {}", name)
    data = await higgsfield_mcp.image(prompt, aspect="16:9", refs=refs)
    dest = ANGLES / f"{name}_new.png"
    dest.write_bytes(data)
    logger.info("recast: {} готов, {} КБ", dest.name, len(data) // 1024)
    return dest


async def main() -> None:
    known = {**SHOTS, **ANGLE_SHOTS}
    for name in sys.argv[1:] or list(ANGLE_SHOTS):
        base = name[:-3] if name.endswith("_v2") else name
        if base not in known:
            raise SystemExit(f"нет такого кадра: {name}; есть {', '.join(known)}")
        await _one(name)


if __name__ == "__main__":
    asyncio.run(main())
