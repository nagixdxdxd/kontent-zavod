"""Минута v13 в трёх комиксных стилях: кадры → оживление → сборка.

Озвучка — уже принятая дорожка WTO-Mikhail (`broll/plan_minute_v13.json`),
границы блоков берём оттуда же. Стиль задают вырезки из комиксов заказчика
в `test_output/comic_styles/refs/` — панели без текста.

    python -m scripts.comic_styles stills            # 24 кадра
    python -m scripts.comic_styles animate [style]   # оживить кадры
    python -m scripts.comic_styles build [style]     # склеить с озвучкой
"""
from __future__ import annotations

import asyncio
import fcntl
import json
import re
import subprocess
import sys
from pathlib import Path

from loguru import logger

from app.config import settings
from app.integrations import higgsfield_mcp, media

ROOT = Path("test_output/comic_styles")
REFS = ROOT / "refs"
PLAN = json.loads(Path("broll/plan_minute_v13.json").read_text())
TANKER = Path("assets/product/tanker/tanker_three_blends.png")

STYLES = {
    "noir": (
        ["ref_noir.jpg"],
        "Dark painted graphic novel illustration, semi-realistic digital painting with "
        "visible brush texture, deep black shadows, warm amber candlelight, rich "
        "burgundy and brass tones, moody cinematic comic panel.",
    ),
    "gold": (
        ["ref_gold_a.jpg", "ref_gold_b.jpg"],
        "Dark comic book illustration with crisp black ink outlines and cel shading, "
        "near-black and antique gold palette, night lounge atmosphere, graphic novel panel.",
    ),
    "bright": (
        ["ref_bright_a.jpg", "ref_bright_b.jpg"],
        "Bright clean comic book illustration, bold black ink outlines, flat cel "
        "shading, saturated warm colours, clear daylight from large windows, "
        "graphic novel panel.",
    ),
}

# Кадр на блок озвучки. Банка — танкер 250 г с бугельной крышкой.
SCENES = [
    ("Inside a premium hookah lounge, the owner stands behind a dark wooden bar "
     "counter with his arms folded, sceptical, frowning; a young sales rep seen "
     "from behind over his shoulder holds an open notebook toward him.", False),
    ("Two hookah bowls side by side on a dark table, seen from above at an angle: "
     "the left bowl is overfilled with a big heap of ordinary loose tobacco, the "
     "right black bowl holds only a thin neat ring of fine dark tobacco.", False),
    ("Top-down close view of a single matte black hookah bowl with a gold rosette "
     "in the centre of its floor; finely cut dark tobacco lies in a neat ring "
     "around the rosette, the gold centre stays clean.", False),
    ("Two stacks of gold coins on a dark wooden desk in warm lamp light, the right "
     "stack exactly three times taller than the left one.", False),
    ("A large glass tobacco jar with a gold wire clamp lid and gold seal stands "
     "next to three empty matte black hookah bowls in a row on a dark wooden table.", True),
    ("An open large glass tobacco jar with a gold wire clamp lid at the front, "
     "behind it a long row of many identical filled black hookah bowls stretching "
     "into the depth of a dark table.", True),
    ("Wide view of an upscale hookah lounge: well-dressed guests relax on leather "
     "banquettes, a hookah master in a black uniform with gold trim serves a "
     "hookah, pendant lamps, drifting smoke.", False),
    ("Hero shot: a single large glass tobacco jar with a gold wire clamp lid and "
     "a round gold medallion seal, centred on a dark polished surface, soft "
     "light, smoke curling behind it.", True),
]

MOTION = [
    "The owner shakes his head slightly and looks away, subtle camera push-in.",
    "Slow pan from the left bowl to the right bowl, a wisp of smoke drifts.",
    "Very slow push-in from above, faint smoke rises from the bowl.",
    "Slow push-in, warm light glints across the coins.",
    "Light slowly slides across the jar and the bowls, gentle push-in.",
    "Slow dolly along the row of bowls into the depth.",
    "Slow pan across the lounge, guests talk, smoke drifts through the lamplight.",
    "Very slow push-in toward the gold medallion, smoke curls behind the jar.",
]

NO_TEXT = ("No speech bubbles, no captions, no panel borders, no panel numbers, "
           "no letters or words anywhere in the image.")


def _look(style: str, i: int) -> str:
    scene, jar = SCENES[i]
    look = (f"{scene} {STYLES[style][1]} Draw it in exactly the same illustration "
            f"style, line work, palette and lighting as the comic reference images.")
    if jar:
        look += (" The product photo is only a guide to the jar's shape, clamp lid "
                 "and gold seal; redraw the jar in the comic style, not as a photo.")
    return f"{look} {NO_TEXT}"


def _refs(style: str, i: int) -> list[bytes]:
    refs = [(REFS / f).read_bytes() for f in STYLES[style][0]]
    if SCENES[i][1]:
        refs.append(TANKER.read_bytes())
    return refs


async def stills(styles: list[str]) -> None:
    async def one(style: str, i: int) -> None:
        dest = ROOT / style / f"still_{i + 1}.png"
        if dest.exists():
            return
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(await media.image(_look(style, i), aspect="16:9", refs=_refs(style, i)))
        logger.info("кадр {} {} готов", style, i + 1)

    await asyncio.gather(*[one(s, i) for s in styles for i in range(len(SCENES))])


def _durations() -> list[float]:
    return [b["end"] - b["start"] for b in PLAN["blocks"]]


# Ниже этого остатка следующий план не начинаем. Идём мимо `media.animate`:
# тот при нехватке кредитов сам пополняет счёт, а здесь тратим только то, что есть.
_MIN_CREDITS = 25.0


async def _submit(still: bytes, prompt: str, duration: int) -> str:
    h = higgsfield_mcp
    params = {
        "model": settings.higgsfield_mcp_video_model,
        "prompt": prompt,
        "duration": duration,
        "aspect_ratio": "16:9",
        "medias": [{"role": "start_image", "value": await h.upload(still, "still.png", "image/png")}],
        "mode": settings.higgsfield_video_mode,
        "sound": "off",
    }
    got = await h.call_tool("generate_video", {"params": params})
    declined = h._recommended_preset(got)
    if declined:
        got = await h.call_tool("generate_video", {"params": {**params, "declined_preset_id": declined}})
    job = ((got.get("results") or [{}])[0].get("id") or got.get("job_id")
           or (got.get("jobs") or [{}])[0].get("job_id"))
    if not job:
        raise RuntimeError(f"в ответе нет задания: {str(got)[:200]}")
    return job


async def animate(styles: list[str]) -> None:
    for style in styles:
        for i, sec in enumerate(_durations()):
            dest = ROOT / style / f"clip_{i + 1}.mp4"
            if dest.exists():
                continue
            # Номер задания пишем на диск сразу после заказа: оплачено уже тогда,
            # и обрыв связи при ожидании не должен приводить к повторному заказу.
            job_file = dest.with_suffix(".job")
            if not job_file.exists():
                left = await higgsfield_mcp.credits()
                if left < _MIN_CREDITS:
                    logger.warning("кредитов {} — останов перед {} {}", left, style, i + 1)
                    return
                still = (ROOT / style / f"still_{i + 1}.png").read_bytes()
                prompt = (f"{MOTION[i]} Keep the hand-drawn comic illustration style, ink "
                          f"lines and palette exactly as in the image; do not turn it photorealistic.")
                job_file.write_text(await _submit(still, prompt, 5 if sec <= 5.5 else 10))
            url = await higgsfield_mcp.wait_job(job_file.read_text().strip())
            dest.write_bytes(await higgsfield_mcp.fetch(url))
            logger.info("план {} {} готов", style, i + 1)


# Монтаж: план меняется примерно каждые три секунды. Кадров по одному на блок,
# поэтому смену дают разные отрезки клипа и приближения: общий план, затем
# герой, чаша, банка. В сравнениях (блоки 2 и 4) приближение идёт сначала на
# левую сторону кадра, где обычный табак, потом на правую, где наш, — ровно под
# колонки цифр из `broll/build_graphics.py`.
# (клип, с какой секунды, приближение, центр x, центр y, роль[, длительность])
CUTS = [
    [("clip_1", 0.0, 1.0, .5, .5, "wto"), ("clip_1", 2.6, 1.7, .66, .38, "wto"),
     ("clip_1", 5.1, 1.6, .32, .58, "wto")],
    [("clip_2", 0.0, 1.0, .5, .5, "plain"), ("clip_2", 2.8, 1.8, .31, .52, "plain"),
     ("alt_2b", 1.0, 1.8, .7, .5, "wto"), ("clip_2", 5.7, 1.5, .7, .5, "wto")],
    [("clip_3", 0.0, 1.0, .5, .5, "wto", 2.8), ("clip_3", 2.8, 1.7, .5, .5, "wto", 2.8),
     ("clip_2", 7.4, 1.9, .3, .52, "plain", 2.48)],
    [("clip_4", 0.0, 1.0, .5, .5, "plain"), ("clip_4", 2.6, 2.0, .44, .64, "plain"),
     ("clip_4", 5.2, 1.8, .6, .45, "wto"), ("clip_4", 7.4, 1.25, .55, .5, "wto")],
    [("clip_5", 0.0, 1.0, .5, .5, "wto"), ("clip_5", 3.2, 1.7, .24, .56, "wto")],
    [("clip_6", 0.0, 1.0, .5, .5, "wto"), ("clip_6", 3.2, 1.8, .24, .62, "wto"),
     ("clip_6", 6.4, 1.6, .64, .42, "wto")],
    [("clip_7", 0.0, 1.0, .5, .5, "wto"), ("clip_7", 3.0, 1.7, .62, .38, "lounge"),
     ("clip_7", 6.0, 1.7, .3, .58, "lounge"), ("clip_7", 1.5, 1.8, .8, .62, "wto")],
    [("clip_8", 0.0, 1.0, .5, .5, "wto"), ("clip_8", 3.0, 1.6, .5, .6, "wto")],
]
# У кадров бывает рамка панели по краю — общий план чуть приближен, чтобы её срезать.
_BASE_ZOOM = 1.05


def _length(clip: Path) -> float:
    # ffprobe на маке нет, длительность берём из заголовка ffmpeg.
    info = subprocess.run(["ffmpeg", "-i", str(clip)], capture_output=True, text=True).stderr
    hh, mm, ss = re.search(r"Duration: (\d+):(\d+):([\d.]+)", info).groups()
    return int(hh) * 3600 + int(mm) * 60 + float(ss)


def build(styles: list[str]) -> None:
    """Монтаж под принятую озвучку и план для слоя графики."""
    audio = PLAN["audio"]
    for style in styles:
        d = ROOT / style
        parts, blocks = [], []
        for block, cuts in zip(PLAN["blocks"], CUTS):
            total = block["end"] - block["start"]
            fixed = sum(c[6] for c in cuts if len(c) > 6)
            free = [c for c in cuts if len(c) <= 6]
            plan_cuts = []
            for c in cuts:
                name, t_in, zoom, cx, cy, role = c[:6]
                dur = c[6] if len(c) > 6 else (total - fixed) / len(free)
                clip = d / f"{name}.mp4"
                t_in = max(0.0, min(t_in, _length(clip) - dur - 0.05))
                z = zoom * _BASE_ZOOM
                crop = (f"crop=iw/{z:.3f}:ih/{z:.3f}:"
                        f"max(0\\,min(iw-iw/{z:.3f}\\,iw*{cx}-iw/{z:.3f}/2)):"
                        f"max(0\\,min(ih-ih/{z:.3f}\\,ih*{cy}-ih/{z:.3f}/2))")
                part = d / f"cut_{len(parts):02d}.mp4"
                subprocess.run(
                    ["ffmpeg", "-y", "-v", "error", "-ss", f"{t_in:.3f}", "-i", str(clip),
                     "-an", "-t", f"{dur:.3f}",
                     "-vf", f"{crop},scale=1920:1080:flags=lanczos,setsar=1,fps=25,format=yuv420p",
                     "-c:v", "libx264", "-crf", "18", "-video_track_timescale", "12800", str(part)],
                    check=True)
                parts.append(part)
                plan_cuts.append({"role": role, "dur": round(dur, 3)})
            blocks.append({**block, "cuts": plan_cuts})
        (ROOT / f"plan_comic_{style}.json").write_text(
            json.dumps({**PLAN, "blocks": blocks}, ensure_ascii=False, indent=1))
        lst = d / "parts.txt"
        lst.write_text("".join(f"file '{p.name}'\n" for p in parts))
        out = ROOT / f"minute_v13_comic_{style}_cut.mp4"
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
             "-i", audio, "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac",
             "-b:a", "192k", "-shortest", str(out)],
            check=True)
        logger.info("монтаж {} готов: {} планов, {}", style, len(parts), out)


if __name__ == "__main__":
    cmd = sys.argv[1]
    chosen = sys.argv[2:] or list(STYLES)
    if cmd == "stills":
        asyncio.run(stills(chosen))
    elif cmd == "animate":
        # Второй экземпляр заказал бы те же планы ещё раз и списал кредиты дважды.
        lock = open(ROOT / ".animate.lock", "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit("оживление уже идёт в другом процессе")
        asyncio.run(animate(chosen))
    elif cmd == "build":
        build(chosen)
