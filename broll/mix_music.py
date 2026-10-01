#!/usr/bin/env python3
"""Музыкальная подложка под готовый ролик с субтитрами.

Заказчик 01.10: «лёгкая атмосферная музыка, как в заведениях — тихая, но
слышно». Подложка идёт на 16 LU ниже голоса: на слух присутствует, речь не
перекрывает. Готовый микс приводится к −14 LUFS — это уровень, к которому
YouTube, ВК и Instagram подтягивают ленту; исходный ролик был −17.3 и в ленте
звучал заметно тише соседей.

    python -m broll.mix_music bed_lounge

Loudnorm считается в два прохода: одиночный проход промахивается мимо цели
больше чем на децибел, и ролик снова оказывается тише нормы.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FFMPEG = "/usr/local/bin/ffmpeg"

SRC = ROOT / "minute_v13_subs.mp4"
MUSIC_DIR = ROOT / "test_output" / "music"
DURATION = 73.36
MUSIC_LUFS = -33.0   # сырой голос −17.3, то есть подложка на 16 LU ниже
TARGET_LUFS = -14.0
TARGET_TP = -1.5
FADE_IN, FADE_OUT = 1.8, 1.5


def music_chain(bed: Path) -> str:
    return (f"[1:a]atrim=0:{DURATION},asetpts=N/SR/TB,"
            f"loudnorm=I={MUSIC_LUFS}:TP=-9,"
            f"afade=t=in:st=0:d={FADE_IN},"
            f"afade=t=out:st={DURATION - FADE_OUT:.2f}:d={FADE_OUT}[m];"
            f"[0:a][m]amix=inputs=2:duration=first:normalize=0")


def measure(bed: Path) -> dict[str, str]:
    proc = subprocess.run([
        FFMPEG, "-hide_banner", "-nostats", "-i", str(SRC), "-i", str(bed),
        "-filter_complex", music_chain(bed) + ",loudnorm=print_format=json",
        "-f", "null", "-",
    ], capture_output=True, text=True)
    tail = proc.stderr[proc.stderr.rfind("{"):]
    return json.loads(tail[:tail.find("}") + 1])


def main() -> None:
    name = sys.argv[1] if len(sys.argv) > 1 else "bed_lounge"
    bed = MUSIC_DIR / f"{name}.m4a"
    if not SRC.exists() or not bed.exists():
        sys.exit(f"нет исходника: {SRC if not SRC.exists() else bed}")

    m = measure(bed)
    out = ROOT / f"minute_v13_subs_{name}.mp4"
    proc = subprocess.run([
        FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(SRC), "-i", str(bed),
        "-filter_complex", music_chain(bed) + (
            f",loudnorm=I={TARGET_LUFS}:TP={TARGET_TP}:LRA=11:"
            f"measured_I={m['input_i']}:measured_TP={m['input_tp']}:"
            f"measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}:"
            f"offset={m['target_offset']}:linear=true[a]"),
        "-map", "0:v", "-map", "[a]",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", str(out),
    ], capture_output=True, text=True)
    if proc.returncode != 0:
        sys.exit(proc.stderr[-3000:])
    print(f"готово: {out}")


if __name__ == "__main__":
    main()
