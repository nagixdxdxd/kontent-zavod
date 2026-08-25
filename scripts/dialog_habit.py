"""Новый диалог: возражение «Гости привыкли к обычному табаку».

Сценарий взят не с потолка, а из базы знаний заказчика
(`notes/sales-knowledge-base/05-rabota-s-vozrazheniyami.md`): провокация про
«покурить дома или приехать через весь город», шкала крепости 2–9, мастер как
эксперт, а не забивщик.

Движок — Doitong через живую сессию браузера. Рецепт склейки уже проверен в
`scripts/objection_doitong.py`: их omni-human оживляет ОДНО лицо и выбрать какое
нельзя, поэтому в кадр модели отдаём ровно одного человека (половину кадра), а
обратно вклеиваем только голову с плечами на неподвижную подложку.

Стиль кадра — документальная фотография вместо кино-грейда: ровный дневной свет
из окна, кожа с порами и щетиной, никакого бьюти-сглаживания и teal-orange.

    python -m scripts.dialog_habit still     # 4 кандидата кадра, выбор по резкости
    python -m scripts.dialog_habit boxes     # рамки голов — смотреть глазами
    python -m scripts.dialog_habit voice     # озвучка eleven_v3
    python -m scripts.dialog_habit run [N]
    python -m scripts.dialog_habit assemble
"""
from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path

import httpx
import numpy as np

from app.integrations.doitong import Doitong
from scripts.objection_bench import ROOT, dur, sh

OUT = ROOT / "test_output" / "dialog_habit"
RAW = OUT / "raw"
VOICE = OUT / "voice"
BASE = OUT / "base.png"
LOGO = ROOT / "assets" / "wto_logo.png"

BASE_W, BASE_H = 1920, 1080

TURNS = [
    {
        "who": "owner",
        "text": "[skeptical] Слушай, я тебя понял. Но гости привыкли к обычному табаку. "
                "[pause] Им не нужен никакой экстракт.",
    },
    {
        "who": "manager",
        "text": "[calm] Скажите... вы хотите предлагать то, что гость может покурить дома? "
                "[pause] Или то, ради чего он поедет к вам через весь город?",
    },
    {
        "who": "owner",
        "text": "[dismissive] Красиво говоришь. Только у меня в зале обычные ребята сидят, "
                "а не ценители.",
    },
    {
        "who": "manager",
        "text": "[firmly] Так и я не про ценителей. [pause] У Вэ-Тэ-О шкала крепости "
                "от двух до девяти. Один бренд — и хрупкой девушке, и тому, кто просит покрепче.",
    },
    {
        "who": "owner",
        "text": "[thoughtful] И что, мастер это вывезет? У меня толковый один.",
    },
    {
        "who": "manager",
        "text": "[confident] Вывезет. Мы даём технологическую карту и обучение. [pause] "
                "Мастер, который умеет раскрыть экстракт, переходит в высшую лигу. "
                "А вы продаёте уже не дым, а компетенцию.",
    },
]

VOICES = {"manager": "ELEVENLABS_VOICE_ID_AMBASSADOR", "owner": "ELEVENLABS_VOICE_ID_PARTNER"}
V3 = {"manager": {"stability": 0.40, "style": 0.55, "similarity_boost": 0.80,
                  "use_speaker_boost": True},
      "owner": {"stability": 0.35, "style": 0.65, "similarity_boost": 0.80,
                "use_speaker_boost": True}}

# Реализм задаётся отказом от киношных приёмов: никакого teal-orange, боке-шаров
# и глянца. Лица ОБЯЗАНЫ смотреть в камеру на три четверти — на профиле липсинк
# перестаёт цепляться за голос (0.036 против 0.38, проверено).
STILL_PROMPT = (
    "Candid documentary photograph taken inside a real hookah lounge in the evening. "
    "Two men sit facing each other at a low dark wooden table. On the table between them "
    "stands a tall polished hookah with a coal tray and a coiled hose lying beside it, "
    "two small glasses of black tea, and one small matte black cylindrical tin, unbranded. "
    "Behind them: deep buttoned velvet lounge sofas, low warm lamps, a shelf with rows of "
    "hookah bowls and glass flasks, heavy dark curtains, faint smoke haze in the air. "
    "LEFT: a man about 30, short dark hair, light stubble, plain grey shirt, forearms on "
    "the table. RIGHT: a man about 50, grey-streaked beard, dark green shirt, arms loosely "
    "folded. Both men are turned three quarters TOWARD THE CAMERA, faces clearly visible "
    "and evenly lit, only their eyes glance at each other, neither in profile. "
    "Shot on a full frame camera, 85mm lens at f2.8, locked tripod, eye level, available "
    "warm tungsten light, unretouched skin with visible pores and stubble, natural skin "
    "tones, muted realistic colors, background softly out of focus. "
    "No beauty filter, no glamour retouching, no heavy color grading, no teal and orange "
    "grade, no colored neon, no lens flare, no bokeh balls, no text, no logos, no watermark."
)

# Заполняются после `boxes` — рамки головы с плечами в координатах подложки.
# Низ рамки держать выше рук: иначе рука сложится из двух версий и даст
# полупрозрачные двойные пальцы на мягком стыке.
CROP_HEAD: dict[str, tuple[int, int, int, int]] = {
    "manager": (300, 100, 520, 620),
    "owner": (1210, 110, 520, 620),
}
HEAD_BLUR = 30

# Совмещаем по НЕПОДВИЖНОМУ ФОНУ, а не по голове: модель не просто приближает
# план, она переставляет самого человека — тело совпадает, голова уезжает на
# 130 пикселей, и вклейка по голове стирает лицо. Фон же остаётся на месте.
# Области выбраны фактурные (рама окна, полки): на голом бетоне корреляции
# не за что зацепиться.
ALIGN_REF = {"manager": (20, 80, 260, 800), "owner": (1700, 100, 200, 560)}

# Второй заход на общий план: в модель уходит ТЕСНЫЙ КВАДРАТ ПО ЛИЦУ, а не
# половина кадра. Половину она перекомпоновывала целиком (переставляла человека,
# голова уезжала на 130 px); в тесном кропе переставлять нечего — это тот же
# приём, что работает в app/integrations/twoshot.py на Higgsfield.
FACE = {"manager": (255, 165, 470, 470), "owner": (1245, 165, 470, 470)}
FACE_BLUR = 36
RAW_FACE = OUT / "raw_face"
# Шов ведём по бетонной колонне в центре — там нет ни ламп, ни предметов,
# которые модель могла бы перерисовать по-своему.
SEAM_BLUR = 60
HALF = {"manager": 0, "owner": BASE_W // 2}


def sharpness(img: Path) -> float:
    """Дисперсия лапласиана: кандидатов на подложку отбираем замером, а не на глаз.
    По прошлым прогонам забракованный кадр давал 156, рабочие 299–582."""
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(img), "-vf", f"scale={BASE_W}:{BASE_H},format=gray",
         "-frames:v", "1", "-f", "rawvideo", "-"], capture_output=True).stdout
    f = np.frombuffer(raw, dtype=np.uint8).reshape(BASE_H, BASE_W).astype(np.float32)
    lap = (f[2:, 1:-1] + f[:-2, 1:-1] + f[1:-1, 2:] + f[1:-1, :-2] - 4 * f[1:-1, 1:-1])
    return float(lap.var())


async def cmd_still(count: int = 4) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    async with Doitong() as agent:
        before = await agent.credits()
        ids = await agent.image(STILL_PROMPT, aspect="16:9", resolution="2K", count=count)
        best: tuple[float, Path] | None = None
        for n, pid in enumerate(ids):
            node = await agent.wait_picture(pid)
            cand = OUT / "cand" / f"{n:02d}.png"
            await agent.download(node["_url"], cand)
            score = sharpness(cand)
            print(f"  кандидат {n}: {node.get('width')}×{node.get('height')}  резкость {score:.0f}")
            if best is None or score > best[0]:
                best = (score, cand)
        sh("ffmpeg", "-y", "-v", "error", "-i", str(best[1]),
           "-vf", f"scale={BASE_W}:{BASE_H}", "-frames:v", "1", str(BASE))
        print(f"  ✓ подложка {BASE.relative_to(ROOT)} (резкость {best[0]:.0f})")
        print(f"  списано кредитов: {before - await agent.credits()}")


def cmd_boxes() -> None:
    draw = ",".join(f"drawbox=x={x}:y={y}:w={w}:h={h}:color={c}@1:t=5"
                    for c, (x, y, w, h) in zip(("cyan", "lime"), CROP_HEAD.values(), strict=True))
    dest = OUT / "_boxes.jpg"
    sh("ffmpeg", "-y", "-v", "error", "-i", str(BASE), "-vf", draw, "-q:v", "2", str(dest))
    print(f"  ✓ {dest.relative_to(ROOT)} — рамки обязаны накрывать головы и не доставать до рук")


async def cmd_voice() -> None:
    from app.config import settings  # noqa: PLC0415

    VOICE.mkdir(parents=True, exist_ok=True)
    async with httpx.AsyncClient(timeout=180, proxy=settings.elevenlabs_proxy or None) as c:
        for i, t in enumerate(TURNS):
            wav = VOICE / f"{i:02d}_{t['who']}.wav"
            if wav.exists():
                print(f"  = {wav.name} ({dur(wav):.1f}s)")
                continue
            voice_id = getattr(settings, VOICES[t["who"]].lower(), "") or ""
            r = await c.post(
                f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
                headers={"xi-api-key": settings.elevenlabs_api_key, "Accept": "audio/mpeg"},
                json={"text": t["text"], "model_id": "eleven_v3",
                      "voice_settings": V3[t["who"]]})
            if r.status_code >= 300:
                raise SystemExit(f"eleven_v3 {r.status_code}: {r.text[:200]}")
            mp3 = wav.with_suffix(".mp3")
            mp3.write_bytes(r.content)
            sh("ffmpeg", "-y", "-v", "error", "-i", str(mp3), "-ar", "16000", "-ac", "1", str(wav))
            mp3.unlink()
            print(f"  ✓ {wav.name} ({dur(wav):.1f}s)")


def _ncc(img: np.ndarray, tpl: np.ndarray) -> tuple[float, int, int]:
    """Нормированная взаимная корреляция через БПФ: где шаблон лёг лучше всего."""
    h, w = tpl.shape
    H, W = img.shape
    t = tpl - tpl.mean()
    f = np.fft.rfft2(img, s=(H, W))
    g = np.fft.rfft2(t[::-1, ::-1], s=(H, W))
    corr = np.fft.irfft2(f * g, s=(H, W))[h - 1:, w - 1:]
    # локальная энергия окна — иначе пик уезжает в самое светлое место
    ii = np.cumsum(np.cumsum(img.astype(np.float64) ** 2, 0), 1)
    ii = np.pad(ii, ((1, 0), (1, 0)))
    energy = (ii[h:, w:] - ii[:-h, w:] - ii[h:, :-w] + ii[:-h, :-w])
    score = corr / (np.sqrt(np.maximum(energy, 1e-6)) * np.sqrt((t ** 2).sum()) + 1e-9)
    y, x = np.unravel_index(np.argmax(score), score.shape)
    return float(score[y, x]), int(x), int(y)


def align(clip: Path, who: str, ref: tuple[int, int, int, int] | None = None
          ) -> tuple[float, int, int]:
    """Ищет, как лечь ролику модели на подложку: (масштаб, сдвиг X, сдвиг Y).

    omni-human перекадрирует вход — на этом кадре он приблизил план так, что
    голова уехала на 130 пикселей и вклейка стёрла лицо. Поэтому положение
    измеряем по самой картинке, а не считаем, что модель вернула что дали.
    """
    from PIL import Image  # noqa: PLC0415

    k = 4  # считаем на четверти разрешения: быстрее и устойчивее к шуму
    x, y, w, h = ref or ALIGN_REF[who]
    base = np.asarray(Image.open(BASE).convert("L").resize((BASE_W // k, BASE_H // k)),
                      dtype=np.float64)
    tpl = base[y // k:(y + h) // k, x // k:(x + w) // k]

    png = clip.with_suffix(".probe.png")
    sh("ffmpeg", "-y", "-v", "error", "-ss", "0.2", "-i", str(clip), "-frames:v", "1", str(png))
    shot = Image.open(png).convert("L")
    png.unlink()

    best = (-1.0, 1.0, 0, 0)
    for scale in np.arange(0.18, 1.15, 0.02):
        side = int(shot.width * scale) // k
        if side < tpl.shape[1] + 4 or side * shot.height // shot.width < tpl.shape[0] + 4:
            continue
        small = np.asarray(shot.resize((side, int(side * shot.height / shot.width))),
                           dtype=np.float64)
        score, sx, sy = _ncc(small, tpl)
        if score > best[0]:
            best = (score, float(scale), sx, sy)
    _, scale, sx, sy = best
    # сдвиг: куда положить левый верхний угол ролика в координатах подложки
    return scale, x - sx * k, y - sy * k


def head_mask(who: str) -> Path:
    """Маска на половину кадра со стороны говорящего, стык растушёван по колонне."""
    p = OUT / "mask" / f"{who}.png"
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        # Белое поле заводим за внешние границы, чтобы размылся только внутренний край.
        x = -SEAM_BLUR * 3 if who == "manager" else BASE_W // 2
        sh("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
           f"color=c=black:s={BASE_W}x{BASE_H}", "-vf",
           f"drawbox=x={x}:y={-SEAM_BLUR * 3}:w={BASE_W // 2 + SEAM_BLUR * 3}:"
           f"h={BASE_H + SEAM_BLUR * 6}:color=white:t=fill,gblur=sigma={SEAM_BLUR}",
           "-frames:v", "1", str(p))
    return p


def levels(clip: Path, who: str, scale: float, dx: int, dy: int,
           ref_face: bool = True) -> str:
    """Поправка цвета, посчитанная ровно по той области, которая будет вклеена.

    Модель возвращает кроп перекрашенным (замерено +8% яркости, −8% контраста),
    и без поправки вклеенная голова светится на фоне подложки.
    """
    from PIL import Image  # noqa: PLC0415

    x, y, w, h = FACE[who] if ref_face else ALIGN_REF[who]
    b = np.asarray(Image.open(BASE).convert("RGB").crop((x, y, x + w, y + h)),
                   dtype=np.float32)

    png = clip.with_suffix(".lv.png")
    sh("ffmpeg", "-y", "-v", "error", "-ss", "0.2", "-i", str(clip), "-frames:v", "1", str(png))
    shot = Image.open(png).convert("RGB")
    shot = shot.resize((int(shot.width * scale), int(shot.height * scale)))
    c = np.asarray(shot.crop((x - dx, y - dy, x - dx + w, y - dy + h)), dtype=np.float32)
    png.unlink()

    parts = []
    for i, ch in enumerate("rgb"):
        a = b[:, :, i].std() / (c[:, :, i].std() + 1e-6)
        off = b[:, :, i].mean() - a * c[:, :, i].mean()
        parts.append(f"{ch}='clip(val*{a:.4f}{off:+.2f},0,255)'")
    return "lutrgb=" + ":".join(parts)


def compose(clip: Path, who: str, dest: Path) -> None:
    """Кладёт ролик модели на подложку, предварительно совместив его по картинке."""
    scale, dx, dy = align(clip, who)
    width = int(round(_width(clip) * scale))
    print(f"    совмещение: масштаб {scale:.3f}, сдвиг {dx:+d}/{dy:+d}")
    sh("ffmpeg", "-y", "-v", "error", "-loop", "1", "-i", str(BASE), "-i", str(clip),
       "-i", str(head_mask(who)), "-f", "lavfi", "-i",
       f"color=c=black@0:s={BASE_W}x{BASE_H}:r=25",
       "-filter_complex",
       f"[3:v]format=rgba[canvas];"
       f"[1:v]scale={width}:-2,{levels(clip, who, scale, dx, dy)},"
       f"setpts=PTS-STARTPTS,format=rgba[o];"
       f"[canvas][o]overlay=x={dx}:y={dy}:shortest=1[layer];"
       f"[2:v]format=gray[m];[layer][m]alphamerge[oa];"
       f"[0:v][oa]overlay=0:0:shortest=1",
       "-r", "25", "-c:v", "libx264", "-pix_fmt", "yuv420p",
       "-preset", "medium", "-an", str(dest))


def _width(clip: Path) -> int:
    out = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(clip)],
                         capture_output=True, text=True).stderr
    for part in out.split():
        if "x" in part and part.replace("x", "").replace(",", "").isdigit():
            return int(part.split("x")[0])
    raise SystemExit(f"не понял размер {clip}")


def cmd_recompose() -> None:
    """Пересобирает склейки из уже оплаченных роликов. Кредитов не тратит."""
    for i, t in enumerate(TURNS):
        clip = RAW / f"{i:02d}.mp4"
        if not clip.exists():
            continue
        dest = OUT / "turns" / f"{i:02d}_{t['who']}.mp4"
        compose(clip, t["who"], dest)
        print(f"  ✓ реплика {i:02d} ({t['who']})  {dur(dest):.1f}s")


async def cmd_run(limit: int | None = None) -> None:
    RAW.mkdir(parents=True, exist_ok=True)
    async with Doitong() as agent:
        before = await agent.credits()
        print(f"кредитов до прогона: {before}")
        for i, t in enumerate(TURNS[:limit] if limit else TURNS):
            who = t["who"]
            comp = OUT / "turns" / f"{i:02d}_{who}.mp4"
            if comp.exists():
                print(f"  = реплика {i:02d} уже есть")
                continue
            half = OUT / "turns" / f"{i:02d}_{who}_in.png"
            half.parent.mkdir(parents=True, exist_ok=True)
            sh("ffmpeg", "-y", "-v", "error", "-i", str(BASE), "-vf",
               f"crop={BASE_W // 2}:{BASE_H}:{HALF[who]}:0", "-frames:v", "1", str(half))

            clip = RAW / f"{i:02d}.mp4"
            if not clip.exists():
                await agent.run(half, VOICE / f"{i:02d}_{who}.wav", clip)

            compose(clip, who, comp)
            print(f"  ✓ реплика {i:02d} ({who})  {dur(comp):.1f}s")
        print(f"списано кредитов: {before - await agent.credits()}")


def face_mask(who: str) -> Path:
    p = OUT / "mask" / f"face_{who}.png"
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        x, y, w, h = FACE[who]
        # Рамку внутрь на величину размытия: край маски обязан лежать ВНУТРИ
        # сгенерированного квадрата, иначе по границе полезет подложка.
        i = FACE_BLUR
        sh("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
           f"color=c=black:s={BASE_W}x{BASE_H}", "-vf",
           f"drawbox=x={x + i}:y={y + i}:w={w - 2 * i}:h={h - 2 * i}:color=white:t=fill,"
           f"gblur=sigma={FACE_BLUR}", "-frames:v", "1", str(p))
    return p


def compose_face(clip: Path, who: str, dest: Path) -> None:
    """Вклеивает говорящее лицо из тесного кропа обратно в общий план."""
    scale, dx, dy = align(clip, who, FACE[who])
    width = int(round(_width(clip) * scale))
    print(f"    совмещение: масштаб {scale:.3f}, сдвиг {dx:+d}/{dy:+d}")
    sh("ffmpeg", "-y", "-v", "error", "-loop", "1", "-i", str(BASE), "-i", str(clip),
       "-i", str(face_mask(who)), "-f", "lavfi", "-i",
       f"color=c=black@0:s={BASE_W}x{BASE_H}:r=25", "-filter_complex",
       f"[3:v]format=rgba[canvas];"
       f"[1:v]scale={width}:-2,{levels(clip, who, scale, dx, dy)},"
       f"setpts=PTS-STARTPTS,format=rgba[o];"
       f"[canvas][o]overlay=x={dx}:y={dy}:shortest=1[layer];"
       f"[2:v]format=gray[m];[layer][m]alphamerge[oa];"
       f"[0:v][oa]overlay=0:0:shortest=1",
       "-r", "25", "-c:v", "libx264", "-pix_fmt", "yuv420p",
       "-preset", "medium", "-an", str(dest))


async def cmd_faces(limit: int | None = None) -> None:
    """Общий план: в модель уходит квадрат по лицу, обратно вклеивается лицо."""
    RAW_FACE.mkdir(parents=True, exist_ok=True)
    async with Doitong() as agent:
        before = await agent.credits()
        print(f"кредитов до прогона: {before}")
        for i, t in enumerate(TURNS[:limit] if limit else TURNS):
            who = t["who"]
            comp = OUT / "shots" / f"{i:02d}_{who}.mp4"
            comp.parent.mkdir(parents=True, exist_ok=True)
            if comp.exists():
                print(f"  = реплика {i:02d} уже есть")
                continue
            x, y, w, h = FACE[who]
            square = RAW_FACE / f"{i:02d}_in.png"
            sh("ffmpeg", "-y", "-v", "error", "-i", str(BASE), "-vf",
               f"crop={w}:{h}:{x}:{y},scale=960:960", "-frames:v", "1", str(square))
            clip = RAW_FACE / f"{i:02d}.mp4"
            if not clip.exists():
                await agent.run(square, VOICE / f"{i:02d}_{who}.wav", clip)
            compose_face(clip, who, comp)
            print(f"  ✓ реплика {i:02d} ({who})  {dur(comp):.1f}s")
        print(f"списано кредитов: {before - await agent.credits()}")


def cmd_reface() -> None:
    """Пересобирает общий план из уже оплаченных роликов. Кредитов не тратит."""
    for i, t in enumerate(TURNS):
        clip = RAW_FACE / f"{i:02d}.mp4"
        if not clip.exists():
            continue
        dest = OUT / "shots" / f"{i:02d}_{t['who']}.mp4"
        compose_face(clip, t["who"], dest)
        print(f"  ✓ реплика {i:02d} ({t['who']})  {dur(dest):.1f}s")


def cmd_cuts() -> None:
    """Собирает диалог восьмёркой: план — контрплан, как снимают разговор в кино.

    Вклейка в общий план на этом движке невозможна: omni-human отдаёт квадрат в
    СВОЁМ кадрировании и переставляет человека внутри кадра. Проверено трижды —
    по голове (лицо стёрлось), по половине кадра (шов и чёрные поля), с
    совмещением по фону (квадрат не покрывает кадр по высоте). Зато сам крупный
    план он рисует чисто, а план-контрплан — нормальная киноязыковая форма,
    к тому же режет мёртвого слушателя, который в общем плане просто застыл.
    """
    cuts = OUT / "cuts"
    cuts.mkdir(parents=True, exist_ok=True)
    made = []
    for i, t in enumerate(TURNS):
        clip = RAW / f"{i:02d}.mp4"
        if not clip.exists():
            continue
        dest = cuts / f"{i:02d}_{t['who']}.mp4"
        # Квадрат 1440×1440 → 16:9 с запасом над головой, затем 1080p.
        # Зеркалить никого не надо: модель сохранила посадку из подложки, и
        # взгляды уже встречные — менеджер смотрит вправо, собственник влево.
        flip = ""
        sh("ffmpeg", "-y", "-v", "error", "-i", str(clip), "-vf",
           f"crop=1440:810:0:100,{flip}scale={BASE_W}:{BASE_H}:flags=lanczos,setsar=1",
           "-r", "25", "-c:v", "libx264", "-preset", "medium", "-crf", "19",
           "-pix_fmt", "yuv420p", "-an", str(dest))
        made.append(dest)
        print(f"  ✓ план {i:02d} ({t['who']})  {dur(dest):.1f}s")
    if not made:
        print("  ! роликов нет")
        return
    lst = OUT / "_cuts_audio.txt"
    lst.write_text("".join(f"file '{VOICE / p.name.replace('.mp4', '.wav')}'\n" for p in made))
    cat = OUT / "voice_full.wav"
    sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
       "-ar", "16000", "-ac", "1", str(cat))
    vl = OUT / "_cuts_video.txt"
    vl.write_text("".join(f"file '{p}'\n" for p in made))
    out = OUT / "DIALOG_HABIT_CUTS.mp4"
    sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(vl),
       "-i", str(cat), "-r", "25", "-c:v", "libx264", "-preset", "medium", "-crf", "19",
       "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-shortest", str(out))
    print(f"  ✓ {out.relative_to(ROOT)}  {dur(out):.1f}s")


def cmd_assemble() -> None:
    # shots — общий план с вклейкой лица (основной), turns — старые попытки.
    src = OUT / "shots" if (OUT / "shots").exists() else OUT / "turns"
    clips = sorted(src.glob("[0-9]*.mp4"))
    if not clips:
        print("  ! реплик нет")
        return
    lst = OUT / "_audio.txt"
    lst.write_text("".join(f"file '{VOICE / p.name.replace('.mp4', '.wav')}'\n" for p in clips))
    cat = OUT / "voice_full.wav"
    sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
       "-ar", "16000", "-ac", "1", str(cat))
    vl = OUT / "_video.txt"
    vl.write_text("".join(f"file '{p}'\n" for p in clips))
    out = OUT / "DIALOG_HABIT_TWOSHOT.mp4"
    sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(vl),
       "-i", str(cat), "-r", "25", "-c:v", "libx264", "-preset", "medium", "-crf", "19",
       "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-shortest", str(out))
    print(f"  ✓ {out.relative_to(ROOT)}  {dur(out):.1f}s")


if __name__ == "__main__":
    sys.stdout.reconfigure(line_buffering=True)
    cmd = sys.argv[1] if len(sys.argv) > 1 else "still"
    arg = int(sys.argv[2]) if len(sys.argv) > 2 else None
    if cmd == "still":
        asyncio.run(cmd_still(arg or 4))
    elif cmd == "voice":
        asyncio.run(cmd_voice())
    elif cmd == "run":
        asyncio.run(cmd_run(arg))
    elif cmd == "boxes":
        cmd_boxes()
    elif cmd == "recompose":
        cmd_recompose()
    elif cmd == "cuts":
        cmd_cuts()
    elif cmd == "reface":
        cmd_reface()
    elif cmd == "faces":
        asyncio.run(cmd_faces(arg))
    elif cmd == "assemble":
        cmd_assemble()
    else:
        raise SystemExit("использование: still | boxes | voice | run [N] | assemble")
