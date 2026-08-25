"""Диалог на нативной речи Seedance 2.0: без кропа, липсинка и вклейки.

Модель получает наш голос отдельным входом (`audio_references`) и сама говорит им
в полном кадре. По сравнению со схемой «кроп → липсинк → вклейка» уходит и шов
вокруг головы, и рассинхрон на длинных репликах, и половина стоимости.

Речь встаёт с небольшой задержкой относительно поданного файла, поэтому у каждой
сцены звук свой и сдвигается на измеренную величину, а не клеится одной дорожкой.

    python -m scripts.dialog_native start N     # стартовый кадр реплики N
    python -m scripts.dialog_native scene N     # обрезка, надпись, свой звук
    python -m scripts.dialog_native assemble
"""
from __future__ import annotations

import subprocess
import sys
import wave
from pathlib import Path

import numpy as np
from PIL import Image

from scripts.dialog_solo import ROOT, TURNS, VOICE, _label_png, _ncc, dur, sh

OUT = ROOT / "test_output" / "dialog_hf"
WORK = OUT / "native"
MASTER = OUT / "still" / "master_tidy.png"

W, H = 1920, 1080
TIN_LABEL = (963, 890)
FPS = 25
HEAD = {"manager": (490, 55, 420, 420), "owner": (1040, 85, 420, 420)}
# рот внутри рамки головы, в долях от неё
MOUTH_REL = (0.31, 0.63, 0.38, 0.24)


def _mouth_box(frame: Path, who: str) -> tuple[int, int, int, int]:
    """Рамка рта на конкретном кадре.

    Фиксированные координаты промахивались: Seedance подъезжает камерой, и на
    второй реплике рамка ушла со рта, а замер синхрона дал отрицательное число.
    Поэтому ищем голову шаблоном с мастер-кадра и отмеряем рот от неё.
    """
    k = 4
    x, y, w, h = HEAD[who]
    still = np.asarray(Image.open(MASTER).convert("L"), dtype=np.float64)
    tpl = still[y:y + h, x:x + w][::k, ::k]
    m = 220
    box = (max(0, x - m), max(0, y - m), min(W, x + w + m), min(H, y + h + m))
    shot = Image.open(frame).convert("L").crop(box)
    best = (-1.0, 1.0, x, y)
    for scale in [round(v, 3) for v in np.arange(0.85, 1.40, 0.05)]:
        small = np.asarray(shot.resize((int(shot.width / k / scale),
                                        int(shot.height / k / scale))), dtype=np.float64)
        if small.shape[0] <= tpl.shape[0] or small.shape[1] <= tpl.shape[1]:
            continue
        score, sx, sy = _ncc(small, tpl)
        if score > best[0]:
            best = (score, scale, box[0] + int(sx * k * scale),
                    box[1] + int(sy * k * scale))
    _, scale, hx, hy = best
    hw, hh = w * scale, h * scale
    fx, fy, fw, fh = MOUTH_REL
    return (int(hx + hw * fx), int(hy + hh * fy), int(hw * fw), int(hh * fh))


def _secs(i: int) -> float:
    return dur(VOICE / f"{i:02d}_{TURNS[i]['who']}.wav")


def _openness(path: Path, box: tuple[int, int, int, int]) -> np.ndarray:
    x, y, w, h = box
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-vf",
         f"fps={FPS},crop={w}:{h}:{x}:{y},scale=80:50", "-pix_fmt", "gray",
         "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    f = np.frombuffer(raw, np.uint8).reshape(-1, 50, 80).astype(np.float32)
    return (f < np.percentile(f, 25)).mean(axis=(1, 2))


def _envelope(path: Path) -> np.ndarray:
    w = wave.open(str(path))
    pcm = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32)
    step = w.getframerate() // FPS
    return np.array([np.sqrt((pcm[k * step:(k + 1) * step] ** 2).mean() + 1e-9)
                     for k in range(len(pcm) // step)])


MAX_LAG = 15          # кадров при 25 fps
LAG_TRUST = 0.30      # ниже — считаем замер шумом и не двигаем звук


def _lag(video: Path, wav: Path, who: str) -> float:
    """На сколько сдвинуть звук, чтобы он совпал с губами (секунды, >= 0).

    Замер шумный: на части реплик максимум упирается в край диапазона или уходит
    в минус — это значит, что пика нет. Сдвигаем звук ТОЛЬКО при уверенном
    совпадении внутри диапазона; иначе оставляем как есть, потому что модель и
    так получила этот файл на вход и синхронизировалась под него.
    """
    def norm(v):
        return (v - v.mean()) / (v.std() + 1e-9)

    frame = video.with_name(f"frame_{video.stem}.png")
    sh("ffmpeg", "-y", "-v", "error", "-i", str(video), "-frames:v", "1", str(frame))
    box = _mouth_box(frame, who)
    o, e = norm(_openness(video, box)), norm(_envelope(wav))
    best, at = -2.0, 0
    for lag in range(0, MAX_LAG + 1):
        a, b = o[lag:], e[:len(o) - lag]
        n = min(len(a), len(b))
        if n < 20:
            continue
        c = float(np.corrcoef(a[:n], b[:n])[0, 1])
        if c > best:
            best, at = c, lag
    ok = best >= LAG_TRUST and 0 < at < MAX_LAG
    print(f"    замер: {at / FPS:+.2f}с при совпадении {best:.2f} — "
          f"{'применяю' if ok else 'шум, сдвиг не применяю'}")
    return at / FPS if ok else 0.0


def cmd_start(i: int) -> None:
    WORK.mkdir(parents=True, exist_ok=True)
    dest = WORK / f"start_{i:02d}.png"
    prev = next((WORK / f"base_{k:02d}.mp4" for k in range(i - 1, -1, -1)
                 if (WORK / f"base_{k:02d}.mp4").exists()), None)
    src = prev or MASTER
    if prev is None:
        sh("ffmpeg", "-y", "-v", "error", "-i", str(src), "-frames:v", "1", str(dest))
    else:
        sh("ffmpeg", "-y", "-v", "error", "-sseof", "-0.10", "-i", str(src),
           "-frames:v", "1", "-update", "1", str(dest))
    print(f"  ✓ {dest.name}  (реплика {i:02d}, {_secs(i):.1f}с)")


def cmd_scene(i: int) -> None:
    base = WORK / f"base_{i:02d}.mp4"
    who = TURNS[i]["who"]
    wav = VOICE / f"{i:02d}_{who}.wav"
    secs = _secs(i)
    lag = _lag(base, wav, who)

    label = _label_png(WORK / "wto_label.png")
    lw, lh = Image.open(label).size
    lx, ly = TIN_LABEL[0] - lw // 2, TIN_LABEL[1] - lh // 2
    dest = WORK / f"scene_{i:02d}.mp4"
    sh("ffmpeg", "-y", "-v", "error", "-i", str(base), "-i", str(wav), "-i", str(label),
       "-filter_complex",
       f"[0:v][2:v]overlay=x={lx}:y={ly}[v];"
       f"[1:a]adelay={int(lag * 1000)}|{int(lag * 1000)},apad[a]",
       "-map", "[v]", "-map", "[a]", "-t", f"{secs + lag:.2f}",
       "-r", "24", "-c:v", "libx264", "-crf", "18", "-preset", "medium",
       "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", str(dest))
    print(f"  ✓ сцена {i:02d} ({who})  {dur(dest):.1f}с")


def cmd_assemble() -> None:
    parts = sorted(WORK.glob("scene_*.mp4"))
    lst = OUT / "_native.txt"
    lst.write_text("".join(f"file '{p}'\n" for p in parts))
    out = OUT / "DIALOG_NATIVE.mp4"
    sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
       "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
       "-c:a", "aac", "-b:a", "160k", str(out))
    print(f"  ✓ {out.name}  {dur(out):.1f}с, сцен {len(parts)}")


if __name__ == "__main__":
    sys.stdout.reconfigure(line_buffering=True)
    cmd = sys.argv[1]
    if cmd == "assemble":
        cmd_assemble()
    else:
        {"start": cmd_start, "scene": cmd_scene}[cmd](int(sys.argv[2]))
