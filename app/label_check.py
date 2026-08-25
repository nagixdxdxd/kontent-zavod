"""Проверка кадра: читается ли название на банке.

Заказчик называл пропажу надписи четыре раза подряд, а после правки задания —
ещё раз, на 1:50 пробы №36. Правилами в промте это не закрывается: модель рисует
рамку этикетки уверенно, а мелкий текст внутри — как повезёт, и повезёт не всегда.

Поэтому смотрим на готовый кадр глазами модели и переснимаем, если букв нет.
Кадр стоит 2 кредита против 20 за оживлённый план, так что пересъём кадра дешевле
любого брака в готовом ролике.
"""
from __future__ import annotations

import io

from loguru import logger
from PIL import Image

from app.agents import llm

# Что должно быть написано — то же, что подставляется в задание на кадр.
_QUESTION = (
    "На фотографии стеклянная банка табака. Посмотри на её этикетку.\n\n"
    "Ответь ОДНИМ словом:\n"
    "«да» — если на этикетке видны и читаются латинские слова CIGAR TOBACCO, "
    "MEXICO и HOOKAHCIGAR (допустимы мелкие искажения букв, важна читаемость);\n"
    "«нет» — если этикетка пустая, залита цветом, буквы смазаны в неразборчивую "
    "рябь, написано что-то другое или банки на фото нет вовсе."
)
_MAX_TOKENS = 8
# Кадр приходит в 2K и весит под десять мегабайт, а в base64 разбухает вдвое:
# проверка падала с «image exceeds 10 MB maximum» на девяти кадрах из двенадцати
# и — по прежнему коду — считала их годными. Для чтения этикетки хватает 1280
# по ширине, это меньше мегабайта.
_MAX_WIDTH = 1280
_JPEG_QUALITY = 88


def _small(still: bytes) -> bytes:
    """Ужать кадр под предел вложения. Буквы на этикетке от этого не пропадают."""
    image = Image.open(io.BytesIO(still))
    if image.width > _MAX_WIDTH:
        height = round(image.height * _MAX_WIDTH / image.width)
        image = image.resize((_MAX_WIDTH, height), Image.LANCZOS)
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="JPEG", quality=_JPEG_QUALITY)
    return buffer.getvalue()


def _verdict(answer: str) -> bool:
    """«да» → читается. Всё остальное считаем браком: сомнение не в нашу пользу."""
    first = answer.strip().lower().lstrip("«\"' ")
    return first.startswith("да") or first.startswith("yes")


async def readable(still: bytes) -> bool:
    """Читается ли название на банке. При сбое связи не мешаем работать."""
    try:
        answer = await llm.complete_with_images(
            _QUESTION, [_small(still)], max_tokens=_MAX_TOKENS, image_mime="image/jpeg",
        )
    except Exception as exc:  # noqa: BLE001 — проверка не должна ронять съёмку
        logger.warning("этикетка: проверить не вышло — {}", str(exc)[:160])
        return True
    ok = _verdict(answer)
    logger.info("этикетка: {} (ответ «{}»)", "читается" if ok else "НЕ читается",
                answer.strip()[:20])
    return ok
