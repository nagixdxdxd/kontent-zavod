"""Тот же диалог «Почему так дорого», но движок — Doitong вместо Replicate.

Рецепт не меняется (он утверждён на Replicate, см. scripts/objection_omni.py):
на каждую реплику два прогона одной картинки — с голосом и с тишиной, — затем
голова говорящего из первого кладётся на второй. Кто говорит, задаётся склейкой,
а не промтом, поэтому молчащий гарантированно молчит.

Отличия от версии на Replicate ровно два, оба от разрешения:
  · omni-human у Doitong отдаёт 1920×1088, а не 1472×800 — все рамки свои;
  · финальный 1080p берётся кропом 8 строк, без апскейла в 1.3 раза.

    python -m scripts.objection_doitong boxes    # нарисовать рамки на кадре
    python -m scripts.objection_doitong run [N]  # N реплик, по умолчанию все
    python -m scripts.objection_doitong assemble
"""
from __future__ import annotations

import asyncio
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np

from app.integrations.doitong import Doitong
from scripts.objection_bench import ROOT, dur, sh
from scripts.objection_live import TURNS

OUT = ROOT / "test_output" / "objection_doitong"
RAW = OUT / "raw"
START = ROOT / "test_output" / "objection_live" / "frontal" / "f2.png"
VOICE = ROOT / "test_output" / "objection_live" / "voice"

# Координаты в родном разрешении Doitong 1472×800 → 1920×1088. Пересчитаны с
# версии на Replicate и ОБЯЗАНЫ быть проверены глазами командой `boxes`:
# кадрирование у движков разное, и на solo-прогоне старая рамка рта уехала на щёку.
HEAD = {"manager": (420, 100, 300, 450), "owner": (1290, 110, 320, 450)}
MOUTH = {"manager": (580, 400, 130, 110), "owner": (1390, 430, 140, 110)}
MASK_BLUR = 30
SYNC_MIN = 0.15

# --- режим `crop`: единственный способ выбрать говорящего на этом движке ---
# omni-human у Doitong оживляет ОДНО лицо и всегда одно и то же (замерено:
# на реплике менеджера двигался рот собственника, 0.210 против 0.121 у самого
# менеджера). Значит в кадр модели должно попасть ровно одно лицо: режем
# половину кадра, оживляем её, кладём обратно на неподвижную подложку.
# Подложка одна на весь диалог — заодно уходит увод камеры и распад лого.
BASE = ROOT / "test_output" / "objection_live" / "frontal" / "f2.png"
BASE_W, BASE_H = 1920, 1072  # 2752×1536 приведён к 1080p-совместимому чётному
HALF = {"manager": 0, "owner": BASE_W // 2}
# Вклеиваем не половину кадра, а голову с плечами. Половину пробовали: модель
# перерисовывает фон внутри кропа, и по центру встречались ДВЕ РАЗНЫЕ лампы —
# это несовпадение картинки, его никакой растушёвкой не лечат. С головой фон,
# лампа, банка и слушатель целиком приходят с неподвижной подложки.
# Низ рамки держим выше рук: на мягком стыке рука сложилась бы из двух версий
# и дала полупрозрачные двойные пальцы.
CROP_HEAD = {"manager": (250, 60, 430, 620), "owner": (1270, 90, 430, 620)}
HEAD_BLUR = 30


def _levels(clip: Path, base: Path, who: str) -> str:
    """Поправка яркости кропа под подложку.

    Модель перекрашивает кроп целиком (замерено: +8% яркости, −8% контраста),
    и никакая растушёвка такой глобальный сдвиг не прячет — половина кадра
    просто светлее второй. Считаем поправку по верхней полосе, где и там и там
    только фон: ни лиц, ни рук.
    """
    def strip(src: Path, vf: str, seek: str | None = None) -> np.ndarray:
        cmd = ["ffmpeg", "-v", "error"] + (["-ss", seek] if seek else [])
        cmd += ["-i", str(src), "-vf", vf, "-frames:v", "1",
                "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
        raw = subprocess.run(cmd, capture_output=True).stdout
        return np.frombuffer(raw, dtype=np.uint8).reshape(300, BASE_W // 2, 3).astype(np.float32)

    b = strip(base, f"crop={BASE_W // 2}:300:{HALF[who]}:0")
    c = strip(clip, f"scale={BASE_W // 2}:{BASE_H},crop={BASE_W // 2}:300:0:0", seek="1.0")
    parts = []
    for i, ch in enumerate("rgb"):
        a = b[:, :, i].std() / (c[:, :, i].std() + 1e-6)
        off = b[:, :, i].mean() - a * c[:, :, i].mean()
        parts.append(f"{ch}='clip(val*{a:.4f}{off:+.2f},0,255)'")
    return "lutrgb=" + ":".join(parts)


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
        sh("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=1920x1088",
           "-vf", f"drawbox=x={x}:y={y}:w={w}:h={h}:color=white:t=fill,"
                  f"gblur=sigma={MASK_BLUR}", "-frames:v", "1", str(p))
    return p


def sync_score(silent: Path, comp: Path, who: str, audio: Path) -> float:
    """Связь правки у рта с громкостью голоса. Контроль (связи нет) ~0.10."""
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


async def animate(agent: Doitong, image: Path, audio: Path, tag: str) -> Path:
    dest = RAW / f"{tag}.mp4"
    if dest.exists():
        print(f"    = {tag} уже есть")
        return dest
    return await agent.run(image, audio, dest)


async def cmd_run(limit: int | None = None) -> None:
    RAW.mkdir(parents=True, exist_ok=True)
    turns = TURNS[:limit] if limit else TURNS
    start = START
    async with Doitong() as agent:
        before = await agent.credits()
        print(f"кредитов до прогона: {before}")
        for i, t in enumerate(turns):
            who = t["who"]
            voice = VOICE / f"{i:02d}_{who}.wav"
            comp = OUT / "turns" / f"{i:02d}_{who}.mp4"

            if not comp.exists():
                talk = await animate(agent, start, voice, f"talk_{i:02d}")
                quiet = await animate(agent, start, silence(dur(voice)), f"hush_{i:02d}")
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

            tail = OUT / "chain" / f"{i:02d}_last.png"
            tail.parent.mkdir(parents=True, exist_ok=True)
            sh("ffmpeg", "-y", "-v", "error", "-sseof", "-0.08", "-i", str(comp),
               "-frames:v", "1", "-update", "1", str(tail))
            start = tail
        after = await agent.credits()
        print(f"списано кредитов: {before - after}, осталось {after}")


def base_frame() -> Path:
    p = OUT / "base.png"
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        sh("ffmpeg", "-y", "-v", "error", "-i", str(BASE),
           "-vf", f"scale={BASE_W}:{BASE_H}", "-frames:v", "1", str(p))
    return p


def seam_mask(who: str) -> Path:
    p = OUT / "sil" / f"head_{who}.png"
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        x, y, w, h = CROP_HEAD[who]
        sh("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
           f"color=c=black:s={BASE_W}x{BASE_H}", "-vf",
           f"drawbox=x={x}:y={y}:w={w}:h={h}:color=white:t=fill,"
           f"gblur=sigma={HEAD_BLUR}", "-frames:v", "1", str(p))
    return p


async def cmd_crop(limit: int | None = None) -> None:
    """Реплика = один прогон половины кадра, вклеенной обратно на подложку."""
    RAW.mkdir(parents=True, exist_ok=True)
    turns = TURNS[:limit] if limit else TURNS
    base = base_frame()
    async with Doitong() as agent:
        before = await agent.credits()
        print(f"кредитов до прогона: {before}")
        for i, t in enumerate(turns):
            who = t["who"]
            voice = VOICE / f"{i:02d}_{who}.wav"
            comp = OUT / "crops" / f"{i:02d}_{who}.mp4"
            if comp.exists():
                print(f"  = реплика {i:02d} уже есть")
                continue

            half = OUT / "crops" / f"{i:02d}_{who}_in.png"
            half.parent.mkdir(parents=True, exist_ok=True)
            sh("ffmpeg", "-y", "-v", "error", "-i", str(base), "-vf",
               f"crop={BASE_W // 2}:{BASE_H}:{HALF[who]}:0", "-frames:v", "1", str(half))

            clip = RAW / f"crop_{i:02d}.mp4"
            if not clip.exists():
                await agent.run(half, voice, clip)

            sh("ffmpeg", "-y", "-v", "error", "-loop", "1", "-i", str(base),
               "-i", str(clip), "-i", str(seam_mask(who)), "-filter_complex",
               f"[1:v]scale={BASE_W // 2}:{BASE_H},{_levels(clip, base, who)},"
               f"setpts=PTS-STARTPTS,"
               f"pad={BASE_W}:{BASE_H}:{HALF[who]}:0,format=rgba[o];"
               "[2:v]format=gray[m];[o][m]alphamerge[oa];"
               "[0:v][oa]overlay=0:0:shortest=1",
               "-r", "25", "-c:v", "libx264", "-pix_fmt", "yuv420p",
               "-preset", "medium", "-an", str(comp))
            print(f"  ✓ реплика {i:02d} ({who})  {dur(comp):.1f}s")
        after = await agent.credits()
        print(f"списано кредитов: {before - after}, осталось {after}")


def cmd_boxes() -> None:
    """Рисует рамки головы и рта на готовом кадре — смотреть глазами до замеров."""
    src = next(iter(sorted(RAW.glob("talk_*.mp4"))), None)
    if src is None:
        print("  ! нет ни одного ролика в raw/ — сначала `run 1`")
        return
    draw = ",".join(
        f"drawbox=x={x}:y={y}:w={w}:h={h}:color={c}@1:t=4"
        for c, boxes in (("red", MOUTH), ("cyan", HEAD))
        for (x, y, w, h) in boxes.values()
    )
    dest = OUT / "_boxes.jpg"
    sh("ffmpeg", "-y", "-v", "error", "-ss", "2.0", "-i", str(src),
       "-frames:v", "1", "-vf", draw, "-q:v", "2", str(dest))
    print(f"  ✓ {dest.relative_to(ROOT)} — красное это рот, голубое голова")


def cmd_assemble() -> None:
    # crop-режим — основной; two-shot через два прогона оставлен для истории.
    src = OUT / "crops" if (OUT / "crops").exists() else OUT / "turns"
    clips = sorted(p for p in src.glob("*.mp4"))
    if not clips:
        print("  ! реплик нет")
        return
    cat = OUT / "voice_full.wav"
    lst = OUT / "_audio.txt"
    lst.write_text("".join(f"file '{VOICE / p.name.replace('.mp4', '.wav')}'\n" for p in clips))
    sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
       "-ar", "16000", "-ac", "1", str(cat))
    vl = OUT / "_video.txt"
    vl.write_text("".join(f"file '{p}'\n" for p in clips))
    out = OUT / f"PREVIEW_{len(clips)}_replik.mp4"
    # 1072 → 1080: растяжение на 0.75%, глазом не видно, зато без чёрных полей.
    sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(vl),
       "-i", str(cat), "-vf", "scale=1920:1080", "-r", "25",
       "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p",
       "-c:a", "aac", "-b:a", "160k", "-shortest", str(out))
    print(f"  ✓ {out.relative_to(ROOT)}  {dur(out):.1f}s")


if __name__ == "__main__":
    sys.stdout.reconfigure(line_buffering=True)
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "run":
        asyncio.run(cmd_run(int(sys.argv[2]) if len(sys.argv) > 2 else None))
    elif cmd == "crop":
        asyncio.run(cmd_crop(int(sys.argv[2]) if len(sys.argv) > 2 else None))
    elif cmd == "boxes":
        cmd_boxes()
    elif cmd == "assemble":
        cmd_assemble()
    else:
        raise SystemExit("использование: python -m scripts.objection_doitong [run N|boxes|assemble]")
