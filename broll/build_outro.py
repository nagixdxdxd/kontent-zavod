#!/usr/bin/env python3
"""Итоговая карточка в конце ролика.

Заказчик 01.10: «в конце ставить итог — ключевые фразы, что нужно сказать или
запомнить». Карточка собирается из последнего кадра ролика: затемнение и
размытие вместо плашки, чтобы финал не выпадал из картинки.

Карточку читает тот же WTO-Mikhail: дубли лежат в `outro0..outro4.mp3`, и
раскладка во времени считается от их длины, а не задаётся числом. Строка
появляется ровно тогда, когда диктор начинает её читать, — иначе зритель
читает одно, а слышит другое.

Заодно это снимает старую претензию: раньше речь шла до последнего кадра и
ролик обрывался на слоге.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FFMPEG = "/usr/local/bin/ffmpeg"

SRC = ROOT / "minute_v13_subs.mp4"
OUT = ROOT / "minute_v13_itog.mp4"

FONT = "/System/Library/Fonts/SFNSRounded.ttf"
GOLD, WHITE = "0xC9A227", "0xF2EFE9"
FADE = 0.35
LEAD = 0.30          # пауза после «Запомни главное»
GAP = 0.22           # пауза между строками
TAIL = 1.3           # воздух после последнего слова

VOICE = ROOT / "test_output" / "mikhail_v4" / "minute_v13"
TITLE = "И Т О Г"
# Строка на экране и её дубль озвучки: текст появляется ровно тогда, когда
# диктор начинает его читать.
LINES = [
    ("8 грамм на чашу — 248 ₽", "outro1"),
    ("Расход втрое меньше", "outro2"),
    ("61 000 ₽ прибыли с танкера", "outro3"),
    ("10–15 % самой платёжеспособной аудитории", "outro4"),
]
INTRO = "outro0"


def duration(path: Path) -> float:
    err = subprocess.run([FFMPEG, "-hide_banner", "-i", str(path)],
                         capture_output=True, text=True).stderr
    h, m, s = err.split("Duration:")[1].split(",")[0].strip().split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def alpha_in(a: float) -> str:
    return f"if(lt(t,{a}),0,if(lt(t,{a + FADE}),(t-{a})/{FADE},1))"


def main() -> None:
    # Необязательно: JSON с src, out, voice, intro, title, lines — итог другого
    # монтажа той же минуты. Без него собирается итог минуты v13.
    global SRC, OUT, VOICE, INTRO, TITLE, LINES
    if len(sys.argv) > 1:
        cfg = json.loads(Path(sys.argv[1]).read_text())
        SRC, OUT, VOICE = Path(cfg["src"]), Path(cfg["out"]), Path(cfg["voice"])
        INTRO, TITLE = cfg["intro"], cfg["title"]
        LINES = [tuple(x) for x in cfg["lines"]]
    if not SRC.exists():
        sys.exit("сначала broll/build_subs.py")
    work = ROOT / "broll" / "_work" / "outro"
    work.mkdir(parents=True, exist_ok=True)

    # Последний кадр: гасим до четверти яркости и размываем — текст поверх
    # читается, а кадр остаётся «своим», не чёрной плашкой.
    still = work / "last.png"
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                    "-sseof", "-0.2", "-i", str(SRC), "-frames:v", "1",
                    "-vf", "gblur=sigma=18,eq=brightness=-0.22:saturation=0.75",
                    str(still)], check=True)

    # Раскладка во времени идёт от длины дублей, а не наоборот: строка обязана
    # появиться вместе со своим словом, иначе зритель читает одно, слышит другое.
    intro = VOICE / f"{INTRO}.mp3"
    starts: list[float] = []
    t = duration(intro) + LEAD
    for _, part in LINES:
        starts.append(t)
        t += duration(VOICE / f"{part}.mp3") + GAP
    hold = t - GAP + TAIL

    chain = []
    f_title = work / "title.txt"
    f_title.write_text(TITLE, encoding="utf-8")
    chain.append(f"drawtext=expansion=none:fontfile='{FONT}':textfile='{f_title}':"
                 f"fontsize=34:fontcolor={GOLD}:x=160:y=196:"
                 f"alpha='{alpha_in(0.2)}'")
    chain.append(f"drawbox=x=160:y=262:w=300:h=3:color={GOLD}@0.9:t=fill:"
                 f"enable='gte(t,0.55)'")
    for i, ((line, _), start) in enumerate(zip(LINES, starts)):
        path = work / f"l{i}.txt"
        path.write_text(line, encoding="utf-8")
        chain.append(
            f"drawtext=expansion=none:fontfile='{FONT}':textfile='{path}':"
            f"fontsize=56:fontcolor={WHITE}:x=160:y={380 + i * 118}:"
            f"borderw=3:bordercolor=black@0.5:"
            f"shadowcolor=black@0.5:shadowx=2:shadowy=3:"
            f"alpha='{alpha_in(max(0.0, start - 0.15))}'")

    voice = work / "voice.mp3"
    parts = [intro] + [VOICE / f"{p}.mp3" for _, p in LINES]
    inputs: list[str] = []
    legs: list[str] = []
    for i, part in enumerate(parts):
        inputs += ["-i", str(part)]
        legs.append(f"[{i}:a]aformat=sample_rates=44100:channel_layouts=mono[a{i}]")
    gaps = [LEAD] + [GAP] * (len(parts) - 2)
    for i, gap in enumerate(gaps):
        legs.append(f"anullsrc=r=44100:cl=mono,atrim=0:{gap},asetpts=N/SR/TB[g{i}]")
    order = "".join(f"[a{i}][g{i}]" for i in range(len(gaps))) + f"[a{len(parts) - 1}]"
    legs.append(f"{order}concat=n={len(parts) + len(gaps)}:v=0:a=1,"
                f"apad=whole_dur={hold:.3f}[out]")
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", *inputs,
                    "-filter_complex", ";".join(legs), "-map", "[out]",
                    "-c:a", "libmp3lame", "-q:a", "2", str(voice)], check=True)

    card = work / "card.mp4"
    subprocess.run([
        FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
        "-loop", "1", "-t", f"{hold:.3f}", "-i", str(still), "-i", str(voice),
        "-vf", ",".join(chain) + ",fps=25,format=yuv420p",
        "-c:v", "libx264", "-preset", "medium", "-crf", "18",
        "-c:a", "aac", "-b:a", "163k", "-ar", "44100", "-ac", "1",
        "-shortest", "-video_track_timescale", "12800", str(card),
    ], check=True)

    listing = work / "concat.txt"
    listing.write_text(f"file '{SRC}'\nfile '{card}'\n", encoding="utf-8")
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "concat", "-safe", "0", "-i", str(listing),
                    "-c", "copy", str(OUT)], check=True)
    print(f"готово: {OUT}  (+{hold:.1f} с итога, озвучка Михаила)")


if __name__ == "__main__":
    main()
