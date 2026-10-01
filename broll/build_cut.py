#!/usr/bin/env python3
"""Сборка видеоряда минуты v13 по плану: нарезка, склейка, звук.

Графика (номера разделов и цифры) накладывается отдельно — build_graphics.py.
Роли планов и то, откуда они берутся, описаны в plan_minute_v13.json.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FFMPEG = "/usr/local/bin/ffmpeg"


def run(args: list[str]) -> None:
    proc = subprocess.run(args, capture_output=True, text=True)
    if proc.returncode != 0:
        sys.exit(f"ffmpeg failed:\n{' '.join(args)}\n{proc.stderr[-2000:]}")


def main() -> None:
    plan = json.loads((ROOT / "broll" / "plan_minute_v13.json").read_text())
    src_root = ROOT / plan["source_root"]
    work = ROOT / "broll" / "_work"
    work.mkdir(parents=True, exist_ok=True)

    w, h = plan["size"].split("x")
    fps = plan["fps"]
    parts: list[Path] = []
    i = 0
    for block in plan["blocks"]:
        for cut in block["cuts"]:
            # Готовый клип приходит полем file, кусок съёмки — полями cam/clip.
            if "file" in cut:
                src = ROOT / cut["file"]
                tag = Path(cut["file"]).stem
            else:
                src = src_root / cut["cam"] / f"{cut['clip']}.MP4"
                tag = f"{cut['cam']}_{cut['clip']}"
            if not src.exists():
                sys.exit(f"нет исходника: {src}")
            out = work / f"{i:03d}_{tag}.mp4"
            run([
                FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                "-ss", str(cut["in"]), "-i", str(src), "-t", str(cut["dur"]),
                "-vf", f"scale={w}:{h}:force_original_aspect_ratio=increase,"
                       f"crop={w}:{h},fps={fps},format=yuv420p",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-an",
                str(out),
            ])
            parts.append(out)
            i += 1

    listing = work / "concat.txt"
    listing.write_text("".join(f"file '{p.name}'\n" for p in parts))
    silent = work / "video_only.mp4"
    run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
         "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(silent)])

    final = ROOT / "minute_v13_live.mp4"
    run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
         "-i", str(silent), "-i", str(ROOT / plan["audio"]),
         "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", str(final)])
    print(f"готово: {final}  ({len(parts)} планов)")


if __name__ == "__main__":
    main()
