#!/usr/bin/env python3
"""Слой графики поверх смонтированного видеоряда.

Заказчик 30.09: «темы нужно всегда нумеровать, и где идёт речь о цифрах,
обязательно должно быть поле с текстовой строкой». Номер раздела — слева
сверху, цифра — слева снизу, строго над своей стороной сравнения.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FFMPEG = "/usr/local/bin/ffmpeg"

# Знак рубля U+20BD есть только в SF Pro; Arial и Verdana рисуют пустой квадрат.
FONT = "/System/Library/Fonts/SFNS.ttf"
GOLD, WHITE = "0xC9A227", "0xF2EFE9"
# Обычный табак приглушён, ВТО золотом: колонки читаются ещё до того, как
# зритель успел прочесть шапки.
DIM = "0x9A948C"
# Сравнение живёт выше одиночной цифры: ниже идут субтитры (y=h-104).
COMPARE_TOP = 430
COMPARE_SIZE = 76
COL_LEFT, COL_RIGHT = 500, 1420
FADE = 0.3
CHAPTER_HOLD = 3.2
# Низ строки с цифрой и золотая черта под ней — от нижнего края кадра.
VALUE_BOTTOM = 170
RULE_BOTTOM = 150
RISE = 18.0


def value_lines(text: str) -> list[str]:
    """Длинное перечисление через · читается как список, а не как строка."""
    return text.split(" · ")


def value_size(lines: list[str]) -> int:
    """Кегль под самую длинную строку; в несколько строк — мельче."""
    longest = max(len(x) for x in lines)
    if longest <= 12:
        size = 148
    elif longest <= 17:
        size = 116
    elif longest <= 24:
        size = 92
    else:
        size = 64
    return min(size, 84) if len(lines) > 1 else size


def spaced(text: str) -> str:
    """Разрядка: drawtext не умеет letter-spacing, разводим пробелами."""
    return " ".join(text)


def cut_spans(block: dict) -> list[tuple[float, float]]:
    """Границы групп подряд идущих планов одной роли, в таймкодах ролика."""
    spans: list[list[float]] = []
    t = float(block["start"])
    role = None
    for cut in block["cuts"]:
        r = cut.get("role", "wto")
        if r != role:
            spans.append([t, t])
            role = r
        spans[-1][1] = t = t + float(cut["dur"])
    return [(a, b) for a, b in spans]


def cut_bounds(block: dict) -> list[tuple[float, float]]:
    """Границы каждого плана по отдельности, в таймкодах ролика."""
    spans = []
    t = float(block["start"])
    for cut in block["cuts"]:
        spans.append((t, t + float(cut["dur"])))
        t += float(cut["dur"])
    return spans


def alpha_expr(a: float, b: float) -> str:
    return (f"if(lt(t,{a}),0,"
            f"if(lt(t,{a + FADE}),(t-{a})/{FADE},"
            f"if(lt(t,{b - FADE}),1,"
            f"if(lt(t,{b}),({b}-t)/{FADE},0))))")


def draw(txt_file: Path, *, font: str, size: int, color: str, x: str, y: str,
         a: float, b: float, strong: bool = False) -> str:
    # expansion=none обязателен: иначе drawtext разбирает текст как формат, и
    # одиночный «%» съедает строку целиком — молча, без ошибки.
    extra = ("borderw=4:bordercolor=black@0.6:"
             "shadowcolor=black@0.6:shadowx=3:shadowy=4:" if strong else
             "shadowcolor=black@0.55:shadowx=2:shadowy=3:")
    return (f"drawtext=expansion=none:fontfile='{font}':textfile='{txt_file}':"
            f"fontsize={size}:fontcolor={color}:x={x}:y='{y}':"
            f"{extra}"
            f"alpha='{alpha_expr(a, b)}':enable='between(t,{a},{b})'")


def compare_columns(work: Path, n: int, block: dict, overlays: list[str],
                    spans: list[tuple[float, float]], idx: list[int]) -> list[str]:
    """Две колонки: слева обычный табак, справа ВТО, шапки и цифры."""
    end = float(block["end"]) - 0.15
    out: list[str] = []
    for k, (text, title, color, x) in enumerate((
            (overlays[0], "О Б Ы Ч Н Ы Й   Т А Б А К", DIM, COL_LEFT),
            (overlays[1], "В Т О", GOLD, COL_RIGHT))):
        a = spans[idx[k]][0] + 0.25
        f_head = work / f"c{n}_{k}_h.txt"
        f_head.write_text(title)
        out.append(draw(f_head, font=FONT, size=28, color=color,
                        x=f"{x}-text_w/2", y=f"h-{COMPARE_TOP}", a=a, b=end))
        out.append(f"drawbox=x={x - 280}:y=ih-{COMPARE_TOP - 38}:w=560:h={2 + k}:"
                   f"color={color}@0.9:t=fill:"
                   f"enable='between(t,{a + FADE},{end - FADE})'")
        f_val = work / f"c{n}_{k}_v.txt"
        f_val.write_text(text)
        out.append(draw(f_val, font=FONT, size=COMPARE_SIZE, color=color,
                        x=f"{x}-text_w/2", y=f"h-{COMPARE_TOP - 80}",
                        a=a, b=end, strong=True))
    return out


def main() -> None:
    # Необязательно: план, исходник и выход — для других монтажей той же минуты.
    args = sys.argv[1:]
    plan_path = Path(args[0]) if args else ROOT / "broll" / "plan_minute_v13.json"
    plan = json.loads(plan_path.read_text())
    work = ROOT / "broll" / "_work" / "text"
    work.mkdir(parents=True, exist_ok=True)

    chain: list[str] = []
    for n, block in enumerate(plan["blocks"]):
        start, end = float(block["start"]), float(block["end"])

        f_num = work / f"ch{n}_num.txt"
        f_num.write_text(f"{block['n']:02d}")
        f_lab = work / f"ch{n}_lab.txt"
        f_lab.write_text(spaced(block["label"].upper()))
        ch_end = min(start + CHAPTER_HOLD, end)
        chain.append(draw(f_num, font=FONT, size=52, color=GOLD,
                          x="110", y="92", a=start, b=ch_end))
        chain.append(draw(f_lab, font=FONT, size=28, color=WHITE,
                          x="195", y="110", a=start, b=ch_end))
        chain.append(f"drawbox=x=110:y=160:w=300:h=2:color={GOLD}@0.8:t=fill:"
                     f"enable='between(t,{start},{ch_end})'")

        # Цифра висит над своей стороной сравнения: подряд идущие планы одной
        # роли — одна группа. Иначе «23 г — 299 ₽» заезжает на кадры ВТО.
        overlays = block.get("overlay") or []
        if not overlays:
            continue
        spans = cut_spans(block)
        # Блок целиком одной роли (6-й): групп меньше, чем цифр, — тогда цифра
        # висит над своим планом, иначе одна из них переезжает через склейку.
        if len(spans) < len(overlays):
            spans = cut_bounds(block)
        idx = block.get("overlay_group")
        if idx is None and len(spans) == len(overlays):
            idx = list(range(len(overlays)))

        # Заказчик 01.10: «сравнение нужно делать двумя колонками — слева
        # обычный табак, справа по тем же критериям наш». Цифры больше не
        # сменяют друг друга: левая дожидается правую и обе стоят до конца
        # блока, иначе зритель держит первое число в голове.
        if block.get("compare") and len(overlays) == 2 and idx is not None:
            chain.extend(compare_columns(work, n, block, overlays, spans, idx))
            continue

        for k, text in enumerate(overlays):
            if idx is not None:
                a, b = spans[idx[k]]
                a, b = a + 0.25, b - 0.15
            else:
                span_from = start + (end - start) * 0.28
                each = (end - span_from) / len(overlays)
                a = span_from + k * each
                b = a + each
            # Перенос строки внутри textfile ffmpeg рисует отдельным глифом,
            # поэтому каждая строка — свой drawtext со своим отступом снизу.
            lines = value_lines(text)
            size = value_size(lines)
            step = int(size * 1.25)
            for i, line in enumerate(lines):
                f_val = work / f"v{n}_{k}_{i}.txt"
                f_val.write_text(line)
                bottom = VALUE_BOTTOM + (len(lines) - 1 - i) * step
                # Строка встаёт снизу вверх за время проявления: глаз цепляется
                # за движение, а дальше цифра стоит на месте.
                y = (f"h-{bottom}-text_h+{RISE}"
                     f"*(1-min(1\\,max(0\\,(t-{a})/{FADE})))")
                chain.append(draw(f_val, font=FONT, size=size, color=WHITE,
                                  x="110", y=y, a=a, b=b, strong=True))
            # В drawbox h — высота самой рамки, высота кадра здесь только ih.
            chain.append(f"drawbox=x=110:y=ih-{RULE_BOTTOM}:w=300:h=6:"
                         f"color={GOLD}@0.9:t=fill:"
                         f"enable='between(t,{a + FADE},{b - FADE})'")

    src = Path(args[1]) if len(args) > 1 else ROOT / "minute_v13_live.mp4"
    if not src.exists():
        sys.exit("сначала broll/build_cut.py")
    out = Path(args[2]) if len(args) > 2 else ROOT / "minute_v13_live_gfx.mp4"
    proc = subprocess.run([
        FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
        "-vf", ",".join(chain),
        "-c:v", "libx264", "-preset", "medium", "-crf", "18",
        "-c:a", "copy", str(out),
    ], capture_output=True, text=True)
    if proc.returncode != 0:
        sys.exit(proc.stderr[-3000:])
    print(f"готово: {out}")


if __name__ == "__main__":
    main()
