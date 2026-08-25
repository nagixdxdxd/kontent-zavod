"""Диалог «Почему так дорого» на omni-human: картинка оживает от звука.

Схема на каждую реплику — два прогона одной и той же картинки:
  A) картинка + голос реплики  → говорят оба, но синхрон настоящий;
  B) картинка + тишина         → молчат оба, кадрирование то же.
Затем голова говорящего из A кладётся на B. Кто говорит — задаётся склейкой,
поэтому ошибиться моделью невозможно. Синхрон возникает по построению: видео
рождается из звука, а не подгоняется к нему постфактум.

Почему не Seedance+липсинк: тот уводил камеру вопреки промту, разворачивал
лица в профиль, и липсинк переставал цепляться за голос (связь 0.04 против
0.34 здесь).

    python -m scripts.objection_omni run       # все реплики цепочкой
    python -m scripts.objection_omni assemble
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

OUT = ROOT / "test_output" / "objection_omni"
RAW = OUT / "raw"
START = ROOT / "test_output" / "objection_live" / "frontal" / "f2.png"
VOICE = ROOT / "test_output" / "objection_live" / "voice"

# Координаты в родном разрешении omni-human 1472×800.
HEAD = {"manager": (230, 35, 270, 310), "owner": (985, 95, 270, 310)}
# Проверено визуально по кадру: рамка обязана лежать на губах. Первый вариант
# для менеджера стоял на 71px выше и мерил глаза — замер выходил мусорным.
MOUTH = {"manager": (295, 246, 170, 130), "owner": (1030, 200, 170, 130)}
MASK_BLUR = 30
SYNC_MIN = 0.15  # ниже — связь рта с голосом отсутствует


def silence(seconds: float) -> Path:
    p = OUT / "sil" / f"{seconds:.2f}.wav"
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        sh("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
           "anullsrc=r=16000:cl=mono", "-t", f"{seconds:.2f}", str(p))
    return p


def head_mask(who: str) -> Path:
    x, y, w, h = HEAD[who]
    p = OUT / "sil" / f"mask_{who}.png"
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        sh("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=1472x800",
           "-vf", f"drawbox=x={x}:y={y}:w={w}:h={h}:color=white:t=fill,"
                  f"gblur=sigma={MASK_BLUR}", "-frames:v", "1", str(p))
    return p


def sync_score(silent: Path, comp: Path, who: str, audio: Path) -> float:
    """Связь правки у рта с громкостью голоса. 0.34 — норма, 0.04 — связи нет."""
    x, y, w, h = MOUTH[who]
    s = 96

    def px(p: Path) -> np.ndarray:
        raw = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(p), "-vf",
             f"crop={w}:{h}:{x}:{y},scale={s}:{s},format=gray", "-r", "25",
             "-f", "rawvideo", "-"], capture_output=True).stdout
        n = len(raw) // (s * s)
        return np.frombuffer(raw[:n * s * s], dtype=np.uint8).reshape(n, s, s).astype(np.float32)

    a, b = px(silent), px(comp)
    n = min(len(a), len(b))
    if n < 4:
        return 0.0
    edit = np.abs(a[:n] - b[:n]).mean(axis=(1, 2))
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


async def animate(client: httpx.AsyncClient, image: Path, audio: Path, tag: str,
                  tries: int = 5) -> Path | None:
    """omni-human регулярно отбивает задачи по своей вине («Prediction interrupted»,
    ошибка постановки в ap-singapore-1). Отказ модели — не повод бросать прогон."""
    dest = RAW / f"{tag}.mp4"
    if dest.exists():
        return dest
    img, aud = await upload(client, image), await upload(client, audio)
    for attempt in range(1, tries + 1):
        url = await predict(client, "bytedance/omni-human",
                            {"image": img, "audio": aud}, label=f"{tag}#{attempt}")
        if url:
            return await fetch(client, url, dest)
        if attempt < tries:
            wait = 20 * attempt
            print(f"    · {tag}: отказ модели, повтор {attempt + 1}/{tries} через {wait}с")
            await asyncio.sleep(wait)
    return None


async def cmd_run() -> None:
    RAW.mkdir(parents=True, exist_ok=True)
    start = START
    async with httpx.AsyncClient() as client:
        for i, t in enumerate(TURNS):
            who = t["who"]
            voice = VOICE / f"{i:02d}_{who}.wav"
            secs = dur(voice)
            comp = OUT / "turns" / f"{i:02d}_{who}.mp4"

            if not comp.exists():
                talk = await animate(client, start, voice, f"talk_{i:02d}")
                quiet = await animate(client, start, silence(secs), f"hush_{i:02d}")
                if talk is None or quiet is None:
                    print(f"  ✗ реплика {i:02d}: генерация не прошла")
                    return
                comp.parent.mkdir(parents=True, exist_ok=True)
                sh("ffmpeg", "-y", "-v", "error", "-i", str(quiet), "-i", str(talk),
                   "-i", str(head_mask(who)), "-filter_complex",
                   "[1:v]setpts=PTS-STARTPTS,format=rgba[t];[2:v]format=gray[m];"
                   "[t][m]alphamerge[ta];[0:v][ta]overlay=0:0:shortest=1",
                   "-r", "25", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                   "-preset", "medium", "-an", str(comp))
                score = sync_score(quiet, comp, who, voice)
                mark = "✓" if score >= SYNC_MIN else "✗"
                print(f"  {mark} реплика {i:02d} ({who})  {dur(comp):.1f}s  синхрон {score:.3f}")
                if score < SYNC_MIN:
                    print(f"    СТОП: связь ниже {SYNC_MIN}. Остальные не генерю.")
                    return
            else:
                print(f"  = реплика {i:02d} уже есть")

            # хвост реплики — стартовая картинка следующей, чтобы позы не сбрасывались
            tail = OUT / "chain" / f"{i:02d}_last.png"
            tail.parent.mkdir(parents=True, exist_ok=True)
            sh("ffmpeg", "-y", "-v", "error", "-sseof", "-0.08", "-i", str(comp),
               "-frames:v", "1", "-update", "1", str(tail))
            start = tail


async def cmd_assemble() -> None:
    clips = sorted((OUT / "turns").glob("*.mp4"))
    if len(clips) != len(TURNS):
        print(f"  ! готово {len(clips)}/{len(TURNS)} реплик — собирать рано")
        return
    cat = OUT / "voice_full.wav"
    lst = OUT / "_audio.txt"
    lst.write_text("".join("file '%s'\n" % (VOICE / f"{i:02d}_{t['who']}.wav")
                           for i, t in enumerate(TURNS)))
    sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
       "-ar", "16000", "-ac", "1", str(cat))
    vl = OUT / "_video.txt"
    vl.write_text("".join(f"file '{p}'\n" for p in clips))
    out = OUT / "OBJECTION_OMNI.mp4"
    # родные 1472×800 тянем до 1080p — апскейл в 1.3 раза
    sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(vl),
       "-i", str(cat), "-vf", "scale=1920:1080:flags=lanczos", "-r", "25",
       "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p",
       "-c:a", "aac", "-b:a", "160k", "-shortest", str(out))
    print(f"  ✓ {out.relative_to(ROOT)}  {dur(out):.1f}s")


if __name__ == "__main__":
    # В фоне Python придерживает вывод в буфере, и замеры синхрона не видно до
    # самого конца прогона — а он длится час. Печатаем построчно.
    sys.stdout.reconfigure(line_buffering=True)
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    asyncio.run({"run": cmd_run, "assemble": cmd_assemble}[cmd]())
