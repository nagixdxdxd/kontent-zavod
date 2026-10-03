#!/usr/bin/env python3
"""Субтитры поверх готового ролика с графикой.

Заказчик 01.10: «субтитры качественно, шрифт приятный, не слишком большой,
чтобы его можно было видеть». Отсюда кегль 44 при 1080p и строго одна строка
за раз — две строки залезли бы на золотую черту под цифрой.

Тайминги берутся пословно из `test_output/minute_v13_words.json`
(scripts: whisper/Scribe по кускам озвучки shot01..shot08, уже со сдвигом на
начало своего блока).
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FFMPEG = "/usr/local/bin/ffmpeg"

# Заказчик 01.10: обычный SF Pro «слишком статичный», нужен мягче. Скруглённый
# SF — единственный мягкий шрифт с рублём: Avenir, Trebuchet, Charter, Georgia и
# Palatino рисуют на месте ₽ пустой квадрат, а он у нас в трёх репликах.
FONT = "/System/Library/Fonts/SFNSRounded.ttf"
WHITE = "0xF2EFE9"
SIZE = 44
# Цифра блока сидит до y=h-170, золотая черта на h-150. Субтитр живёт ниже неё.
BASELINE = 104
MAX_CHARS = 42
MIN_HOLD = 1.0
MAX_HOLD = 4.5
MIN_SHOW = 0.9
LEAD = 0.08
TAIL = 0.25
FADE = 0.12

# Scribe слышит верно, но ё не ставит и берёт прямую речь в кавычки — кавычек
# в кадре по правилам бренда быть не должно.
FIXES = {
    "расчет": "расчёт", "обойдется": "обойдётся", "дешевого": "дешёвого",
    "дешевле": "дешевле", "четырехсот": "четырёхсот", "шестисот": "шестисот",
    "себестоимость": "себестоимость", "зарабатываете": "зарабатываете",
}


def clean(word: str) -> str:
    word = word.replace('"', "").replace("«", "").replace("»", "")
    bare = word.strip(".,:;!?—-")
    fixed = FIXES.get(bare.lower())
    if fixed:
        if bare[:1].isupper():
            fixed = fixed[:1].upper() + fixed[1:]
        word = word.replace(bare, fixed)
    return word


def typography(text: str) -> str:
    """Числа и проценты — как в надписях на экране, а не как их слышит Scribe."""
    text = re.sub(r"\b(\d)(\d{3})\b", r"\1 \2", text)
    text = re.sub(r"(\d)\s*-\s*(\d)", r"\1–\2", text)
    return re.sub(r"(\d)\s*%", r"\1 %", text)


def join_thousands(words: list[dict]) -> list[dict]:
    """«шестьдесят восемь тысяч двести» Scribe пишет как «68 тыс.» + «200».

    Разорванное надвое число — худшее, что может случиться с ключевой цифрой:
    в кадре «68 200 ₽», а в субтитре «68 тыс.» и строкой ниже «200 ₽».
    """
    out: list[dict] = []
    i = 0
    while i < len(words):
        w = words[i]
        bare = w["t"].strip(".,")
        nxt = words[i + 1] if i + 1 < len(words) else None
        if (re.fullmatch(r"\d+", bare) and nxt
                and nxt["t"].strip(".,").lower() in ("тыс", "тысяч", "тысячи")):
            after = words[i + 2] if i + 2 < len(words) else None
            if after and re.match(r"\d{3}\b", after["t"]):
                out.append({**w, "t": f"{bare} {after['t']}", "b": after["b"]})
                i += 3
                continue
            out.append({**w, "t": f"{bare} 000", "b": nxt["b"]})
            i += 2
            continue
        out.append(w)
        i += 1
    return out


def lines(words: list[dict]) -> list[tuple[str, float, float]]:
    """Слова в строки: рвём по концу фразы, иначе по длине.

    Границу блока не пересекаем никогда: у Scribe в конце куска озвучки точки
    нет, и без этого правила конец одной фразы склеивался с началом следующей —
    «дешёвого табака С килограмма обычного».
    """
    words = join_thousands(words)
    out: list[tuple[str, float, float]] = []
    buf: list[dict] = []

    def flush() -> None:
        if not buf:
            return
        text = typography(" ".join(clean(w["t"]) for w in buf).strip())
        if text:
            out.append((text, float(buf[0]["a"]), float(buf[-1]["b"]), buf[0]["block"]))
        buf.clear()

    for word in words:
        probe = len(" ".join(clean(w["t"]) for w in buf + [word]))
        crossing = bool(buf) and word["block"] != buf[-1]["block"]
        if buf and (crossing or probe > MAX_CHARS
                    or float(word["b"]) - float(buf[0]["a"]) > MAX_HOLD):
            flush()
        buf.append(word)
        if clean(word["t"]).endswith((".", "!", "?", ":")):
            flush()
    flush()
    return merge_orphans(out)


def merge_orphans(cues: list) -> list[tuple[str, float, float]]:
    """Обрывок вроде «линейки.» на полсекунды прочесть нельзя — клеим к соседу.

    Клеим только внутри блока: «ВТО:» открывает финальную фразу, и приклеенный
    назад он оказался бы хвостом предыдущей — «аудитории ВТО:».
    """
    out: list[list] = []
    for i, (text, a, b, block) in enumerate(cues):
        short = b - a < MIN_SHOW
        if short and out and out[-1][3] == block \
                and len(out[-1][0]) + len(text) + 1 <= MAX_CHARS + 8:
            out[-1][0] += f" {text}"
            out[-1][2] = b
            continue
        if short and i + 1 < len(cues) and cues[i + 1][3] == block \
                and len(cues[i + 1][0]) + len(text) + 1 <= MAX_CHARS + 8:
            nxt = list(cues[i + 1])
            nxt[0], nxt[1] = f"{text} {nxt[0]}", a
            cues[i + 1] = tuple(nxt)
            continue
        out.append([text, a, b, block])
    # Scribe не ставит точку в конце куска озвучки — дотачиваем сами.
    for cue, nxt in zip(out, out[1:] + [None]):
        if (nxt is None or nxt[3] != cue[3]) and not cue[0].endswith((".", "!", "?")):
            cue[0] = cue[0].rstrip(",:;") + "."
    return [(t, a, b) for t, a, b, _ in out]


def alpha_expr(a: float, b: float) -> str:
    return (f"if(lt(t,{a}),0,"
            f"if(lt(t,{a + FADE}),(t-{a})/{FADE},"
            f"if(lt(t,{b - FADE}),1,"
            f"if(lt(t,{b}),({b}-t)/{FADE},0))))")


def main() -> None:
    words = json.loads((ROOT / "test_output" / "minute_v13_words.json").read_text())
    work = ROOT / "broll" / "_work" / "subs"
    work.mkdir(parents=True, exist_ok=True)

    cues = lines(words)
    chain: list[str] = []
    for i, (text, start, end) in enumerate(cues):
        a = max(0.0, start - LEAD)
        b = max(end + TAIL, a + MIN_HOLD)
        if i + 1 < len(cues):
            b = min(b, cues[i + 1][1] - LEAD - 0.02)
        if b <= a:
            continue
        path = work / f"s{i:03d}.txt"
        path.write_text(text, encoding="utf-8")
        chain.append(
            f"drawtext=expansion=none:fontfile='{FONT}':textfile='{path}':"
            f"fontsize={SIZE}:fontcolor={WHITE}:x=(w-text_w)/2:y=h-{BASELINE}-text_h/2:"
            f"borderw=3:bordercolor=black@0.55:"
            f"shadowcolor=black@0.5:shadowx=2:shadowy=2:"
            f"alpha='{alpha_expr(a, b)}':enable='between(t,{a},{b})'"
        )

    args = sys.argv[1:]
    src = Path(args[0]) if args else ROOT / "minute_v13_live_gfx.mp4"
    if not src.exists():
        sys.exit("сначала broll/build_graphics.py")
    out = Path(args[1]) if len(args) > 1 else ROOT / "minute_v13_subs.mp4"
    proc = subprocess.run([
        FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
        "-vf", ",".join(chain),
        "-c:v", "libx264", "-preset", "medium", "-crf", "18",
        "-c:a", "copy", str(out),
    ], capture_output=True, text=True)
    if proc.returncode != 0:
        sys.exit(proc.stderr[-3000:])
    longest = max(cues, key=lambda c: len(c[0]))
    print(f"готово: {out}  ({len(cues)} реплик, самая длинная {len(longest[0])} знаков)")


if __name__ == "__main__":
    main()
