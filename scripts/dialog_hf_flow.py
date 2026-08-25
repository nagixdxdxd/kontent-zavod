"""Диалог целиком на Higgsfield: кадр Nano Banana Pro, база Kling 2.6, губы Lipsync 3.

Генерации идут через MCP (их делает ассистент), поэтому здесь только локальные
шаги: подготовка стартового кадра, нарезка базы под длину реплики, поиск головы,
кроп под липсинк, обратная вклейка и финальная склейка.

    python -m scripts.dialog_hf_flow start N          # стартовый кадр реплики N
    python -m scripts.dialog_hf_flow build N          # база → seg + crop
    python -m scripts.dialog_hf_flow scene N          # вклейка hf_sync_NN обратно
    python -m scripts.dialog_hf_flow assemble
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from scripts.dialog_solo import (
    ROOT, TURNS, VOICE, _label_png, _match_levels, _ncc, dur, sh,
)

OUT = ROOT / "test_output" / "dialog_hf"
# Отдельная папка нужна, чтобы гонять альтернативную базовую модель, не затирая
# уже оплаченную сборку: HF_WORK=sd python -m scripts.dialog_hf_flow build 0
WORK = OUT / os.environ.get("HF_WORK", "flow")
MASTER = OUT / "still" / "master.png"
VOICE_FULL = ROOT / "test_output" / "dialog_solo" / "voice_full.wav"

W, H = 1920, 1080
HEAD = {"manager": (490, 55, 420, 420), "owner": (1040, 85, 420, 420)}
BLUR = 26
TIN_PATCH = (840, 760, 250, 280)
TIN_LABEL = (963, 890)


def _locate(frame_png: Path, box: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """Ищет объект шаблоном с мастер-кадра: цепочка сдвигает и масштабирует кадр."""
    k = 4
    x, y, w, h = box
    still = np.asarray(Image.open(MASTER).convert("L"), dtype=np.float64)
    tpl = still[y:y + h, x:x + w][::k, ::k]
    m = 220
    box = (max(0, x - m), max(0, y - m), min(W, x + w + m), min(H, y + h + m))
    shot = Image.open(frame_png).convert("L").crop(box)
    best = (-1.0, 1.0, x, y)
    for scale in [round(v, 3) for v in np.arange(0.85, 1.40, 0.05)]:
        small = np.asarray(shot.resize((int(shot.width / k / scale),
                                        int(shot.height / k / scale))), dtype=np.float64)
        if small.shape[0] <= tpl.shape[0] or small.shape[1] <= tpl.shape[1]:
            continue
        score, sx, sy = _ncc(small, tpl)
        if score > best[0]:
            best = (score, scale,
                    box[0] + int(sx * k * scale), box[1] + int(sy * k * scale))
    _, scale, nx, ny = best
    return nx, ny, int(w * scale), int(h * scale)


def _oval(dest: Path, box: tuple[int, int, int, int]) -> Path:
    """Овал по лицу: прямоугольная маска подменяла и углы кропа, то есть фон."""
    x, y, w, h = box
    img = Image.new("L", (W, H), 0)
    pad = BLUR + 6
    ImageDraw.Draw(img).ellipse((x + pad, y + pad, x + w - pad, y + h - pad), fill=255)
    img.filter(ImageFilter.GaussianBlur(BLUR)).save(dest)
    return dest


def _secs(i: int) -> float:
    return dur(VOICE / f"{i:02d}_{TURNS[i]['who']}.wav")


def cmd_start(i: int) -> None:
    WORK.mkdir(parents=True, exist_ok=True)
    dest = WORK / f"start_{i:02d}.png"
    # Цепляемся за ЧИСТУЮ базу, а не за смонтированную сцену: в сцене уже лежит
    # вклеенная голова и надпись на банке, и модель дорисовывала их как мусор.
    prev = next((WORK / f"seg_{k:02d}.mp4" for k in range(i - 1, -1, -1)
                 if (WORK / f"seg_{k:02d}.mp4").exists()), None)
    if prev is None:
        sh("ffmpeg", "-y", "-v", "error", "-i", str(MASTER), "-frames:v", "1", str(dest))
    else:
        # Старт с хвоста предыдущей сцены — иначе фон откатывается на каждой склейке.
        sh("ffmpeg", "-y", "-v", "error", "-sseof", "-0.10", "-i", str(prev),
           "-frames:v", "1", "-update", "1", str(dest))
    print(f"  ✓ {dest.name}  (реплика {i:02d}, {_secs(i):.1f}с)")


def cmd_build(i: int) -> None:
    parts = [p for p in (WORK / f"base_{i:02d}.mp4", WORK / f"base_{i:02d}b.mp4")
             if p.exists()]
    if not parts:
        raise SystemExit(f"нет base_{i:02d}.mp4")
    secs = _secs(i)
    src = parts[0]
    if len(parts) > 1:
        lst = WORK / f"cat_{i:02d}.txt"
        lst.write_text("".join(f"file '{p}'\n" for p in parts))
        src = WORK / f"joined_{i:02d}.mp4"
        sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
           "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p", "-an", str(src))
    seg = WORK / f"seg_{i:02d}.mp4"
    sh("ffmpeg", "-y", "-v", "error", "-i", str(src), "-t", f"{secs:.2f}", "-an",
       "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p", str(seg))
    if dur(seg) < secs - 0.15:
        raise SystemExit(f"база короче реплики: {dur(seg):.1f} < {secs:.1f} — нужен хвост")

    head = WORK / f"head_{i:02d}.png"
    sh("ffmpeg", "-y", "-v", "error", "-i", str(seg), "-frames:v", "1", str(head))
    x, y, w, h = _locate(head, HEAD[TURNS[i]["who"]])
    (WORK / f"box_{i:02d}.txt").write_text(f"{x} {y} {w} {h}")
    # Банку тоже ищем заново: камера наезжает по цепочке, и заплатка
    # фиксированного размера к концу ролика лезла рамкой поверх сцены.
    tb = _locate(head, TIN_PATCH)
    (WORK / f"tin_{i:02d}.txt").write_text("{} {} {} {}".format(*tb))
    print(f"    банка: {tb[0]},{tb[1]} {tb[2]}×{tb[3]}")
    sh("ffmpeg", "-y", "-v", "error", "-i", str(seg), "-vf",
       f"crop={w}:{h}:{x}:{y},scale=1024:1024:flags=lanczos", "-an",
       "-c:v", "libx264", "-crf", "15", "-pix_fmt", "yuv420p",
       str(WORK / f"crop_{i:02d}.mp4"))
    print(f"  ✓ seg {dur(seg):.2f}с, голова {x},{y} {w}×{h}")


def cmd_scene(i: int) -> None:
    seg = WORK / f"seg_{i:02d}.mp4"
    synced = WORK / f"hf_sync_{i:02d}.mp4"
    x, y, w, h = map(int, (WORK / f"box_{i:02d}.txt").read_text().split())
    mx, my, mw, mh = TIN_PATCH
    tf = WORK / f"tin_{i:02d}.txt"
    px, py, pw, ph = (map(int, tf.read_text().split()) if tf.exists() else TIN_PATCH)
    k = pw / mw

    label = _label_png(WORK / "wto_label.png")
    lw0, lh0 = Image.open(label).size
    lw, lh = max(1, int(lw0 * k)), max(1, int(lh0 * k))
    if (lw, lh) != (lw0, lh0):
        label = WORK / f"wto_label_{i:02d}.png"
        Image.open(WORK / "wto_label.png").resize((lw, lh), Image.LANCZOS).save(label)
    lx = px + int((TIN_LABEL[0] - mx) * k) - lw // 2
    ly = py + int((TIN_LABEL[1] - my) * k) - lh // 2

    mask = _oval(WORK / f"oval_{i:02d}.png", (x, y, w, h))
    lut = _match_levels(seg, synced, (x, y, w, h))
    dest = WORK / f"scene_{i:02d}.mp4"
    # Заплатку на банку не кладём: цепочка стартует с ЧИСТОЙ базы, надписи в ней
    # нет, а замороженный кусок мастер-кадра проступал прямоугольником.
    sh("ffmpeg", "-y", "-v", "error", "-i", str(seg), "-i", str(synced), "-i", str(mask),
       "-i", str(label), "-filter_complex",
       f"[1:v]scale={w}:{h}:flags=lanczos,{lut},setpts=PTS-STARTPTS,"
       f"pad={W}:{H}:{x}:{y},format=rgba[o];"
       "[2:v]format=gray[m];[o][m]alphamerge[oa];"
       "[0:v][oa]overlay=0:0:shortest=1[withhead];"
       f"[withhead][3:v]overlay=x={lx}:y={ly}",
       "-r", "24", "-an", "-c:v", "libx264", "-crf", "18", "-preset", "medium",
       "-pix_fmt", "yuv420p", str(dest))
    print(f"  ✓ сцена {i:02d} ({TURNS[i]['who']})  {dur(dest):.1f}с")


def cmd_assemble() -> None:
    parts = sorted(WORK.glob("scene_*.mp4"))
    lst = OUT / "_v.txt"
    lst.write_text("".join(f"file '{p}'\n" for p in parts))
    out = OUT / "DIALOG_HF_FULL.mp4"
    sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
       "-i", str(VOICE_FULL), "-r", "24", "-c:v", "libx264", "-preset", "medium",
       "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
       "-shortest", str(out))
    print(f"  ✓ {out.name}  {dur(out):.1f}с, сцен {len(parts)}")


if __name__ == "__main__":
    sys.stdout.reconfigure(line_buffering=True)
    cmd = sys.argv[1]
    if cmd == "assemble":
        cmd_assemble()
    else:
        {"start": cmd_start, "build": cmd_build, "scene": cmd_scene}[cmd](int(sys.argv[2]))
