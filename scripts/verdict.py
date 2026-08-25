"""Приёмка готового ролика замерами: детализация, палитра, стыки, кто говорит.

Глазами ролик всё равно смотреть придётся — замер не заменяет просмотр, он
показывает, ГДЕ смотреть. Каждая цифра здесь соответствует претензии, которую
заказчик уже предъявлял: «с девятнадцатой секунды портится качество»,
«переменчивая палитра», «у левого парня рот закрыт весь ролик».

    python -m scripts.verdict видео.mp4
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import numpy as np

from app.montage.headswap import locate_head
from app.pipelines.dialog import HEAD, MASTER

W, H = 320, 180          # сетка для палитры: мелко, зато быстро
FPS = 12.5               # частота опроса рта: слоги идут ~4 в секунду


def _frames(src: Path, vf: str, w: int, h: int, gray: bool = False) -> np.ndarray:
    fmt = "gray" if gray else "rgb24"
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(src), "-vf", f"{vf},format={fmt}",
         "-f", "rawvideo", "-"], capture_output=True).stdout
    step = w * h * (1 if gray else 3)
    n = len(raw) // step
    shape = (n, h, w) if gray else (n, h, w, 3)
    return np.frombuffer(raw[: n * step], dtype=np.uint8).reshape(shape).astype("float32")


def _cuts(src: Path) -> list[float]:
    """Моменты склеек — по скачку картинки."""
    out = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(src), "-vf",
         "select='gt(scene,0.35)',metadata=print:file=-", "-an", "-f", "null", "-"],
        capture_output=True, text=True).stdout
    return [float(line.split("pts_time:")[1].split()[0])
            for line in out.splitlines() if "pts_time:" in line]


def _duration(src: Path) -> float:
    """Длина ролика из шапки ffmpeg: на маке ffprobe не стоит, а ffmpeg есть."""
    out = subprocess.run(["ffmpeg", "-i", str(src)], capture_output=True, text=True).stderr
    for line in out.splitlines():
        if "Duration:" in line:
            hh, mm, ss = line.split("Duration:")[1].split(",")[0].strip().split(":")
            return int(hh) * 3600 + int(mm) * 60 + float(ss)
    return 0.0


def _sharp(frame: np.ndarray) -> float:
    a = frame
    lap = 4 * a[1:-1, 1:-1] - a[:-2, 1:-1] - a[2:, 1:-1] - a[1:-1, :-2] - a[1:-1, 2:]
    return float(np.abs(lap).var())


def _real_lines(src: Path, at: float) -> int:
    """Сколько строк в кадре НА САМОМ ДЕЛЕ.

    Пиксельный размер врёт: в дешёвом режиме модель отдавала 1080p, в котором
    деталей было как в 400p. Сравниваем кадр сам с собой, ужатым и растянутым
    обратно: на какой высоте резкость почти не падает — столько там и деталей.
    """
    full = _frames(src, f"select='gte(t\\,{at})',scale=960:540", 960, 540, gray=True)[:1]
    if not len(full):
        return 0
    base = _sharp(full[0])
    for lines in (240, 360, 480, 720):
        shrunk = subprocess.run(
            ["ffmpeg", "-v", "error", "-ss", f"{at:.2f}", "-i", str(src), "-frames:v", "1",
             "-vf", f"scale=-2:{lines},scale=960:540,format=gray", "-f", "rawvideo", "-"],
            capture_output=True).stdout
        if len(shrunk) < 960 * 540:
            continue
        got = _sharp(np.frombuffer(shrunk[: 960 * 540], dtype=np.uint8)
                     .reshape(540, 960).astype("float32"))
        if base and got / base > 0.85:
            return lines
    return 1080


def _envelope(src: Path, a: float, b: float, points: int) -> np.ndarray:
    """Громкость по кускам — с чем сверять движение губ."""
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", f"{a:.2f}", "-to", f"{b:.2f}", "-i", str(src),
         "-vn", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"], capture_output=True).stdout
    a16 = np.frombuffer(raw[: len(raw) // 2 * 2], dtype="<i2").astype("float32")
    if len(a16) < points or points < 2:
        return np.zeros(max(points, 1), dtype="float32")
    chunks = np.array_split(a16, points)
    return np.array([float(np.sqrt((c ** 2).mean())) for c in chunks], dtype="float32")


def _corr(x: np.ndarray, y: np.ndarray) -> float:
    if len(x) != len(y) or len(x) < 3 or x.std() < 1e-6 or y.std() < 1e-6:
        return 0.0
    return float(((x - x.mean()) * (y - y.mean())).mean() / (x.std() * y.std()))


def _still_mask(stack: np.ndarray) -> np.ndarray:
    gray = stack @ np.array([0.299, 0.587, 0.114], dtype="float32")
    motion = gray.std(axis=0)
    return motion <= np.quantile(motion, 0.45)


def main(path: str, lengths: list[float] | None = None) -> None:
    src = Path(path)
    dur = _duration(src)
    if lengths:
        # Границы сцен можно передать длинами: когда сцены идут встык и кадр
        # у них общий, автопоиск склеек их честно НЕ находит — а разбирать
        # покадрово всё равно нужно по сценам.
        at, cuts = 0.0, []
        for length in lengths[:-1]:
            at += length
            cuts.append(at)
    else:
        cuts = _cuts(src)
    bounds = [0.0, *cuts, dur]
    print(f"{src.name}: {dur:.1f}с, сцен {len(bounds) - 1}")

    # ── палитра: только по неподвижному фону, иначе меряем людей, а не цвет ──
    grid = _frames(src, f"fps=1/1.5,scale={W}:{H}", W, H)
    mask = _still_mask(grid)
    gray = (grid @ np.array([0.299, 0.587, 0.114], dtype="float32"))
    means = np.array([g[mask].mean() for g in gray])
    stds = np.array([g[mask].std() for g in gray])
    rgb = np.array([[f[:, :, c][mask].mean() for c in range(3)] for f in grid])
    print(f"палитра: яркость {means.min():.1f}–{means.max():.1f} "
          f"(размах {np.ptp(means):.1f}), контраст размах {np.ptp(stds):.1f}, цвет R/G/B размах "
          f"{np.ptp(rgb[:, 0]):.1f}/{np.ptp(rgb[:, 1]):.1f}/{np.ptp(rgb[:, 2]):.1f}")

    # ── детализация по сценам ──
    lines = []
    for a, b in zip(bounds, bounds[1:], strict=False):
        at = min(a + (b - a) / 2, dur - 0.2)
        lines.append(_real_lines(src, at))
    print("детализация по сценам: " + ", ".join(f"{v}p" for v in lines))

    # ── стыки: насколько прыгает фон на склейке ──
    jumps = []
    for t in cuts:
        pair = [_frames(src, f"select='gte(t\\,{max(t + d, 0):.2f})',scale={W}:{H}", W, H, gray=True)
                for d in (-0.08, 0.08)]
        if all(len(p) for p in pair):
            jumps.append(float(np.abs(pair[0][0][mask] - pair[1][0][mask]).mean()))
    if jumps:
        print(f"стыки: скачок сред. {np.mean(jumps):.1f}, макс {max(jumps):.1f}")

    # ── кто говорит: движение рта у левого и у правого ──
    # Рот берём в полном разрешении и с частым шагом: на мелкой сетке и пяти
    # кадрах в секунду слоги просто не видны — речь идёт вчетверо быстрее.
    # Лицо ищем на КАЖДОЙ сцене: камера за ролик уезжает, и рамка от мастера
    # промахивается — по двум разным сеткам замер давал разные ответы.
    tmp = Path("/tmp/verdict_frame.png")
    for a, b in zip(bounds, bounds[1:], strict=False):
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{a + (b - a) / 2:.2f}",
                        "-i", str(src), "-frames:v", "1", str(tmp)], capture_output=True)
        heads = {who: locate_head(tmp, MASTER, box) for who, box in HEAD.items()}
        mouths = {who: (x + int(w * 0.2), y + int(h * 0.55), int(w * 0.6), int(h * 0.45))
                  for who, (x, y, w, h) in heads.items()}
        move, open_up = {}, {}
        for who, (x, y, w, h) in mouths.items():
            mouth = _frames(
                src, f"trim={a:.2f}:{b:.2f},setpts=PTS-STARTPTS,fps={FPS:g},crop={w}:{h}:{x}:{y}",
                w, h, gray=True)
            if len(mouth) < 3:
                continue
            move[who] = float(np.abs(np.diff(mouth, axis=0)).mean())
            # Раскрытие рта, а не межкадровая разница: разница ловит СКОРОСТЬ
            # губ, а громкость идёт вместе с тем, насколько рот открыт. Открытый
            # рот — тёмное пятно, поэтому считаем долю тёмных точек.
            open_up[who] = (mouth <= np.quantile(mouth, 0.15)).mean(axis=(1, 2)).astype("float32")
        if len(move) < 2:
            continue
        who = max(move, key=move.get)
        sync = _corr(open_up[who], _envelope(src, a, b, len(open_up[who])))
        print(f"  сцена {a:5.1f}–{b:5.1f}с: губы левый {move['manager']:.2f} / "
              f"правый {move['owner']:.2f} → говорит {'левый' if who == 'manager' else 'правый'}"
              f", синхрон с голосом {sync:+.2f}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "dialog.mp4",
         [float(v) for v in sys.argv[2:]])
