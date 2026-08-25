"""Диалог в киноязыке: раскадровка вместо одного общего плана.

Прежняя версия снималась одним фронтальным общим планом с прибитой камерой —
это требовалось старому конвейеру, где голову вырезали под липсинк. Нативная
речь Seedance кроп отменила, поэтому здесь у каждой реплики свой план: общий на
завязку, дальше крупные и «через плечо» с малой глубиной и живой камерой.

Надпись WTO ставится только на общем плане: на крупных банки в кадре нет.

    python -m scripts.dialog_cine scene N
    python -m scripts.dialog_cine assemble
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image

from scripts.dialog_solo import ROOT, TURNS, VOICE, _label_png, dur, sh

OUT = ROOT / "test_output" / "dialog_cine"
WORK = OUT / "flow"
W, H = 1920, 1080
TIN_LABEL = (963, 890)
WIDE_SCENES = {0}      # где банка видна и надпись имеет смысл


def _secs(i: int) -> float:
    return dur(VOICE / f"{i:02d}_{TURNS[i]['who']}.wav")


def cmd_scene(i: int) -> None:
    base = WORK / f"base_{i:02d}.mp4"
    wav = VOICE / f"{i:02d}_{TURNS[i]['who']}.wav"
    secs = _secs(i)
    dest = WORK / f"scene_{i:02d}.mp4"

    if i in WIDE_SCENES:
        label = _label_png(WORK / "wto_label.png")
        lw, lh = Image.open(label).size
        lx, ly = TIN_LABEL[0] - lw // 2, TIN_LABEL[1] - lh // 2
        sh("ffmpeg", "-y", "-v", "error", "-i", str(base), "-i", str(wav),
           "-i", str(label), "-filter_complex",
           f"[0:v][2:v]overlay=x={lx}:y={ly}[v]",
           "-map", "[v]", "-map", "1:a", "-t", f"{secs:.2f}",
           "-r", "24", "-c:v", "libx264", "-crf", "18", "-preset", "medium",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", str(dest))
    else:
        sh("ffmpeg", "-y", "-v", "error", "-i", str(base), "-i", str(wav),
           "-map", "0:v", "-map", "1:a", "-t", f"{secs:.2f}",
           "-r", "24", "-c:v", "libx264", "-crf", "18", "-preset", "medium",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", str(dest))
    print(f"  ✓ сцена {i:02d} ({TURNS[i]['who']})  {dur(dest):.1f}с")


def cmd_assemble() -> None:
    parts = sorted(WORK.glob("scene_*.mp4"))
    lst = OUT / "_v.txt"
    lst.write_text("".join(f"file '{p}'\n" for p in parts))
    out = OUT / "DIALOG_CINE.mp4"
    sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
       "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
       "-c:a", "aac", "-b:a", "160k", str(out))
    print(f"  ✓ {out.name}  {dur(out):.1f}с, планов {len(parts)}")


if __name__ == "__main__":
    sys.stdout.reconfigure(line_buffering=True)
    if sys.argv[1] == "assemble":
        cmd_assemble()
    else:
        cmd_scene(int(sys.argv[2]))
