"""Вклейка головы после липсинка: поиск, выравнивание уровней, маска, надпись.

Всё, что нужно, чтобы положить результат липсинка обратно в общий план и не
получить прямоугольник вокруг лица. Ни одна функция сюда не ходит в сеть —
это чистая арифметика по кадрам, её можно проверять без денег.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from loguru import logger

Box = tuple[int, int, int, int]

# Шрифт надписи на банке. В образе стоит fonts-paratype (PT Sans) и DejaVu,
# на маке — Impact; берём первый существующий, чтобы код жил в обеих средах.
_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/paratype/PTS75F.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Impact.ttf",
)


def _font(size: int):
    from PIL import ImageFont

    for path in _FONT_CANDIDATES:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size)


def _ncc(img, tpl):
    """Нормированная взаимная корреляция через БПФ: где на кадре лежит шаблон."""
    import numpy as np

    h, w = tpl.shape
    height, width = img.shape
    t = tpl - tpl.mean()
    f = np.fft.rfft2(img, s=(height, width))
    g = np.fft.rfft2(t[::-1, ::-1], s=(height, width))
    corr = np.fft.irfft2(f * g, s=(height, width))[h - 1:, w - 1:]
    ii = np.cumsum(np.cumsum(img.astype(np.float64) ** 2, 0), 1)
    ii = np.pad(ii, ((1, 0), (1, 0)))
    energy = ii[h:, w:] - ii[:-h, w:] - ii[h:, :-w] + ii[:-h, :-w]
    score = corr / (np.sqrt(np.maximum(energy, 1e-6)) * np.sqrt((t ** 2).sum()) + 1e-9)
    y, x = np.unravel_index(np.argmax(score), score.shape)
    return float(score[y, x]), int(x), int(y)


# Ниже этого совпадения шаблону верить нельзя: лучше вклеить по мастер-кадру,
# чем промахнуться мимо лица.
MIN_MATCH = 0.45


def locate_head(frame_png: Path, master_png: Path, box: Box, *, search: int = 200) -> Box:
    """Ищет голову на кадре базы шаблоном с мастер-кадра.

    Цепочка накапливает смещение: к третьей реплике камера подъезжает, и рамка,
    прибитая к координатам мастер-кадра, промахивается мимо лица — липсинк
    получает кроп без рта и перестаёт попадать в слова. Поэтому положение ищем
    заново на каждой реплике, с перебором масштаба.

    Область поиска ограничена окрестностью ожидаемого места: без этого шаблон
    однажды нашёлся на диване внизу кадра, и липсинк ушёл мимо лица.
    """
    import numpy as np
    from PIL import Image

    step = 4
    x, y, w, h = box
    master = np.asarray(Image.open(master_png).convert("L"), dtype=np.float64)
    tpl = master[y:y + h, x:x + w][::step, ::step]

    shot_img = Image.open(frame_png).convert("L")
    area = (max(0, x - search), max(0, y - search),
            min(shot_img.width, x + w + search), min(shot_img.height, y + h + search))
    shot = shot_img.crop(area)

    best = (-1.0, 1.0, x, y)
    for scale in [round(v, 3) for v in np.arange(0.85, 1.45, 0.05)]:
        small = np.asarray(
            shot.resize((int(shot.width / step / scale), int(shot.height / step / scale))),
            dtype=np.float64,
        )
        if small.shape[0] <= tpl.shape[0] or small.shape[1] <= tpl.shape[1]:
            continue
        score, sx, sy = _ncc(small, tpl)
        if score > best[0]:
            best = (score, scale, area[0] + int(sx * step * scale),
                    area[1] + int(sy * step * scale))
    score, scale, nx, ny = best
    # Совпадение обязано быть УБЕДИТЕЛЬНЫМ, иначе берём место с мастер-кадра.
    # В режиме pro картинка стала детальнее, шаблон от мастера совпадать перестал,
    # и поиск уехал на грудь: y=343 вместо 28. Рот вклеивался в футболку, а губы
    # героя не двигались весь ролик — ровно то, что увидел заказчик.
    drift = abs(nx - x) + abs(ny - y)
    if score < MIN_MATCH or drift > search:
        logger.warning("headswap: голова не опознана (совпадение {:.2f}, снос {} пикс) — "
                       "беру место с мастер-кадра", score, drift)
        return x, y, w, h
    return nx, ny, int(w * scale), int(h * scale)


def match_levels(seg: Path, synced: Path, box: Box, *, ring: float = 0.18) -> str:
    """Поправка яркости вклейки, строкой фильтра ffmpeg.

    Липсинк перекодирует кроп и возвращает его с другим контрастом — без
    поправки на склейке проступает светлая рамка вокруг лица (заказчик увидел
    её как «квадрат» в кадре).

    Считаем поправку по ПОЯСКУ вдоль края вклейки, а не по всей голове: сойтись
    должен именно шов. По центру разница глазу не видна, а по краю видна сразу.
    """
    import numpy as np

    x, y, w, h = box
    pad = int(min(w, h) * ring)

    def grab(src: Path, vf: str):
        raw = subprocess.run(
            ["ffmpeg", "-v", "error", "-ss", "0.5", "-i", str(src), "-vf", vf,
             "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
            capture_output=True,
        ).stdout
        side = int((len(raw) // 3) ** 0.5)
        return np.frombuffer(raw[:side * side * 3], dtype=np.uint8).reshape(
            side, side, 3).astype(np.float32)

    a = grab(seg, f"crop={w}:{h}:{x}:{y},scale=256:256")
    b = grab(synced, "scale=256:256")

    edge = np.zeros(a.shape[:2], bool)      # поясок: рамка шириной pad по краю
    k_px = max(4, int(256 * pad / max(w, h)))
    edge[:k_px, :] = edge[-k_px:, :] = True
    edge[:, :k_px] = edge[:, -k_px:] = True

    parts = []
    for i, ch in enumerate("rgb"):
        src, dst = b[:, :, i][edge], a[:, :, i][edge]
        k = dst.std() / (src.std() + 1e-6)
        off = dst.mean() - k * src.mean()
        parts.append(f"{ch}='clip(val*{k:.4f}{off:+.2f},0,255)'")
    return "lutrgb=" + ":".join(parts)


def feather_mask(dest: Path, box: Box, *, blur: int, size: tuple[int, int],
                 mouth_only: bool = False) -> Path:
    """Растушёванная маска вклейки — ОВАЛ, а не прямоугольник.

    Прямоугольная маска даже с растушёвкой оставляет прямые края, и на кадре
    проступает светлый «квадрат» вокруг головы. Овал прямых линий не даёт:
    видимость шва по замеру 0.43 против 0.32 у овала.

    `mouth_only` — овал вокруг рта и подбородка вместо всей головы. Липсинк
    меняет только нижнюю треть лица, а возвращали мы в кадр всю голову целиком,
    вместе с фоном за ней: у стены и дыма граница вклейки читалась прямой рамкой
    («квадраты» на языке заказчика). Мелкий овал ложится на кожу, где перепада
    почти нет, и площадь шва падает втрое.
    """
    from PIL import Image, ImageDraw, ImageFilter

    x, y, w, h = box
    if mouth_only:
        # Рот с подбородком: середина по ширине, нижняя треть по высоте.
        mw, mh = int(w * 0.62), int(h * 0.42)
        x, y = x + (w - mw) // 2, y + int(h * 0.52)
        w, h = mw, min(mh, size[1] - y)
    pad = blur // 2
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).ellipse((x + pad, y + pad, x + w - pad, y + h - pad), fill=255)
    mask.filter(ImageFilter.GaussianBlur(blur)).save(dest)
    return dest


def label_png(dest: Path, *, text: str = "WTO", size: int = 64) -> Path:
    """Надпись на банке отдельной картинкой.

    Не drawtext: мелкий текст генеративка не держит, поэтому настоящую надпись
    кладём статичным оверлеем поверх неподвижной банки.
    """
    from PIL import Image, ImageDraw

    if dest.exists():
        return dest
    font = _font(size)
    pad = size
    canvas = Image.new("RGBA", (size * 6, size * 3), (0, 0, 0, 0))
    ImageDraw.Draw(canvas).text(
        (pad, pad), text, font=font, fill=(232, 200, 122, 255),
        stroke_width=2, stroke_fill=(0, 0, 0, 120),
    )
    canvas.crop(canvas.getbbox()).save(dest)
    return dest
