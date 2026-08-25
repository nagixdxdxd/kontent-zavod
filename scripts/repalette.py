"""Пересобрать готовые сцены новым выравниванием палитры — без генерации.

Правку палитры и резкости можно проверять на уже снятых сценах: модель не
нужна, кредиты не тратятся. Звук берём из старой сборки, чтобы сравнивать
ролик с роликом.

    python -m scripts.repalette test_output/scenes27 старый.mp4 новый.mp4
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from app.montage.ffmpeg import run_checked
from app.pipelines.dialog import _to_one_palette


async def main(folder: str, old: str, dest: str) -> None:
    work = Path(folder)
    scenes = sorted(work.glob("scene_0*.mp4"))
    fixed = await _to_one_palette(scenes, work)

    lst = work / "_new.txt"
    lst.write_text("".join(f"file '{p.resolve()}'\n" for p in fixed))
    silent = work / "_silent.mp4"
    await run_checked("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0",
                      "-i", str(lst), "-c:v", "libx264", "-crf", "16",
                      "-pix_fmt", "yuv420p", "-an", str(silent))
    await run_checked("ffmpeg", "-y", "-v", "error", "-i", str(silent), "-i", old,
                      "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac",
                      "-shortest", dest)
    print("готово:", dest)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2], sys.argv[3]))
