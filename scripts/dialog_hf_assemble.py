"""Сборка того же диалога, но с губами от Higgsfield Sync Lipsync 3.

База, кадры и озвучка берутся готовыми из `dialog_solo flow` — меняется только
источник липсинка: вместо `sync/lipsync-2` с Replicate кладём `hf_sync_XX.mp4`.
Нужно для честного сравнения двух провайдеров на одном материале.

    python -m scripts.dialog_hf_assemble
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

from scripts.dialog_solo import (
    OUT, TIN_LABEL, TIN_PATCH, TURNS, WIDE_BLUR, _label_png, _locate_head,
    _match_levels, dur, sh,
)

WORK = OUT / "flow"


def _oval_mask(dest: Path, box: tuple[int, int, int, int]) -> Path:
    """Овал по лицу вместо прямоугольника кропа.

    Прямоугольная маска захватывала углы кропа — то есть фон, — а липсинк
    отдаёт кадр чуть светлее исходного, и вокруг головы проступала светлая
    заплатка. Овал оставляет углы нетронутыми, поэтому граница пропадает.
    """
    x, y, w, h = box
    img = Image.new("L", (1920, 1088), 0)
    pad = WIDE_BLUR + 6
    ImageDraw.Draw(img).ellipse(
        (x + pad, y + pad, x + w - pad, y + h - pad), fill=255)
    img.filter(ImageFilter.GaussianBlur(WIDE_BLUR)).save(dest)
    return dest


def main() -> None:
    px, py, pw, ph = TIN_PATCH
    label = _label_png(WORK / "wto_label.png")
    lw, lh = Image.open(label).size
    lx, ly = TIN_LABEL[0] - lw // 2, TIN_LABEL[1] - lh // 2
    patch, pmask = WORK / "tin_patch.png", WORK / "tin_mask.png"

    parts: list[Path] = []
    for i, t in enumerate(TURNS):
        seg = WORK / f"seg_{i:02d}.mp4"
        synced = WORK / f"hf_sync_{i:02d}.mp4"
        dest = WORK / f"hfscene_{i:02d}.mp4"
        if not (seg.exists() and synced.exists()):
            print(f"  ! реплика {i:02d}: нет {seg.name if not seg.exists() else synced.name}")
            continue

        x, y, w, h = _locate_head(WORK / f"head_{i:02d}.png", t["who"])
        mask = _oval_mask(WORK / f"oval_{i:02d}.png", (x, y, w, h))
        lut = _match_levels(seg, synced, (x, y, w, h))
        sh("ffmpeg", "-y", "-v", "error", "-i", str(seg), "-i", str(synced),
           "-i", str(mask), "-i", str(patch), "-i", str(pmask), "-i", str(label),
           "-filter_complex",
           f"[1:v]scale={w}:{h}:flags=lanczos,{lut},setpts=PTS-STARTPTS,"
           f"pad=1920:1088:{x}:{y},format=rgba[o];"
           "[2:v]format=gray[m];[o][m]alphamerge[oa];"
           "[0:v][oa]overlay=0:0:shortest=1[withhead];"
           f"[3:v]pad=1920:1088:{px}:{py},format=rgba[tp];"
           "[4:v]format=gray[tm];[tp][tm]alphamerge[tpa];"
           "[withhead][tpa]overlay=0:0[clean];"
           f"[clean][5:v]overlay=x={lx}:y={ly}",
           "-r", "24", "-an", "-c:v", "libx264", "-crf", "18", "-preset", "medium",
           "-pix_fmt", "yuv420p", str(dest))
        parts.append(dest)
        print(f"  ✓ реплика {i:02d} ({t['who']})  {dur(dest):.1f}с")

    lst = OUT / "_hf_v.txt"
    lst.write_text("".join(f"file '{p}'\n" for p in parts))
    out = OUT / "DIALOG_HIGGSFIELD.mp4"
    sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
       "-i", str(OUT / "voice_full.wav"), "-r", "24", "-c:v", "libx264",
       "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
       "-c:a", "aac", "-b:a", "160k", "-shortest", str(out))
    print(f"  ✓ {out.name}  {dur(out):.1f}с, сцен {len(parts)}")


if __name__ == "__main__":
    main()
