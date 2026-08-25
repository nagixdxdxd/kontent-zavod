"""Три сцены на исправленном коде — проверка липсинка и палитры за малые деньги.

Озвучку берём готовую, из ролика задачи 27: она уже оплачена, а проверяем мы
не голос, а две правки — дорожку, добитую тишиной до длины клипа (иначе модель
растягивает произношение на весь клип, и губы отстают от слов), и выравнивание
палитры по первой сцене.

    python -m scripts.speech_test [сколько сцен] [имя папки пробы]
"""
from __future__ import annotations

import asyncio
import shutil
import sys
from pathlib import Path

from loguru import logger

from app.agents.dialog import Turn
from app.config import settings
from app.montage.ffmpeg import probe, run_checked
from app.pipelines.dialog import (
    MASTER,
    WORK_ROOT,
    _assemble,
    _base_clip,
    _compose,
    _fit_audio_to_clip,
    _seed,
)

SOURCE = WORK_ROOT / "dialog_27"
WHO = ["owner", "manager", "owner", "manager", "owner", "manager", "owner", "manager"]
MOOD = "calm and matter-of-fact"


async def main(count: int, folder: str = "speech_test") -> None:
    work = WORK_ROOT / folder
    work.mkdir(parents=True, exist_ok=True)

    turns, voices = [], []
    for i in range(count):
        wav = work / f"voice_{i:02d}.wav"
        if not wav.exists():
            shutil.copy(SOURCE / f"voice_{i:02d}.wav", wav)
        turns.append(Turn(idx=i, who=WHO[i], text="", mood=MOOD))
        voices.append((wav, (await probe(wav)).duration_sec))

    start = work / "start_00.png"
    await run_checked("ffmpeg", "-y", "-v", "error", "-i", str(MASTER),
                      "-frames:v", "1", str(start))

    scenes, tracks = [], []
    for turn, (wav, secs) in zip(turns, voices, strict=True):
        logger.info("проба: сцена {} — {} с, говорит {}", turn.idx, round(secs, 2), turn.who)
        seg = await _base_clip(turn, start, secs, work, voice=wav)
        # Ровно как в конвейере: дорожка подтягивается под фактическую длину
        # клипа, иначе губы отстают от слов.
        tracks.append(await _fit_audio_to_clip(wav, seg, work, turn.idx))
        if settings.dialog_chain_scenes:
            raw = work / f"base_{turn.idx:02d}.mp4"
            start = await _seed(raw if raw.exists() else seg,
                                work / f"start_{turn.idx + 1:02d}.png")
        scenes.append(await _compose(seg, [], work, turn.idx))

    data = await _assemble(scenes, tracks, work)
    dest = Path("test_output") / f"{folder}.mp4"
    dest.write_bytes(data)
    print("готово:", dest, len(data), "байт")


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 3,
                     sys.argv[2] if len(sys.argv) > 2 else "speech_test"))
