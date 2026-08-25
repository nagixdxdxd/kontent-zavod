"""Диалог «Почему так дорого» одиночными планами: говорит один — он и в кадре.

Каждая реплика — ОДНО обращение к omni-human: портрет героя + его голос.
Ни склейки, ни цепочки:
  * склейка двух прогонов двоила голову (позы в независимых генерациях расходятся);
  * цепочка накачивала артефакты — резкость росла 329 → 1420 при 217 у исходника.
Здесь каждая реплика рождается из одного и того же портрета, поэтому резкость
постоянна, а синхрон возникает по построению — видео делается из звука.

    python -m scripts.objection_solo run
    python -m scripts.objection_solo assemble
"""
from __future__ import annotations

import asyncio
import subprocess
import sys
import wave
from pathlib import Path

import httpx
import numpy as np

from scripts.objection_bench import ROOT, dur, fetch, predict, sh, upload
from scripts.objection_live import TURNS

OUT = ROOT / "test_output" / "objection_solo"
RAW = OUT / "raw"
VOICE = ROOT / "test_output" / "objection_live" / "voice"
PORTRAIT = {"manager": OUT / "manager_1.png", "owner": OUT / "owner_1.png"}

# Рамки рта — ОБЯЗАТЕЛЬНО проверять глазами командой `verify` перед замерами:
# за день трижды считал по рамке, которая смотрела на ухо, фон и глаза.
MOUTH: dict[str, tuple[int, int, int, int]] = {
    "manager": (411, 263, 170, 130),
    "owner": (875, 311, 170, 130),
}
SYNC_MIN = 0.15


def sync_score(still: Path, clip: Path, who: str, audio: Path) -> float:
    """Связь движения рта с громкостью голоса. Норма ~0.34, отсутствие связи ~0.04.

    Сравнивать кадры клипа с неподвижным портретом НЕЛЬЗЯ: голова в клипе
    двигается, и эта разница забивает сигнал от губ (давало ложные 0.044).
    Берём разницу между соседними кадрами — она отражает именно движение.
    """
    if who not in MOUTH:
        return -1.0
    x, y, w, h = MOUTH[who]
    s = 96

    def px(src: Path) -> np.ndarray:
        raw = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(src), "-vf",
             f"scale=1472:800,crop={w}:{h}:{x}:{y},scale={s}:{s},format=gray",
             "-r", "25", "-f", "rawvideo", "-"], capture_output=True).stdout
        n = max(1, len(raw) // (s * s))
        return np.frombuffer(raw[:n * s * s], dtype=np.uint8).reshape(n, s, s).astype(np.float32)

    frames = px(clip)
    if len(frames) < 4:
        return 0.0
    edit = np.abs(np.diff(frames, axis=0)).mean(axis=(1, 2))
    wav = wave.open(str(audio))
    sr = wav.getframerate()
    pcm = np.frombuffer(wav.readframes(wav.getnframes()), dtype=np.int16).astype(np.float32)
    step = sr // 25
    env = np.array([np.sqrt((pcm[k * step:(k + 1) * step] ** 2).mean() + 1e-9)
                    for k in range(len(pcm) // step)])
    L = min(len(edit), len(env))
    if L < 4:
        return 0.0
    m = (edit[:L] - edit[:L].mean()) / (edit[:L].std() + 1e-9)
    v = (env[:L] - env[:L].mean()) / (env[:L].std() + 1e-9)
    return abs(float(np.corrcoef(m, v)[0, 1]))


async def cmd_run() -> None:
    only = sys.argv[2:]
    RAW.mkdir(parents=True, exist_ok=True)
    async with httpx.AsyncClient() as client:
        for i, t in enumerate(TURNS):
            if only and str(i) not in only:
                continue
            who = t["who"]
            dest = OUT / "turns" / f"{i:02d}_{who}.mp4"
            if dest.exists():
                print(f"  = реплика {i:02d} уже есть")
                continue
            voice = VOICE / f"{i:02d}_{who}.wav"
            img = await upload(client, PORTRAIT[who])
            aud = await upload(client, voice)
            url = None
            for attempt in range(1, 6):
                url = await predict(client, "bytedance/omni-human",
                                    {"image": img, "audio": aud}, label=f"solo{i:02d}#{attempt}")
                if url:
                    break
                wait = 20 * attempt
                print(f"    · реплика {i:02d}: отказ модели, повтор через {wait}с")
                await asyncio.sleep(wait)
            if not url:
                print(f"  ✗ реплика {i:02d}: не удалось сгенерировать")
                return
            raw = await fetch(client, url, RAW / f"solo_{i:02d}.mp4")
            dest.parent.mkdir(parents=True, exist_ok=True)
            sh("ffmpeg", "-y", "-v", "error", "-i", str(raw), "-r", "25",
               "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "medium", "-an", str(dest))
            score = sync_score(PORTRAIT[who], dest, who, voice)
            note = "рамка не задана" if score < 0 else f"синхрон {score:.3f}"
            print(f"  ✓ реплика {i:02d} ({who})  {dur(dest):.1f}s  {note}")


async def cmd_assemble() -> None:
    clips = sorted((OUT / "turns").glob("*.mp4"))
    if len(clips) != len(TURNS):
        print(f"  ! готово {len(clips)}/{len(TURNS)} — собирать рано")
        return
    lst = OUT / "_audio.txt"
    lst.write_text("".join("file '%s'\n" % (VOICE / f"{i:02d}_{t['who']}.wav")
                           for i, t in enumerate(TURNS)))
    cat = OUT / "voice_full.wav"
    sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
       "-ar", "16000", "-ac", "1", str(cat))
    vl = OUT / "_video.txt"
    vl.write_text("".join(f"file '{p}'\n" for p in clips))
    out = OUT / "OBJECTION_SOLO.mp4"
    sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(vl),
       "-i", str(cat), "-vf", "scale=1920:1080:flags=lanczos", "-r", "25",
       "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p",
       "-c:a", "aac", "-b:a", "160k", "-shortest", str(out))
    print(f"  ✓ {out.relative_to(ROOT)}  {dur(out):.1f}s")


if __name__ == "__main__":
    sys.stdout.reconfigure(line_buffering=True)
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    asyncio.run({"run": cmd_run, "assemble": cmd_assemble}[cmd]())
