"""Smooth crossfades between the six dialog turns + a single premium thesis caption.

No bottom subtitles. Top tier only: thin, wide-tracked gold caps with a hairline
rule — editorial/luxury look. Turns dissolve into each other (xfade/acrossfade)
so cuts are not abrupt.
"""
import subprocess
import wave
from pathlib import Path

OUT = Path("test_output/dialog_scene")
DST = Path("test_output/dialog_scene_captioned.mp4")
XFADE = 0.5   # fade-to-black duration — happens entirely inside the silent pads
LEAD = 0.5    # silent fade-from-black lead-in (= XFADE: next speaker starts once fully visible)
TAIL = 0.5    # silent fade-to-black tail (= XFADE: starts the instant the phrase ends, no hold)
TRANSITION = "fadeblack"

# short thesis per turn (the only on-screen text)
THESES = [
    "ЗАПРОС НА ГЛУБИНУ ВКУСА",
    "ПРЕМИУМ НЕЧЕМ ЗАКРЫТЬ",
    "ПРЕМИУМ ПРОДАЁТСЯ ТЯЖЕЛО",
    "НИЗКАЯ МАРЖА НА КЛАССИКЕ",
    "WTO — СТАТУС И ВКУС",
    "РЕШЕНИЕ ПРИНЯТО",
]


def dur(p: Path) -> float:
    out = subprocess.run(["ffmpeg", "-i", str(p)], capture_output=True, text=True).stderr
    line = next(l for l in out.splitlines() if "Duration" in l)
    h, m, s = line.split("Duration:")[1].split(",")[0].strip().split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def ts(t: float) -> str:
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def wav_seconds(p: Path) -> float:
    with wave.open(str(p)) as w:
        return w.getnframes() / w.getframerate()


clips = [next(p for p in OUT.glob(f"turn_{i}_*.mp4") if "raw" not in p.name) for i in range(6)]
wavs = [OUT / f"t{i}.wav" for i in range(6)]
vlen = [dur(c) for c in clips]            # lipsync video length
alen = [wav_seconds(w) for w in wavs]     # authoritative phrase length (audio drives timing)
# each padded turn = LEAD silence + full phrase (alen) + TAIL hold
pdur = [LEAD + a + TAIL for a in alen]
# start of padded clip i on the crossfaded timeline:  S_i = sum(pdur[:i]) - i*XFADE
starts = [sum(pdur[:i]) - i * XFADE for i in range(6)]

GOLD = "&H0037AFD4"   # WTO gold  (#D4AF37 -> BGR)

header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Thesis,Avenir Next,40,{g},{g},&H00000000,&H96000000,0,0,0,0,100,100,7,0,1,0,2,8,80,80,84,204
""".format(g=GOLD)

events = "\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"

lines = []
for i, thesis in enumerate(THESES):
    # caption spans the spoken phrase (which sits at LEAD..LEAD+alen inside the padded clip)
    a = ts(starts[i] + LEAD + 0.05)
    b = ts(starts[i] + LEAD + alen[i] + 0.15)
    cx = 960
    ry = 132  # hairline rule y, just under the caption
    lines.append(f"Dialogue: 0,{a},{b},Thesis,,0,0,0,,{{\\fad(450,400)}}{thesis}")
    # hairline gold rule under the text
    rule = (f"{{\\an7\\pos({cx-150},{ry})\\fad(450,400)\\1c{GOLD}\\bord0\\shad0\\p1}}"
            f"m 0 0 l 300 0 l 300 2 l 0 2{{\\p0}}")
    lines.append(f"Dialogue: 0,{a},{b},Thesis,,0,0,0,,{rule}")

ass = OUT / "captions.ass"
ass.write_text(header + events + "\n".join(lines) + "\n", encoding="utf-8")
total = sum(pdur) - 5 * XFADE
print(f"ass -> {ass}  ({len(THESES)} theses, padded+crossfaded total {total:.2f}s)")

# Audio comes from the original wavs (full phrase, never trimmed by Speak); the lipsync
# video is frozen on its last frame to cover the phrase, then both get LEAD/TAIL pads so
# the phrase fully finishes and holds before the dissolve (which lands inside the silence).
ms = int(LEAD * 1000)
fc = []
for i in range(6):
    vstop = max(0.05, (alen[i] - vlen[i]) + TAIL)   # freeze to reach full audio, then hold
    fc.append(
        f"[{i}:v]tpad=start_duration={LEAD}:start_mode=clone:"
        f"stop_duration={vstop:.3f}:stop_mode=clone,settb=AVTB,fps=25,format=yuv420p[v{i}]")
    fc.append(f"[{6 + i}:a]adelay={ms},apad=pad_dur={TAIL},aresample=44100[a{i}]")
vprev = "[v0]"
for i in range(1, 6):
    out = f"[vx{i}]" if i < 5 else "[vbase]"
    fc.append(f"{vprev}[v{i}]xfade=transition={TRANSITION}:duration={XFADE}:offset={starts[i]:.3f}{out}")
    vprev = out
aprev = "[a0]"
for i in range(1, 6):
    out = f"[ax{i}]" if i < 5 else "[aout]"
    fc.append(f"{aprev}[a{i}]acrossfade=d={XFADE}{out}")
    aprev = out
fc.append(f"[vbase]subtitles={ass}:fontsdir=/System/Library/Fonts[vout]")

cmd = ["ffmpeg", "-y"]
for c in clips:
    cmd += ["-i", str(c)]
for w in wavs:
    cmd += ["-i", str(w)]
cmd += ["-filter_complex", ";".join(fc),
        "-map", "[vout]", "-map", "[aout]",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", "-r", "25",
        "-c:a", "aac", "-b:a", "192k", str(DST)]
subprocess.run(cmd, check=True)
print(f"DONE -> {DST}")
