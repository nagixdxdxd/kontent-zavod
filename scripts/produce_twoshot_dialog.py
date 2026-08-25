"""Single locked TWO-SHOT dialogue — both interlocutors in frame, no scene cuts.

One shared two-shot image is reused for every turn; Speak animates only the
current speaker (prompt-steered, validated by twoshot_motion). Clips share the
identical background, so they concatenate into one continuous shot. Audio comes
from the original wavs (full phrase), video frozen to cover it; tiny dissolves
mask pose jumps; premium gold thesis caption on top.

Run: PYTHONPATH=. HF_API_KEY=… HF_SECRET=… .venv/bin/python scripts/produce_twoshot_dialog.py
"""
import asyncio
import subprocess
import wave
from pathlib import Path

from scripts.produce_dialog_scene import (api_post, fetch, poll, upload)

# Office / meeting-room setting (overrides the hookah-bar SETTING for this two-shot).
SETTING = (
    "in a modern premium corporate meeting room, large floor-to-ceiling glass wall with soft "
    "daylight, minimalist conference table, blurred contemporary office interior behind, "
    "cinematic framing, shallow depth of field, 50mm lens, ultra-detailed, photorealistic, 8k"
)

SRC = Path("test_output/dialog_scene")     # existing wavs t0..t5
OUT = Path("test_output/twoshot_dialog")
OUT.mkdir(parents=True, exist_ok=True)
FINAL = Path("test_output/twoshot_dialog.mp4")

# speaker per turn: A = left ambassador, B = right owner
SPK = ["L", "R", "L", "R", "L", "R"]

THESES = [
    "ЗАПРОС НА ГЛУБИНУ ВКУСА", "ПРОСЯТ ПРЕМИУМ — НЕЧЕГО ДАТЬ", "ПРЕМИУМ ПРОДАЁТСЯ ТЯЖЕЛО",
    "НИЗКАЯ МАРЖА НА КЛАССИКЕ", "WTO — СТАТУС И ВКУС", "РЕШЕНИЕ ПРИНЯТО",
]

TWOSHOT = (
    "Photorealistic cinematic WIDE 16:9 two-shot, locked static camera, both men seated at a "
    "meeting table FACING EACH OTHER in three-quarter profile, making direct eye contact, "
    "engaged in a focused business conversation. LEFT man: confident mature WTO sales "
    "ambassador, short dark hair, neat short beard, dark fitted shirt, turned to his right "
    "toward his partner. RIGHT man: thoughtful mature business partner, short dark hair, "
    "clean-shaven, navy shirt, turned to his left toward the ambassador. Both faces clearly "
    f"visible in three-quarter view, their eyes meeting. {SETTING}"
)

PROMPT = {
    "L": "Only the LEFT man (dark shirt, short beard) speaks, looking directly at his partner; "
         "the RIGHT man listens attentively, looking back at him, calm and still. Both keep eye "
         "contact with each other. Natural lip sync on the left man only, subtle head movement, "
         "locked camera, no other motion.",
    "R": "Only the RIGHT man (navy shirt, clean-shaven) speaks, looking directly at his partner; "
         "the LEFT man listens attentively, looking back at him, calm and still. Both keep eye "
         "contact with each other. Natural lip sync on the right man only, subtle head movement, "
         "locked camera, no other motion.",
}

# Continuous single-frame two-shot: NO freeze-frame holds (they read as the video
# hanging). Turns are back-to-back and joined by a short dissolve only — the picture
# is always either playing or cross-dissolving, never frozen.
XFADE = 0.28
GOLD = "&H0037AFD4"


def wsec(p: Path) -> float:
    with wave.open(str(p)) as w:
        return w.getnframes() / w.getframerate()


def dsec(p: Path) -> float:
    out = subprocess.run(["ffmpeg", "-i", str(p)], capture_output=True, text=True).stderr
    h, m, s = next(l for l in out.splitlines() if "Duration" in l).split(
        "Duration:")[1].split(",")[0].strip().split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def ts(t: float) -> str:
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000); m, cs = divmod(cs, 6000); s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


_img_url = {}


async def image_url() -> str:
    if "u" in _img_url:
        return _img_url["u"]
    p = OUT / "twoshot.jpg"
    if p.exists():
        img = p.read_bytes()
    else:
        js = (await api_post("/v1/text2image/soul", {"params": {
            "prompt": TWOSHOT, "width_and_height": "2048x1152",
            "enhance_prompt": True, "quality": "1080p", "batch_size": 1}}))["id"]
        img = await fetch(await poll(js, "twoshot image"))
        p.write_bytes(img); print("two-shot image generated")
    _img_url["u"] = await upload(img, "image/jpeg")
    return _img_url["u"]


async def make_turn(i: int) -> Path:
    fit = OUT / f"turn_{i}.mp4"
    wav = SRC / f"t{i}.wav"
    alen = wsec(wav)
    if fit.exists():
        print(f"turn {i} cached"); return fit
    raw = OUT / f"turn_{i}_raw.mp4"
    if not raw.exists():
        img_url = await image_url()
        aud_url = await upload(wav.read_bytes(), "audio/x-wav")
        sdur = 5 if alen <= 4.6 else (10 if alen <= 9.6 else 15)
        js = (await api_post("/v1/speak/higgsfield", {"params": {
            "input_image": {"type": "image_url", "image_url": img_url},
            "input_audio": {"type": "audio_url", "audio_url": aud_url},
            "prompt": PROMPT[SPK[i]], "quality": "high", "duration": sdur,
            "enhance_prompt": False, "seed": 42,
        }}))["id"]
        raw.write_bytes(await fetch(await poll(js, f"speak {i}")))
    # Speak renders at 16 fps; a plain -r 25 just duplicates frames unevenly
    # (16 unique + 9 dupes/s) → juddery cadence that reads as the speakers
    # "speeding up" in bursts. Motion-compensated interpolation synthesises real
    # in-between frames for an even 25 fps.
    subprocess.run([
        "ffmpeg", "-y", "-i", str(raw), "-t", f"{alen + 0.10:.3f}",
        "-vf", "scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080,setsar=1,"
               "minterpolate=fps=50:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1",
        "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", str(fit)], check=True, capture_output=True)
    print(f"turn {i} ({SPK[i]}) ready  (audio {alen:.2f}s)")
    return fit


def assemble(clips):
    alen = [wsec(SRC / f"t{i}.wav") for i in range(6)]
    vlen = [dsec(c) for c in clips]
    pdur = list(alen)  # no freeze pads; each turn lasts exactly its phrase
    starts = [sum(pdur[:i]) for i in range(6)]  # hard-cut concat, no overlap

    header = ("[Script Info]\nScriptType: v4.00+\nPlayResX: 1920\nPlayResY: 1080\nWrapStyle: 2\n\n"
              "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
              "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, "
              "Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, "
              "MarginV, Encoding\n"
              f"Style: Thesis,Avenir Next,40,{GOLD},{GOLD},&H00101010,&HA0000000,0,0,0,0,100,100,"
              "7,0,1,1,2,8,80,80,60,204\n\n[Events]\nFormat: Layer, Start, End, Style, Name, "
              "MarginL, MarginR, MarginV, Effect, Text\n")
    ev = []
    for i, th in enumerate(THESES):
        a, b = ts(starts[i] + 0.1), ts(starts[i] + alen[i] - 0.05)
        w = int(len(th) * 27 + 96)           # plate sized to the thesis
        x0, y0, h = 960 - w // 2, 50, 84
        fade = "\\fad(250,200)"
        # Layer 0: solid graphite plate (~70% opaque) — clean premium tag, reads on any bg
        ev.append(f"Dialogue: 0,{a},{b},Thesis,,0,0,0,,"
                  f"{{\\an7\\pos({x0},{y0}){fade}\\1c&H171717&\\1a&H45&\\bord0\\shad0\\p1}}"
                  f"m 12 0 b 0 0 0 0 0 12 l 0 {h-12} b 0 {h} 0 {h} 12 {h} l {w-12} {h} "
                  f"b {w} {h} {w} {h} {w} {h-12} l {w} 12 b {w} 0 {w} 0 {w-12} 0{{\\p0}}")
        # Layer 1: thesis (gold caps) centered on the plate + hairline rule beneath
        ev.append(f"Dialogue: 1,{a},{b},Thesis,,0,0,0,,{{{fade}}}{th}")
        ev.append(f"Dialogue: 1,{a},{b},Thesis,,0,0,0,,"
                  f"{{\\an7\\pos(810,116){fade}\\1c{GOLD}\\bord0\\shad0\\p1}}"
                  f"m 0 0 l 300 0 l 300 2 l 0 2{{\\p0}}")
    ass = OUT / "captions.ass"
    ass.write_text(header + "\n".join(ev) + "\n", encoding="utf-8")

    fc = []
    for i in range(6):
        # only cover the tiny bit where Speak's video is shorter than its audio (~0.1s);
        # no deliberate hold, so nothing freezes.
        deficit = max(0.0, alen[i] - vlen[i])
        vsrc = f"[{i}:v]settb=AVTB,fps=50,format=yuv420p"
        if deficit > 0.02:
            vsrc += f",tpad=stop_duration={deficit:.3f}:stop_mode=clone"
        fc.append(f"{vsrc}[v{i}]")
        fc.append(f"[{6 + i}:a]aresample=44100[a{i}]")
    # hard cut: concatenate straight, no transition at all between turns
    fc.append("".join(f"[v{i}]" for i in range(6)) + "concat=n=6:v=1:a=0[vbase]")
    fc.append("".join(f"[a{i}]" for i in range(6)) + "concat=n=6:v=0:a=1[aout]")
    fc.append(f"[vbase]subtitles={ass}:fontsdir=/System/Library/Fonts[vout]")

    cmd = ["ffmpeg", "-y"]
    for c in clips:
        cmd += ["-i", str(c)]
    for i in range(6):
        cmd += ["-i", str(SRC / f"t{i}.wav")]
    cmd += ["-filter_complex", ";".join(fc), "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", "-r", "50",
            "-c:a", "aac", "-b:a", "192k", str(FINAL)]
    subprocess.run(cmd, check=True)
    print(f"DONE -> {FINAL}  ({starts[-1] + pdur[-1]:.2f}s)")


async def main():
    clips = []
    for i in range(6):
        clips.append(await make_turn(i))
    assemble(clips)


if __name__ == "__main__":
    asyncio.run(main())
