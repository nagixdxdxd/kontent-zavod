"""Пробные кадры продукта — проверить размер банки и забивку, не снимая ролик.

Кадр стоит 2 кредита против 20 за план с оживлением, поэтому правила масштаба
проверяем здесь: заказчик сказал «банка большая показывается, на самом деле у
нас меньше» и «он просто её в стакан куда-то вбивает».

Кадры собираются ТЕМ ЖЕ путём, что в конвейере: то же дополнение про масштаб,
те же фотографии продукции.

    python -m scripts.product_frames [папка]
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from loguru import logger

from app.integrations import media
from app.pipelines.story import _SCALE, product_refs

# Первые два кадра — про размер, третий — про забивку. Формулировки такие же,
# какие пишет сценарист в поле `image`.
SHOTS: dict[str, str] = {
    "1_banka_v_ruke": (
        "A hand holds a small round tobacco tin with a gold seal lid over a dark "
        "wooden table in a premium hookah lounge, warm low light, shallow depth of field"
    ),
    "2_banka_i_stakan": (
        "A small round tobacco tin with a gold seal lid stands on a dark wooden table "
        "next to a tall glass of black tea, hookah lounge at dusk, warm lamp light"
    ),
    "3_zabivka": (
        "Close-up: fingers lay a small pinch of dark tobacco loosely into a dark ceramic "
        "hookah bowl with a gold foot, the tin open beside it, warm side light"
    ),
}


async def one(name: str, prompt: str, folder: Path) -> None:
    dest = folder / f"{name}.png"
    data = await media.image(f"{prompt} {_SCALE}", aspect="16:9", refs=await product_refs())
    dest.write_bytes(data)
    logger.info("{}: {:.0f} КБ", name, len(data) / 1024)


async def main(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, prompt in SHOTS.items():
        await one(name, prompt, folder)
    print("готово:", folder)


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1] if len(sys.argv) > 1 else "test_output/product_frames")))
