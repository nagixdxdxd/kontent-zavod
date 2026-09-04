"""Формат «диалог»: общий план, оба героя в кадре, реплики идут одной сценой.

Эталон — `test_output/dialog_solo/DIALOG_FLOW.mp4`. Двое сидят на диване в
кальянной лицом в кадр, между ними на столе банка WTO, реплики режутся встык,
фон и дым не откатываются на склейках.

Как это собрано и почему именно так (каждый пункт — след от грабель):
  · мизансцена: оба РАЗВЁРНУТЫ К КАМЕРЕ, переглядываются только глазами. На
    профиле липсинк разваливается — связь правки рта с голосом 0.036 против
    0.38 на лице в камеру;
  · сцены генерятся ЦЕПОЧКОЙ: стартовый кадр реплики — хвост предыдущего
    БАЗОВОГО клипа, выправленный по яркости мастера. От одного эталонного кадра
    поза сбрасывается на каждом стыке и человек «телепортируется» обратно, а
    если брать хвост уже собранной сцены, в цепочку попадают потери липсинка и
    перекодирования: за восемь реплик картинка глохла с 77 до 64 по яркости и
    покрывалась квадратами (замер по ролику задачи 23);
  · очередь нужна ТОЛЬКО базовым клипам. Липсинк и вклейка от соседних реплик
    не зависят и считаются параллельно, не дожидаясь конца цепочки;
  · липсинк идёт по КРОПУ головы говорящего и вклеивается обратно: выбрать
    лицо в общем плане моделью нельзя, она держится за одно и то же;
  · молчащий получает СВОЙ проход липсинка с дорожкой тишины. Промтом его рот
    не удержать: три дубля подряд давали то чистый результат, то говорящего
    слушателя. Тишина закрывает рот принудительно;
  · банку никто не трогает, а надпись WTO кладётся статичным оверлеем: мелкий
    текст генеративка размывает на любом движении.

Мастер-кадр лежит в `assets/dialog_wide.png`, и все координаты ниже измерены
по нему. Он же держит одинаковый каст во всех роликах.
"""
from __future__ import annotations

import asyncio
from html import escape
import json
from pathlib import Path

import httpx
from loguru import logger

from app import voice
from app.agents.dialog import Turn, make_dialog
from app.config import settings
from app.db.models import Asset, AssetKind, Task, TaskStatus
from app.db.session import get_session
from app.integrations import higgsfield_mcp, media, replicate
from app.montage.ffmpeg import probe, run_bytes, run_checked
from app.montage.headswap import Box, feather_mask, label_png, locate_head, match_levels
from app.pipelines import dialog_shots
from app.pipelines.status import mark
from app.pipelines.steps import step_mark_review, step_transcribe
from app.pipelines.story import _human, hold_for_review
from app.publish.deliver import prepare as prepare_send
from app.publish.progress import notify, send_render
from app.publish.telegram_channel import notify_publish, prepare_publish_parts
from app.quiz import ensure_test
from app.storage.s3 import storage
from app.voices import cast

FPS = 24
SIZE = (1920, 1080)
# Каталог задачи ПОСТОЯННЫЙ: база, липсинк и собранные сцены стоят денег, и
# перезапуск после падения обязан продолжить с той реплики, на которой встали.
WORK_ROOT = Path(__file__).resolve().parents[2] / "test_output" / "tasks"
_ALLOWED_CLIP_SEC = (5, 10)
# Потолок одного плана — 10 секунд. Речь идёт примерно 14 знаков в секунду,
# отсюда предел реплики; длиннее — режем по границе предложения.
MAX_TURN_CHARS = 130

MASTER = Path(__file__).resolve().parents[2] / "assets" / "dialog_wide.png"
# Головы и банка на мастер-кадре. Проверено отрисовкой рамок на самом кадре:
# считать по непроверенной рамке — верный способ получить убедительное,
# но неверное число.
# Перемерены 04.09 под новый мастер-кадр: герои настоящие, сидят дальше друг от
# друга и мельче в кадре — по старым координатам рамка ловила пустой диван.
HEAD: dict[str, Box] = {"manager": (555, 400, 150, 210), "owner": (1260, 415, 150, 210)}
HEAD_BLUR = 40   # растушёвка овала: чем шире, тем незаметнее переход
TIN_PATCH: Box = (855, 880, 205, 190)
TIN_LABEL = (947, 1005)    # центр надписи: середина корпуса банки

# Кто где сидит и чьим голосом говорит.
_SIDE = {"manager": "the younger man on the left", "owner": "the older man on the right"}
_SPEAKER = {"owner": "partner", "manager": "ambassador"}
# Как герои выглядят на мастер-кадре — отсюда подбирается голос. Меняется кадр
# — меняется описание, и озвучка переедет за ним (просьба заказчика: голос
# должен соответствовать типажу, «у бородатого араба такой голос»).
# Описания сняты с фотографий, которые заказчик прислал 04.09: это настоящий
# владелец кальянной и настоящий продавец табака, а не выдуманные модели герои.
CHARACTERS = {
    "manager": ("молодой мужчина лет двадцати шести, тёмные вьющиеся волосы, короткая тёмная "
                "борода, южная внешность, энергичный представитель бренда"),
    "owner": ("мужчина под пятьдесят, борода с проседью, южная внешность, "
              "спокойный владелец кальянной"),
}

# Молчащий: рот закрыт — иначе говорят оба, — но живой. Прежняя редакция
# запрещала ему заодно и мимику, и он выходил восковой фигурой; заказчик просил
# естественности, поэтому реакция разрешена вся, кроме речи.
_LISTEN = (
    "The other man LISTENS IN SILENCE: his lips stay CLOSED, he does not say a word, but he "
    "reacts like a real person — unhurried breathing, natural blinks, small nods, a brief "
    "raise of the eyebrows, his gaze drifting between his companion and the table, a slow "
    "shift of his weight on the couch, hands resting naturally."
)
# Камера стоит намертво: от этого зависит и склейка сцен, и сведение цвета по
# опорным рамкам. Всё остальное живёт — иначе кадр читается как фотография.
_STAGE = (
    "Both men keep their faces toward the camera, mouths visible to the lens, they glance at "
    "each other only with their eyes. They behave like real people in an unhurried evening "
    "conversation: relaxed posture, easy natural gestures, weight shifting on the couch, "
    "shoulders rising with breath, unforced facial expressions. The black tin on the table "
    "stays completely still, nobody touches it. Hookah smoke drifts, guests talk and move in "
    "the background. Locked-off tripod, static camera, one continuous shot, documentary "
    "realism, natural skin texture and lighting."
)
_NEG = (
    "both men talking, listener talking, listener open mouth, laughing, "
    "profile, head turned away, looking down, hands over face, camera pan, zoom, push-in, "
    "dolly, cut, scene change, framing change, hand near the tin, open tin, tin moving, "
    "tin lifted, stiff frozen posture, mannequin, waxwork, robotic movement, motionless "
    "bodies, blank stare, plastic skin, uncanny"
)


def dialog_script_text(turns: list[Turn]) -> str:
    """Реплики человеческим видом: кто говорит и что."""
    who = {"owner": "Владелец", "manager": "Представитель"}
    lines = [f"<b>Диалог</b> · {len(turns)} реплик\n"]
    lines += [f"<b>{who.get(t.who, t.who)}:</b> {t.text}" for t in turns]
    return "\n\n".join(lines)[:3500]


def _clip_seconds(need: float) -> int:
    for allowed in _ALLOWED_CLIP_SEC:
        if need <= allowed + 0.01:
            return allowed
    return _ALLOWED_CLIP_SEC[-1]


def _clamp(box: Box) -> Box:
    """Рамка обязана лежать внутри кадра: вклейка делается через pad по её углу."""
    x, y, w, h = box
    x = max(0, min(x, SIZE[0] - 16))
    y = max(0, min(y, SIZE[1] - 16))
    return x, y, min(w, SIZE[0] - x), min(h, SIZE[1] - y)


def _split_long(turns: list[Turn]) -> list[Turn]:
    """Режет длинные реплики по границе предложения.

    Резать готовую озвучку нельзя — разрыв попадёт в середину слова, поэтому
    делим текст ДО синтеза, и каждый кусок становится своей сценой.
    """
    out: list[Turn] = []
    for t in turns:
        if len(t.text) <= MAX_TURN_CHARS:
            out.append(Turn(idx=len(out), who=t.who, text=t.text, mood=t.mood))
            continue
        marked = t.text.replace("! ", "!|").replace("? ", "?|").replace(". ", ".|")
        buf, chunks = "", []
        for sentence in marked.split("|"):
            if buf and len(buf) + len(sentence) + 1 > MAX_TURN_CHARS:
                chunks.append(buf.strip())
                buf = sentence
            else:
                buf = f"{buf} {sentence}".strip()
        if buf:
            chunks.append(buf.strip())
        logger.info("dialog: реплика {} знаков разрезана на {}", len(t.text), len(chunks))
        for chunk in chunks:
            out.append(Turn(idx=len(out), who=t.who, text=chunk, mood=t.mood))
    return out


def voice_of(who: str) -> str:
    """Голос героя по его виду в кадре. Явная настройка в .env всегда сильнее."""
    other = "owner" if who == "manager" else "manager"
    return cast(CHARACTERS[who],
                avoid=settings.voice_for(_SPEAKER[other]) or "",
                override=settings.voice_for(_SPEAKER[who]) or "")


# Сцена диалога идёт около 6 минут. Раньше они снимались по очереди — восемь
# сцен занимали 50 минут; теперь заходами по числу параллельных генераций.
_MINUTES_PER_WAVE = 6.5
_MINUTES_AROUND = 4


def _eta_minutes(scenes: int) -> int:
    at_once = (1 if settings.dialog_chain_scenes
               else max(1, settings.media_parallel_videos))
    waves = -(-scenes // at_once)
    return max(1, round(waves * _MINUTES_PER_WAVE + _MINUTES_AROUND))


async def _voice(turn: Turn, work: Path) -> tuple[Path, float]:
    wav = work / f"voice_{turn.idx:02d}.wav"
    if not wav.exists():
        speaker = _SPEAKER[turn.who]
        voice_id = voice_of(turn.who)
        if not voice_id:
            raise RuntimeError(f"не задан голос для {speaker!r} (.env)")
        mp3 = work / f"voice_{turn.idx:02d}.mp3"
        # Проверенная озвучка: чистка текста плюс пересъём дубля с повтором
        # или обрывом — то, на что жаловался заказчик по ролику задачи 14.
        mp3.write_bytes(await voice.speak(turn.text, voice_id, speaker=speaker))
        await run_checked("ffmpeg", "-y", "-v", "error", "-i", str(mp3),
                          "-af", voice.LOUDNORM, "-ar", "44100", "-ac", "1", str(wav))
    return wav, (await probe(wav)).duration_sec


async def _base(start: Path, prompt: str, secs: float, dest: Path) -> None:
    """Базовый клип реплики — через общий выбор провайдера.

    Раньше диалог ходил в Replicate напрямую, мимо переключателя: у Higgsfield
    нет липсинка по готовому кадру, и весь формат осел на одном сервисе. Но
    клипы-то оживлять умеют оба, а у Higgsfield это идёт по подписке. Липсинк
    остаётся на Replicate — там он единственный.
    """
    dest.write_bytes(await media.animate(
        start.read_bytes(), prompt, duration=_clip_seconds(secs), negative=_NEG,
    ))


async def _tail(src: Path, dest: Path) -> Path:
    await run_checked("ffmpeg", "-y", "-v", "error", "-sseof", "-0.10", "-i", str(src),
                      "-frames:v", "1", "-update", "1", str(dest))
    return dest


async def _segment(base: Path, prompt: str, secs: float, work: Path, idx: int) -> Path:
    """Кусок базы ровно по длине реплики.

    Раньше нехватку дотягивали обратным проходом — на экране это читалось как
    «время пошло вспять». Теперь генерим продолжение сцены с её хвоста.
    """
    seg = work / f"seg_{idx:02d}.mp4"

    async def cut(src: Path) -> None:
        await run_checked(
            "ffmpeg", "-y", "-v", "error", "-i", str(src), "-t", f"{secs:.2f}",
            "-vf", f"scale={SIZE[0]}:{SIZE[1]},fps={FPS},format=yuv420p",
            "-c:v", "libx264", "-crf", "16", "-preset", "medium", "-an", str(seg),
        )

    await cut(base)
    if (await probe(seg)).duration_sec >= secs - 0.2:
        return seg

    cont = work / f"base_{idx:02d}b.mp4"
    if not cont.exists():
        await _base(await _tail(base, work / f"tail_{idx:02d}.png"), prompt, secs, cont)
    lst = work / f"cat_{idx:02d}.txt"
    lst.write_text(f"file '{base}'\nfile '{cont}'\n")
    joined = work / f"joined_{idx:02d}.mp4"
    await run_checked("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0",
                      "-i", str(lst), "-c:v", "libx264", "-crf", "16",
                      "-pix_fmt", "yuv420p", "-an", str(joined))
    await cut(joined)
    return seg


async def _crop(seg: Path, box: Box, dest: Path) -> Path:
    x, y, w, h = box
    await run_checked(
        "ffmpeg", "-y", "-v", "error", "-i", str(seg), "-vf",
        f"crop={w}:{h}:{x}:{y},scale=1024:1024:flags=lanczos", "-an",
        "-c:v", "libx264", "-crf", "15", "-pix_fmt", "yuv420p", str(dest),
    )
    return dest


async def _silence(secs: float, dest: Path) -> Path:
    await run_checked("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                      "anullsrc=r=44100:cl=mono", "-t", f"{secs:.2f}", str(dest))
    return dest


async def _lipsync(crop: Path, wav: Path, dest: Path, label: str) -> Path | None:
    """Липсинк одной головы. Отказ модели не должен ронять весь ролик.

    Поймали на живом прогоне: одна голова из шестнадцати упала внутри модели —
    и погибла вся сборка, двадцать пять минут работы и уже оплаченные клипы.
    Пробуем второй раз, а если и он не вышел — берём кроп как есть: сцена
    получится без синхрона, но ролик доедет до конца, и человек об этом узнает.
    """
    if dest.exists():      # готовый липсинк переиспользуем: пересборка не должна
        return dest        # заново дёргать платную модель

    async with httpx.AsyncClient(timeout=180.0) as client:
        vid_url = await replicate.upload(client, crop.read_bytes(), crop.name)
        aud_url = await replicate.upload(client, wav.read_bytes(), wav.name)

    for attempt in (1, 2):
        try:
            dest.write_bytes(await replicate.lipsync(vid_url, aud_url, label=label))
            return dest
        except Exception as exc:  # noqa: BLE001 — модель падает изнутри, это бывает
            logger.warning("dialog: липсинк {} не вышел (попытка {}): {}",
                           label, attempt, str(exc)[:160])
    logger.error("dialog: липсинк {} не удался дважды — беру кроп без синхрона", label)
    dest.write_bytes(crop.read_bytes())
    return None


# За сколько секунд до конца сцены вклейка возвращается к исходному кадру.
# Зритель видит конец сцены С вклейкой, а следующая сцена стартует с кадра БЕЗ
# неё — на склейке голова менялась рывком (замер: разница в зоне героя 4-6.5
# против 1.0-1.3 при обычном движении). Гасим вклейку к финалу — стык сходится.
SEAM_FADE = 0.25


def _head_layer(src: int, mask: int, box: Box, lut: str, base: str, out: str,
                dur: float = 0.0) -> str:
    x, y, w, h = box
    fade = ""
    if dur > SEAM_FADE * 2:
        # Прозрачность маски уводим в ноль на последних кадрах сцены.
        fade = (f",geq=lum='p(X,Y)':a='p(X,Y)*"
                f"if(gt(T,{dur - SEAM_FADE:.2f}),({dur:.2f}-T)/{SEAM_FADE:.2f},1)'")
    return (
        f"[{src}:v]scale={w}:{h}:flags=lanczos,{lut},setpts=PTS-STARTPTS,"
        f"pad={SIZE[0]}:{SIZE[1]}:{x}:{y},format=rgba[h{src}];"
        f"[{mask}:v]format=gray,loop=loop=-1:size=1,setpts=N/{FPS}/TB{fade}[m{src}];"
        f"[h{src}][m{src}]alphamerge[a{src}];"
        f"[{base}][a{src}]overlay=0:0:shortest=1[{out}];"
    )


async def _tin_path(seg: Path, work: Path, idx: int) -> tuple[int, int, float, float]:
    """Где банка в начале плана и куда она едет: (x, y, шаг по x, шаг по y в секунду).

    Банку кладём чистой накладкой с мастер-кадра — мелкую надпись генеративка
    размывает на любом движении. Пока план был длиной в реплику, банка не
    успевала уехать и накладка ложилась на место. На плане в двадцать пять
    секунд успевает: на LESSON05 сгенерированная банка ушла вправо-вверх, а
    накладка осталась на месте, и в кадре стало ДВЕ банки.

    Поэтому положение ищем на самом клипе в нескольких точках и ведём накладку
    по прямой. Прямая, а не точное слежение: она снимает уход и не дёргает
    накладку от промахов поиска на отдельном кадре.
    """
    dur = (await probe(seg)).duration_sec
    x0, y0 = TIN_PATCH[0], TIN_PATCH[1]
    if dur <= 0:
        return x0, y0, 0.0, 0.0
    times = [0.1] + [dur * k / 4 for k in (1, 2, 3)] + [max(0.1, dur - 0.2)]
    found: list[tuple[float, int, int]] = []
    for n, at in enumerate(times):
        shot = work / f"tinframe_{idx:02d}_{n}.png"
        await run_checked("ffmpeg", "-y", "-v", "error", "-ss", f"{at:.2f}", "-i", str(seg),
                          "-frames:v", "1", str(shot))
        box = locate_head(shot, MASTER, TIN_PATCH, search=180)
        found.append((at, box[0], box[1]))
        shot.unlink(missing_ok=True)
    if len(found) < 3:
        return x0, y0, 0.0, 0.0

    def line(pick: int) -> tuple[float, float]:
        xs = [a for a, _, _ in found]
        ys = [f[pick] for f in found]
        n = len(xs)
        mx, my = sum(xs) / n, sum(ys) / n
        var = sum((x - mx) ** 2 for x in xs)
        k = 0.0 if var < 1e-6 else sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / var
        return my - k * mx, k

    (bx, kx), (by, ky) = line(1), line(2)
    # Уход дальше сотни точек — это промах поиска, а не движение банки.
    if abs(bx - x0) > 100 or abs(by - y0) > 100:
        logger.warning("dialog: банка на плане {:02d} найдена в {:.0f}/{:.0f} — "
                       "слишком далеко от мастера, оставляю на месте", idx, bx, by)
        return x0, y0, 0.0, 0.0
    logger.info("dialog: банка на плане {:02d} — старт {:.0f}/{:.0f}, ход {:+.1f}/{:+.1f} "
                "точек в секунду", idx, bx, by, kx, ky)
    return int(round(bx)), int(round(by)), kx, ky


async def _compose(
    seg: Path, heads: list[tuple[Path, Path, Box]], work: Path, idx: int
) -> Path:
    """Собирает сцену: кадр базы + вклеенные головы + чистая банка с надписью."""
    dest = work / f"scene_{idx:02d}.mp4"
    seg_dur = (await probe(seg)).duration_sec
    px, py, pw, ph = TIN_PATCH

    patch = work / "tin_patch.png"
    if not patch.exists():
        await run_checked("ffmpeg", "-y", "-v", "error", "-i", str(MASTER), "-vf",
                          f"crop={pw}:{ph}:{px}:{py}", "-frames:v", "1", str(patch))
    # Маска РАЗМЕРОМ С НАКЛАДКУ, а не с кадр: накладка едет за банкой, и
    # прибитая к кадру маска ехала бы отдельно от неё.
    pmask = work / "tin_mask_patch.png"
    if not pmask.exists():
        feather_mask(pmask, (0, 0, pw, ph), blur=12, size=(pw, ph))
    label = label_png(work / "wto_label.png")

    from PIL import Image

    lw, lh = Image.open(label).size
    # Надпись держится за банку: её смещение от угла накладки постоянное.
    lx = TIN_LABEL[0] - lw // 2 - px
    ly = TIN_LABEL[1] - lh // 2 - py

    tx, ty, vx, vy = await _tin_path(seg, work, idx)

    inputs: list[str] = ["-i", str(seg)]
    graph, stage = "", "0:v"
    for n, (synced, mask, box) in enumerate(heads):
        src, msk = 1 + n * 2, 2 + n * 2
        inputs += ["-i", str(synced), "-i", str(mask)]
        out = f"v{n}"
        graph += _head_layer(src, msk, box, match_levels(seg, synced, box), stage, out,
                             dur=seg_dur)
        stage = out
    tin, tinmask, lab = 1 + len(heads) * 2, 2 + len(heads) * 2, 3 + len(heads) * 2
    inputs += ["-i", str(patch), "-i", str(pmask), "-i", str(label)]
    # Накладка и надпись едут одним движением: overlay умеет выражения по `t`,
    # поэтому путь банки задаётся прямо в фильтре, без покадровой пересборки.
    at_x, at_y = f"({tx}+({vx:.3f})*t)", f"({ty}+({vy:.3f})*t)"
    graph += (
        f"[{tin}:v]format=rgba[tp];"
        f"[{tinmask}:v]format=gray[tm];[tp][tm]alphamerge[tpa];"
        f"[{stage}][tpa]overlay=x='{at_x}':y='{at_y}'[clean];"
        f"[clean][{lab}:v]overlay=x='{at_x}+{lx}':y='{at_y}+{ly}'"
    )

    await run_checked(
        "ffmpeg", "-y", "-v", "error", *inputs, "-filter_complex", graph,
        "-r", str(FPS), "-an", "-c:v", "libx264", "-crf", "18", "-preset", "medium",
        "-pix_fmt", "yuv420p", str(dest),
    )
    return dest


# Опорные участки мастер-кадра, по которым сверяется цвет: стол с банкой и
# два подлокотника. Люди и дым туда не попадают, поэтому изменение статистики
# в этих рамках — это уход картинки, а не игра актёров.
_ANCHORS: tuple[Box, ...] = ((560, 940, 800, 135), (0, 560, 320, 450), (1650, 560, 270, 450))


def _anchor_stats(src: Path) -> tuple[list[float], list[float]]:
    """Среднее и разброс по каналам в опорных рамках кадра."""
    import numpy as np
    from PIL import Image

    img = np.asarray(Image.open(src).convert("RGB").resize(SIZE), dtype=np.float32)
    parts = [img[y:y + h, x:x + w].reshape(-1, 3) for x, y, w, h in _ANCHORS]
    pix = np.concatenate(parts, axis=0)
    return pix.mean(axis=0).tolist(), pix.std(axis=0).tolist()


async def _seed(src: Path, dest: Path) -> Path:
    """Стартовый кадр следующей сцены: хвост, приведённый к цвету мастера.

    Цепочка сама по себе копит уход: замер по этому же формату — за четыре
    секунды сцены средний красный поднимается на 2.4, а перекос R-B на 0.7. На
    восьми сценах это уже +19 по красному, «палитра меняется с каждой сценой»,
    на что заказчик и жаловался, когда цепочку включали в прошлый раз.

    Лечится не яркостью, а полным сведением каналов: в опорных рамках (стол,
    подлокотники — там, где ничего не происходит) считаем среднее и разброс и
    линейно тянем кадр к мастеру. Копиться нечему: каждый прыжок цепочки
    отсчитывается от мастера, а не от предыдущего кадра.
    """
    await _tail(src, dest)
    try:
        want_mean, want_std = _anchor_stats(MASTER)
        have_mean, have_std = _anchor_stats(dest)
    except Exception as exc:                      # noqa: BLE001 — кадр важнее статистики
        logger.warning("dialog: цвет стартового кадра не сведён ({})", str(exc)[:80])
        return dest

    # Усиление зажато: на однотонной рамке разброс бывает почти нулевым, и без
    # ограничителя кадр разносит в кислоту.
    gains = [max(0.85, min(1.18, w / h if h > 1e-3 else 1.0))
             for w, h in zip(want_std, have_std, strict=True)]
    offsets = [w - g * h for w, g, h in zip(want_mean, gains, have_mean, strict=True)]
    if all(abs(g - 1.0) < 0.01 and abs(o) < 1.0 for g, o in zip(gains, offsets, strict=True)):
        return dest

    fixed = dest.with_name(dest.stem + "_fix.png")
    lut = ",".join(
        f"lutrgb={c}='clip(val*{g:.4f}+{o:.2f},0,255)'"
        for c, g, o in zip("rgb", gains, offsets, strict=True)
    )
    await run_checked("ffmpeg", "-y", "-v", "error", "-i", str(dest),
                      "-vf", lut, "-frames:v", "1", str(fixed))
    logger.info("dialog: стартовый кадр сведён к мастеру, усиление {}, сдвиг {}",
                [round(g, 3) for g in gains], [round(o, 1) for o in offsets])
    return fixed


def _prompt_for(turn: Turn) -> str:
    listener = "owner" if turn.who == "manager" else "manager"
    return (f"{_SIDE[turn.who].capitalize()} {turn.mood}, while {_SIDE[listener]} listens. "
            f"{_LISTEN} {_STAGE}")


def _speech_prompt(turn: Turn) -> str:
    """Задание для модели, которая говорит сама: кто именно ведёт реплику."""
    return (f"{_SIDE[turn.who].capitalize()} speaks to his companion, {turn.mood}, "
            f"his lips move in sync with the audio track. {_LISTEN} {_STAGE}")


async def _normalize(base: Path, work: Path, idx: int) -> Path:
    """Клип модели к общему знаменателю: размер, частота кадров, кодек.

    Длину НЕ трогаем — её подгоняет дорожка. Раньше это делала нарезка под
    реплику, но вместе с длиной она резала и конец фразы.
    """
    seg = work / f"seg_{idx:02d}.mp4"
    if not seg.exists():
        await run_checked(
            "ffmpeg", "-y", "-v", "error", "-i", str(base),
            "-vf", f"scale={SIZE[0]}:{SIZE[1]},fps={FPS},format=yuv420p",
            "-c:v", "libx264", "-crf", "16", "-preset", "medium", "-an", str(seg),
        )
    return seg


async def _fit_audio_to_clip(voice: Path, clip: Path, work: Path, idx: int) -> Path:
    """Дорожка, подтянутая по темпу под ФАКТИЧЕСКУЮ длину клипа.

    Говорящая модель принимает только целые секунды и раскладывает речь по всей
    длине клипа, а не по дорожке: на реплике 8.29 с клип вышел 9.04 с, и в
    последнюю секунду — где в дорожке тишина — лицо двигалось как в говорящих.
    Губы шли на 9% медленнее слов, отставание копилось к концу сцены.

    Резать клип под дорожку нельзя — растяжение от этого не исчезает. Поэтому
    оставляем клип целиком, а дорожку подгоняем под него: `atempo` меняет темп,
    не трогая высоту голоса, и на расхождении меньше полусекунды это неслышно.
    """
    want = (await probe(clip)).duration_sec
    have = (await probe(voice)).duration_sec
    if not want or not have:
        return voice
    tempo = have / want
    dest = work / f"voice_{idx:02d}_fit.wav"
    if dest.exists():
        return dest
    if not 0.9 <= tempo <= 1.15:
        # Клип разошёлся с репликой сильнее, чем можно вытянуть темпом: тянуть
        # дальше — значит испортить речь. Добиваем тишиной или подрезаем.
        logger.warning("dialog: сцена {:02d} — клип {:.2f}с против реплики {:.2f}с, "
                       "темп не трогаю", idx, want, have)
        await run_checked("ffmpeg", "-y", "-v", "error", "-i", str(voice),
                          "-af", "apad", "-t", f"{want:.3f}", str(dest))
        return dest
    await run_checked("ffmpeg", "-y", "-v", "error", "-i", str(voice),
                      "-af", f"atempo={tempo:.5f},apad", "-t", f"{want:.3f}", str(dest))
    logger.info("dialog: сцена {:02d} — дорожка подтянута к клипу {:.2f}с, темп {:.3f}",
                idx, want, tempo)
    return dest


async def _base_clip(turn: Turn, start: Path, secs: float, work: Path,
                     voice: Path | None = None) -> Path:
    """Клип реплики: только это звено требует очереди — сцена начинается с
    хвоста предыдущей, иначе герои «телепортируются».

    Если модель говорит сама, клип берём ЦЕЛИКОМ, как отдала модель: нарезка под
    длину реплики не убирает растяжение речи, а только рвёт конец фразы и тянет
    за собой дорисовку хвоста немой моделью. Дорожку под клип подтягивает
    `_fit_audio_to_clip`.
    """
    idx = turn.idx
    base = work / f"base_{idx:02d}.mp4"
    if settings.dialog_native_speech and voice is not None:
        if not base.exists():
            base.write_bytes(await higgsfield_mcp.animate_speaking(
                start.read_bytes(), voice.read_bytes(), _speech_prompt(turn), duration=secs))
        return await _normalize(base, work, idx)
    if not base.exists():
        await _base(start, _prompt_for(turn), secs, base)
    return await _segment(base, _prompt_for(turn), secs, work, idx)


async def _heads(turn: Turn, seg: Path, wav: Path, secs: float,
                 work: Path) -> tuple[Path, list[str]]:
    """Липсинк говорящего и молчащего + вклейка. Ни от чего, кроме своей сцены,
    не зависит — поэтому идёт параллельно с остальными репликами."""
    idx = turn.idx
    listener = "owner" if turn.who == "manager" else "manager"

    frame = work / f"frame_{idx:02d}.png"
    await run_checked("ffmpeg", "-y", "-v", "error", "-i", str(seg), "-frames:v", "1", str(frame))

    order = [(listener, None), (turn.who, wav)]
    if not settings.dialog_mute_listener:
        order = order[1:]

    lost: list[str] = []

    async def one(who: str, audio: Path | None) -> tuple[Path, Path, Box]:
        box = _clamp(locate_head(frame, MASTER, HEAD[who]))
        logger.info("dialog: {:02d} голова {} найдена {}", idx, who, box)
        crop = await _crop(seg, box, work / f"crop_{idx:02d}_{who}.mp4")

        if audio is None and settings.dialog_freeze_listener:
            # Молчащему рот ЗАМОРАЖИВАЕМ первым кадром сцены. Прогон липсинка с
            # тишиной его не закрывает: в режиме pro базовый клип живо двигает
            # обоих, и слушатель «подговаривает» — отрыв говорящего падал до
            # неразличимого. Заодно это половина расходов на липсинк.
            still = work / f"still_{idx:02d}_{who}.mp4"
            if not still.exists():
                await run_checked(
                    "ffmpeg", "-y", "-v", "error", "-i", str(crop), "-frames:v", "1",
                    str(still.with_suffix(".png")))
                await run_checked(
                    "ffmpeg", "-y", "-v", "error", "-loop", "1", "-i",
                    str(still.with_suffix(".png")), "-t", f"{secs:.2f}", "-r", str(FPS),
                    "-c:v", "libx264", "-crf", "15", "-pix_fmt", "yuv420p", str(still))
            synced = still
        else:
            track = audio or await _silence(secs, work / f"mute_{idx:02d}.wav")
            sync_path = work / f"sync_{idx:02d}_{who}.mp4"
            if await _lipsync(crop, track, sync_path, f"{idx:02d}/{who}") is None:
                lost.append(f"{idx + 1}/{who}")
            synced = sync_path
        mask = feather_mask(work / f"mask_{idx:02d}_{who}.png", box,
                            blur=HEAD_BLUR, size=SIZE, mouth_only=settings.dialog_mouth_only)
        return synced, mask, box

    # Говорящий и молчащий считаются одновременно — это два независимых прогона.
    heads = list(await asyncio.gather(*(one(who, audio) for who, audio in order)))
    # Слушателя вклеиваем ПЕРВЫМ: если рамки где-то пересекутся, говорящий
    # окажется сверху — его рот важнее.
    scene = await _compose(seg, heads, work, idx)
    logger.info("dialog: сцена {:02d} ({}) готова, {:.1f}с", idx, turn.who, secs)
    return scene, lost


async def _sharpness(src: Path, at: float) -> float:
    """Резкость кадра — разброс лапласиана. Падает от сцены к сцене: модель
    режет детали вдвое за проход, а следующая сцена стартует с её же кадра."""
    import numpy as np

    raw = await run_bytes(
        "ffmpeg", "-v", "error", "-ss", f"{at:.2f}", "-i", str(src), "-vf",
        "scale=960:540,format=gray", "-frames:v", "1", "-f", "rawvideo", "-",
    )
    if len(raw) < 960 * 540:
        return 0.0
    a = np.frombuffer(raw[: 960 * 540], dtype=np.uint8).reshape(540, 960).astype(np.float32)
    lap = 4 * a[1:-1, 1:-1] - a[:-2, 1:-1] - a[2:, 1:-1] - a[1:-1, :-2] - a[1:-1, 2:]
    return float(np.abs(lap).var())


def _unsharp_for(have: float, want: float) -> str:
    """Подтянуть резкость сцены к ПЕРВОЙ сцене — в обе стороны.

    Мягкую сцену подкручиваем: подкрутка не рисует утраченное, но возвращает
    читаемость краёв; выше 2.5 лезут ореолы, поэтому там потолок.

    Хрустящую — наоборот, приглушаем. Замер резкости считает лапласиан, а он
    растёт и от настоящей фактуры, и от пережатия: на говорящей модели восьмая
    сцена дала 866 против 203 у первой, хотя фактура ткани там как раз смазана в
    пятна, а края звенят. Тянуть первую сцену к такой «резкости» — портить
    хорошее ради плохого, поэтому цель это всегда первая сцена, а не самая
    хрустящая.
    """
    if have <= 0 or want <= 0:
        return ""
    if have >= want * 2.0:
        return "unsharp=3:3:-0.40:3:3:0.0"
    if have >= want:
        return ""
    strength = min(2.5, max(0.0, (want / have - 1.0) * 1.2))
    return "" if strength < 0.15 else f"unsharp=5:5:{strength:.2f}:5:5:0.0"


async def _rgb_frame(src: Path, at: float):
    """Кадр 320×180 в RGB — один декод на замер вместо трёх."""
    import numpy as np

    raw = await run_bytes(
        "ffmpeg", "-v", "error", "-ss", f"{at:.2f}", "-i", str(src), "-vf",
        "scale=320:180,format=rgb24", "-frames:v", "1", "-f", "rawvideo", "-",
    )
    if len(raw) < 320 * 180 * 3:
        return None
    return np.frombuffer(raw[: 320 * 180 * 3], dtype=np.uint8).reshape(
        180, 320, 3).astype("float32")


def _gray(frame):
    import numpy as np

    return frame @ np.array([0.299, 0.587, 0.114], dtype="float32")


def _light_change(ref, cur) -> list[tuple[float, float]] | None:
    """Как изменилась ПОДАЧА СВЕТА между двумя кадрами: cur ≈ a·ref + b по каналам.

    Это единственный замер, который не врёт при живых героях. Среднее по кадру
    врёт: пока правка держала его неподвижным, сам свет в кадре падал на 10% —
    герои успевали сменить позу, подменить статистику собой, и «ровное среднее»
    получалось из потемневшей комнаты и переехавших людей. По областям было
    видно сразу: лампы −13%, лицо слева −16%.

    Считаем прямую по ВСЕМ пикселям и трижды выбрасываем выбросы: то, что
    двигалось (герои, дым, гости на фоне), в прямую не попадает — их меньшинство
    и они дальше всех от неё. Остаётся ровно то, что нужно: во сколько раз
    комната стала темнее.
    """
    import numpy as np

    out: list[tuple[float, float]] = []
    for c in range(3):
        x, y = ref[:, :, c].ravel(), cur[:, :, c].ravel()
        keep = np.ones_like(x, dtype=bool)
        gain = off = None
        # Восемь проходов с порогом по МЕДИАННОМУ отклонению. Проверено на
        # кадре, где комнату затемнили на 12% и заодно закрасили четверть:
        # три прохода по обычному разбросу дают 0.90 вместо 0.88 — выбросы сами
        # раздувают порог и остаются внутри. Медиана к ним нечувствительна,
        # восьми проходов хватает на точное попадание, и при этом в расчёте
        # остаётся три четверти кадра, а не половина.
        for _ in range(8):
            if keep.sum() < 500:
                return None
            gain, off = np.polyfit(x[keep], y[keep], 1)
            res = np.abs(y - (gain * x + off))
            spread = float(np.median(res[keep])) * 1.4826
            keep = res < 3.0 * max(spread, 1e-6)
        if gain is None or gain < 0.5 or gain > 2.0:
            return None
        out.append((float(gain), float(off)))
    return out


async def _gray_frame(src: Path, at: float):
    """Кадр 320×180 в оттенках серого — для подгонки кадрирования.

    Отрицательное `at` — отсчёт от КОНЦА: хвост сцены нужен, чтобы стыковать с
    ним голову следующей.
    """
    import numpy as np

    seek = (["-sseof", f"{at:.2f}"] if at < 0 else ["-ss", f"{at:.2f}"])
    raw = await run_bytes(
        "ffmpeg", "-v", "error", *seek, "-i", str(src), "-vf",
        "scale=320:180,format=gray", "-frames:v", "1", "-update", "1",
        "-f", "rawvideo", "-",
    )
    if len(raw) < 320 * 180:
        return None
    return np.frombuffer(raw[: 320 * 180], dtype=np.uint8).reshape(180, 320).astype("float32")


# Полосы кадра, где героев не бывает: слева и справа от дивана и просвет между
# головами. В долях кадра, чтобы не зависеть от размера замера.
_BG_BANDS = ((0.00, 0.00, 0.19, 0.64), (0.82, 0.00, 1.00, 0.64), (0.47, 0.00, 0.54, 0.19))


def _bg_mask(h: int, w: int):
    """Маска фона: по ней и меряется расхождение кадрирования.

    По всему кадру мерить нельзя: две трети занимают герои, и они между сценами
    меняют позу. Прежний замер шёл по целому кадру, поэтому не видел, как на
    стыке фон скачком уезжает на полтора процента — люди перевешивали.
    """
    import numpy as np

    mask = np.zeros((h, w), dtype=bool)
    for x1, y1, x2, y2 in _BG_BANDS:
        mask[int(y1 * h):int(y2 * h), int(x1 * w):int(x2 * w)] = True
    return mask


def _match(src, dst, mask) -> tuple[float, int, int, float]:
    """Во сколько раз увеличить src (и куда сдвинуть), чтобы он лёг на dst.

    Увеличение — только вверх: уменьшить кадр значит открыть поля по краям.
    Шаг мелкий: уход на стыке всего полтора процента и дюжина точек, а прежняя
    сетка (2% и 24 точки) до него просто не доставала.
    """
    import numpy as np
    from PIL import Image

    h, w = dst.shape
    target = dst[mask]
    best = (1.0, 0, 0, float(np.abs(src[mask] - target).mean()))
    for step in range(1, 13):
        scale = 1.0 + step * 0.005
        nw, nh = int(w * scale), int(h * scale)
        big = np.asarray(Image.fromarray(src.astype("uint8")).resize((nw, nh)),
                         dtype="float32")
        for dy in range(-6, 7):
            for dx in range(-6, 7):
                y0, x0 = (nh - h) // 2 + dy, (nw - w) // 2 + dx
                if y0 < 0 or x0 < 0 or y0 + h > nh or x0 + w > nw:
                    continue
                got = float(np.abs(big[y0:y0 + h, x0:x0 + w][mask] - target).mean())
                if got < best[3]:
                    best = (scale, dx, dy, got)
    return best


def _zoom_filter(scale: float, dx: int, dy: int, grid: int) -> str:
    """Фильтр ffmpeg для найденного увеличения. `grid` — ширина замера."""
    nw, nh = int(SIZE[0] * scale), int(SIZE[1] * scale)
    x0 = (nw - SIZE[0]) // 2 + dx * SIZE[0] // grid
    y0 = (nh - SIZE[1]) // 2 + dy * SIZE[1] // grid
    return (f"scale={nw}:{nh},crop={SIZE[0]}:{SIZE[1]}:"
            f"{max(0, min(x0, nw - SIZE[0]))}:{max(0, min(y0, nh - SIZE[1]))}")


async def _align_framing(scenes: list[Path], work: Path) -> list[Path]:
    """Сцены к ОДНОЙ крупности — к самой тесной из них.

    Модель кадрирует каждую сцену чуть по-своему: замер по DIALOG16 — фон со
    второй сцены скачком крупнее на полтора процента и съезжает на дюжину
    точек, и так до конца ролика. Внутри сцены геометрия при этом стоит, то
    есть кадр прыгает ровно на стыках. Заказчик читает это как «картинка
    меняется», хотя цвет тут ни при чём.

    Равняем на САМУЮ ТЕСНУЮ сцену, а не на первую: подогнать сцену можно только
    увеличением — уменьшение открывает поля по краям. Ценой нескольких
    процентов по краям у первых сцен весь ролик стоит в одной рамке.

    Дешевле любой генерации — обычный кроп.
    """
    frames = [await _gray_frame(scene, 0.1) for scene in scenes]
    # Хвост каждой сцены — то, с чем стыкуется голова следующей. Равнять голову
    # на ГОЛОВУ первой сцены мало: внутри сцены картинка успевает уехать, и на
    # стыке всё равно виден скачок. Замер на LESSON05: расхождение фона между
    # хвостом первого плана и головой второго 10.2, и лечится увеличением
    # второго на 2% со сдвигом — заказчик видел это как «кадр скачет».
    tails = [await _gray_frame(scene, -1) for scene in scenes]
    if not frames or frames[0] is None:
        return scenes
    ref = frames[0]
    mask = _bg_mask(*ref.shape)

    # Насколько каждая сцена крупнее ТОГО, К ЧЕМУ ОНА ПРИСТЫКОВЫВАЕТСЯ: первая
    # — к самой себе, остальные — к хвосту предыдущей.
    zooms: list[float] = []
    for i, cur in enumerate(frames):
        against = ref if not i else (tails[i - 1] if tails[i - 1] is not None else ref)
        if cur is None:
            zooms.append(1.0)
            continue
        up, _, _, res_up = _match(against, cur, mask)   # опору растим до сцены
        down, _, _, res_down = _match(cur, against, mask)  # сцену растим до опоры
        step = up if res_up <= res_down else 1.0 / down
        # Уходы складываются: вторая сцена мельче первой, третья — мельче
        # второй, и равнять их надо на общий множитель, а не на соседний.
        zooms.append(step if not i else zooms[-1] * step)

    tight = max(1.0, max(zooms))
    # Выходить по одному лишь `tight` нельзя: когда все планы МЕЛЬЧЕ первого,
    # он остаётся единицей, хотя подгонять как раз надо — именно так стык на
    # LESSON05 и остался неисправленным. Смотрим на сами уходы.
    if all(abs(z - tight) < 0.003 for z in zooms):
        logger.info("dialog: крупность планов совпадает, подгонка не нужна")
        return scenes
    logger.info("dialog: равняю крупность на самый тесный план — ×{:.3f} "
                "(уходы {})", tight, [round(z, 3) for z in zooms])

    grid = ref.shape[1]
    import numpy as np
    from PIL import Image

    # Опора в целевой крупности: к ней и садятся все сцены.
    nw, nh = int(grid * tight), int(ref.shape[0] * tight)
    big = np.asarray(Image.fromarray(ref.astype("uint8")).resize((nw, nh)), dtype="float32")
    y0, x0 = (nh - ref.shape[0]) // 2, (nw - grid) // 2
    target = big[y0:y0 + ref.shape[0], x0:x0 + grid]

    out: list[Path] = []
    for i, (scene, cur) in enumerate(zip(scenes, frames, strict=True)):
        if cur is None:
            out.append(scene)
            continue
        scale, dx, dy, got = _match(cur, target, mask)
        if abs(scale - 1) < 0.003 and not dx and not dy:
            out.append(scene)
            continue
        dest = work / f"fit_{i:02d}.mp4"
        await run_checked(
            "ffmpeg", "-y", "-v", "error", "-i", str(scene),
            "-vf", _zoom_filter(scale, dx, dy, grid),
            "-c:v", "libx264", "-crf", "16", "-preset", "medium",
            "-pix_fmt", "yuv420p", "-an", str(dest),
        )
        logger.info("dialog: сцена {:02d} — крупность подогнана: ×{:.3f}, "
                    "сдвиг {:+d}/{:+d}, расхождение фона {:.1f}", i, scale, dx, dy, got)
        out.append(dest)
    return out


async def _drift_of(scene: Path, ref) -> tuple[list[tuple[float, float]], float]:
    """Как уезжает свет ВНУТРИ сцены — прямыми по времени.

    Для каждого канала возвращает прямую (поправка в начале сцены, её прирост в
    секунду) и ещё одну — для сдвига; плюс длительность.

    Прямая, а не набор точек: она снимает систематический уход и НЕ гонится за
    движением героев. Именно на этом сгорела прежняя попытка вести правку по
    времени — она повторяла каждый замер, и заказчик видел «тень, которая
    появилась и исчезла».
    """
    dur = (await probe(scene)).duration_sec
    empty = [(1.0, 0.0), (0.0, 0.0)] * 3
    if dur <= 0 or ref is None:
        return empty, max(0.0, dur)
    step = max(0.4, dur / 12)
    times, at = [], 0.05
    while at < dur - 0.05:
        times.append(at)
        at += step
    marks: list[tuple[float, list[float]]] = []
    for x in times:
        frame = await _rgb_frame(scene, x)
        if frame is None:
            continue
        light = _light_change(ref, frame)
        if light is None:
            continue
        # Обратная правка: вернуть кадр к подаче света опорного.
        marks.append((x, [v for gain, off in light
                          for v in (1.0 / gain, -off / gain)]))
    if len(marks) < 3:
        return empty, dur

    xs = [x for x, _ in marks]
    n = len(xs)
    mx = sum(xs) / n
    var = sum((x - mx) ** 2 for x in xs)

    def line(pick: int) -> tuple[float, float]:
        ys = [m[pick] for _, m in marks]
        my = sum(ys) / n
        slope = 0.0 if var < 1e-6 else sum((x - mx) * (y - my) for x, y in
                                           zip(xs, ys, strict=True)) / var
        return my - slope * mx, slope

    return [line(i) for i in range(6)], dur


def _flatten(have: tuple[list[tuple[float, float]], float]) -> str:
    """Правка, держащая свет в кадре НЕПОДВИЖНЫМ всю сцену.

    Одна константа на сцену уход ВНУТРИ сцены не берёт по определению, а замер
    по среднему кадра не берёт его вовсе: пока среднее стояло, комната темнела
    на 10%, потому что герои двигались и подменяли статистику собой.

    Правим усиление и сдвиг КАЖДОГО канала — это разом и яркость, и контраст, и
    тон. Ведём по времени, но НЕПРЕРЫВНО: обе величины прямые, без окон и
    ступеней. Прошлый отказ от правки по времени был про окна («тень, которая
    появилась и исчезла»): внутри окна картинка ехала, на границе прыгала. У
    прямой границ нет, а сама она слишком груба, чтобы погнаться за поднятой
    рукой.
    """
    lines, dur = have
    if dur <= 0 or len(lines) < 6:
        return ""

    parts: list[tuple[float, float, float, float]] = []
    for c in range(3):
        (g_a, g_k), (o_a, o_k) = lines[c * 2], lines[c * 2 + 1]

        def ends(base: float, slope: float, lo: float, hi: float) -> tuple[float, float]:
            first = max(lo, min(hi, base))
            last = max(lo, min(hi, base + slope * dur))
            return first, (last - first) / dur

        g0, g1 = ends(g_a, g_k, 0.80, 1.40)
        o0, o1 = ends(o_a, o_k, -25.0, 25.0)
        parts.append((g0, g1, o0, o1))

    if all(abs(g0 - 1) < 0.01 and abs(g1 * dur) < 0.01
           and abs(o0) < 1.5 and abs(o1 * dur) < 1.0
           for g0, g1, o0, o1 in parts):
        return ""

    return "format=rgb24,geq=" + ":".join(
        f"{c}='clip({ch}(X,Y)*({g0:.5f}{g1:+.5f}*T)+({o0:.3f}{o1:+.3f}*T),0,255)'"
        for c, ch, (g0, g1, o0, o1) in zip("rgb", "rgb", parts, strict=True)
    ) + ",format=yuv420p"


async def _to_one_palette(scenes: list[Path], work: Path) -> list[Path]:
    """Один свет на весь ролик: все сцены равняются на ПЕРВЫЙ кадр первой.

    Заказчик сформулировал так: настройки должны быть те же, что на первом
    кадре. Опора именно первый кадр, а не средняя по первой сцене: в среднюю
    уже замешана половина собственного ухода первой сцены.

    Правим не «палитру вообще», а измеримую вещь — во сколько раз изменилась
    подача света относительно опорного кадра, — и держим её на единице всю
    длину каждой сцены.
    """
    ref = await _rgb_frame(scenes[0], 0.05) if scenes else None
    if ref is None:
        return scenes
    stats = [await _drift_of(scene, ref) for scene in scenes]

    sharp = [await _sharpness(scene, 0.5) for scene in scenes]
    want = sharp[0] if sharp else 0.0

    def _span(st) -> tuple[float, float]:
        """Во сколько раз сцена темнее опоры — в начале и в конце."""
        lines, dur = st
        gains = [(lines[c * 2][0], lines[c * 2][0] + lines[c * 2][1] * dur)
                 for c in range(3)]
        return (sum(a for a, _ in gains) / 3, sum(b for _, b in gains) / 3)

    fixed: list[Path] = []
    for i, scene in enumerate(scenes):
        crisp = _unsharp_for(sharp[i], want)
        grade, dest = _flatten(stats[i]), work / f"even_{i:02d}.mp4"
        if not grade and not crisp:
            fixed.append(scene)
            continue
        await run_checked(
            "ffmpeg", "-y", "-v", "error", "-i", str(scene),
            "-vf", ",".join(p for p in (grade, crisp) if p),
            "-c:v", "libx264", "-crf", "16", "-preset", "medium",
            "-pix_fmt", "yuv420p", "-an", str(dest),
        )
        # Проверяем КОНЦЫ, а не среднее: править надо было именно ход, а среднее
        # его прячет — оно сойдётся и у ровной сцены, и у той, что уехала вверх
        # ровно настолько, насколько провалилась вниз. Единица значит «света
        # столько же, сколько на первом кадре».
        was = _span(stats[i])
        now = _span(await _drift_of(dest, ref))
        logger.info("dialog: сцена {:02d} — {}{} → свет {:.3f}→{:.3f} "
                    "(было {:.3f}→{:.3f}, надо 1.000 без хода)",
                    i, "выровнена" if grade else "как в первой",
                    ("" if not crisp else
                     ", приглушение хруста" if "-" in crisp else ", подкрутка резкости"),
                    1 / now[0], 1 / now[1], 1 / was[0], 1 / was[1])
        fixed.append(dest)
    return fixed


async def _assemble(scenes: list[Path], voices: list[Path], work: Path) -> bytes:
    # Сперва крупность, потом цвет: палитра меряется по кадру целиком, и мерить
    # её надо уже на том кадре, который пойдёт в ролик.
    scenes = await _to_one_palette(await _align_framing(scenes, work), work)
    al = work / "_audio.txt"
    al.write_text("".join(f"file '{p}'\n" for p in voices))
    voice_full = work / "voice_full.wav"
    await run_checked("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0",
                      "-i", str(al), "-ar", "44100", "-ac", "1", str(voice_full))

    # Голос идёт РАНЬШЕ картинки на заданную долю секунды. Модель начинает
    # двигать губами до звука, и на длинном плане это слышно как отставание
    # озвучки — жалоба заказчика по LESSON05. Величина подбирается на слух:
    # замер связи губ и голоса даёт 0.07, то есть шум, и доверять ему нельзя.
    if settings.dialog_voice_lead_sec > 0:
        lead = work / "voice_lead.wav"
        await run_checked("ffmpeg", "-y", "-v", "error", "-ss",
                          f"{settings.dialog_voice_lead_sec:.3f}", "-i", str(voice_full),
                          "-af", "apad", "-t", f"{(await probe(voice_full)).duration_sec:.3f}",
                          "-ar", "44100", "-ac", "1", str(lead))
        voice_full = lead
        logger.info("dialog: голос сдвинут вперёд на {:.2f}с",
                    settings.dialog_voice_lead_sec)

    vl = work / "_video.txt"
    vl.write_text("".join(f"file '{p}'\n" for p in scenes))
    out = work / "dialog.mp4"
    # Смягчение вешаем на финальный проход: он и так перекодирует, лишней
    # генерации не появляется, а обработка ложится на весь ролик одинаково.
    grade = ["-vf", settings.dialog_grade] if settings.dialog_grade else []
    # Наплыв на стыке ЗАПРЕЩЁН: он укорачивает видео на длину перехода, и звук
    # уезжает относительно губ. Синхрон важнее мягкой склейки.
    await run_checked(
        "ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(vl),
        "-i", str(voice_full), *grade, "-r", str(FPS),
        "-c:v", "libx264", "-crf", "17", "-preset", "medium", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-shortest", str(out),
    )
    return out.read_bytes()


def _group_turns(turns: list[Turn], secs: list[float], limit: int) -> list[list[int]]:
    """Реплики в куски по одному длинному плану, каждый не длиннее `limit`.

    Пока говорящая модель держала 15 секунд, кусок мог быть только один —
    реплика, — и каждый стык был пересъёмом фона со стоп-кадра. Тридцать секунд
    у Seedance 2.5 и Wan 3.0 вмещают весь короткий диалог целиком: стыков не
    возникает вовсе, а значит нечему перерисовываться и нечему копиться.
    """
    groups: list[list[int]] = []
    run: list[int] = []
    total = 0.0
    for i, dur in enumerate(secs):
        # Реплика длиннее потолка не влезет ни в какой кусок — ей отдельный
        # план, длину подрежет сама модель.
        if run and total + dur > limit:
            groups.append(run)
            run, total = [], 0.0
        run.append(i)
        total += dur
    if run:
        groups.append(run)
    return groups


def _take_prompt(turns: list[Turn]) -> str:
    """Задание на длинный план: КТО и В КАКОМ ПОРЯДКЕ говорит.

    В одном клипе реплик несколько, дорожка общая, и без явной очереди модель
    не знает, чей рот вести. Порядок пишем словами — «сначала… потом…», — и
    отдельно повторяем, что говорит всегда ровно один.
    """
    steps = []
    for n, turn in enumerate(turns):
        when = "First" if n == 0 else ("Finally" if n == len(turns) - 1 else "Then")
        steps.append(f"{when} {_SIDE[turn.who]} speaks, {turn.mood}, "
                     f"his lips moving in sync with the voice on the track")
    order = ". ".join(steps) + "."
    return (f"{order} They take turns in exactly this order, one after another. "
            "ONLY ONE man speaks at any moment: while one talks, the other keeps his lips "
            "CLOSED and listens, and they swap roles exactly when the voice on the track "
            f"changes. {_LISTEN} {_STAGE}")


async def _mouth_activity(seg: Path, box: Box):
    """Как сильно шевелится рот в рамке — по кадрам."""
    import numpy as np

    x, y, w, h = box
    raw = await run_bytes(
        "ffmpeg", "-v", "error", "-i", str(seg), "-vf",
        f"crop={w}:{h}:{x}:{y},fps={_MOUTH_FPS},scale=80:48,format=gray",
        "-f", "rawvideo", "-",
    )
    frames = len(raw) // (80 * 48)
    if frames < 4:
        return None
    a = np.frombuffer(raw[: frames * 80 * 48], dtype=np.uint8).reshape(
        frames, 48, 80).astype(np.float32)
    move = np.abs(np.diff(a, axis=0)).mean(axis=(1, 2))
    return np.convolve(move, np.ones(5) / 5, mode="same")


_MOUTH_FPS = 12
# На сколько рамка ловит смену говорящего раньше, чем открывается рот. Замер
# покадровый, по двум разным переходам LESSON05: 0.4 и 0.25 секунды.
_MOUTH_ANTICIPATION = 0.30
# Рты на мастер-кадре. Координаты ПРОВЕРЕНЫ отрисовкой рамок на кадре: взятая
# «на глаз» нижняя треть головы (рамка HEAD) попадала на воротник и грудь, а не
# на лицо, и разметка говорящего строилась по движению плеч. Считать по
# непроверенной рамке — верный способ получить убедительные, но неверные числа.
# Перемерены 04.09 на новом мастер-кадре с настоящими героями: они сидят ниже и
# дальше друг от друга, прежние координаты попадали в пустой диван.
MOUTH: dict[str, Box] = {"manager": (597, 525, 100, 70), "owner": (1260, 543, 110, 70)}
# Тот же рот, но ДОЛЯМИ головы. К концу диалога герои сидят иначе, чем на
# мастер-кадре: во втором плане LESSON05 рамка левого съехала ему на щёку, и
# разметка говорящего там строилась по мусору — заказчик услышал это как
# отставание озвучки после 25-й секунды. Поэтому голову на каждом плане ищем
# заново, а рот отмеряем от неё.
_MOUTH_IN_HEAD: dict[str, tuple[float, float, float, float]] = {
    who: ((MOUTH[who][0] - HEAD[who][0]) / HEAD[who][2],
          (MOUTH[who][1] - HEAD[who][1]) / HEAD[who][3],
          MOUTH[who][2] / HEAD[who][2],
          MOUTH[who][3] / HEAD[who][3])
    for who in MOUTH
}


async def _mouth_boxes(seg: Path, work: Path, idx: int) -> dict[str, Box]:
    """Где рты именно НА ЭТОМ плане: голова ищется шаблоном, рот — долями от неё.

    Ищем в трёх точках плана и берём среднее: на одном кадре герой может
    отвернуться, и шаблон сядет мимо.
    """
    dur = (await probe(seg)).duration_sec
    found: dict[str, list[Box]] = {who: [] for who in MOUTH}
    for share in (0.1, 0.5, 0.9):
        at = max(0.05, dur * share)
        shot = work / f"headshot_{idx:02d}_{int(share * 10)}.png"
        await run_checked("ffmpeg", "-y", "-v", "error", "-ss", f"{at:.2f}", "-i", str(seg),
                          "-frames:v", "1", str(shot))
        for who in MOUTH:
            found[who].append(_clamp(locate_head(shot, MASTER, HEAD[who], search=220)))
        shot.unlink(missing_ok=True)

    boxes: dict[str, Box] = {}
    for who, hits in found.items():
        mid = [sorted(v)[len(v) // 2] for v in zip(*hits, strict=True)]
        hx, hy, hw, hh = mid
        rx, ry, rw, rh = _MOUTH_IN_HEAD[who]
        boxes[who] = _clamp((int(hx + rx * hw), int(hy + ry * hh),
                             max(40, int(rw * hw)), max(30, int(rh * hh))))
        logger.info("dialog: план {:02d} — рот {} найден {}", idx, who, boxes[who])
    return boxes


async def _mouth_windows(seg: Path, expected: list[str], *,
                         boxes: dict[str, Box] | None = None
                         ) -> list[tuple[float, float]] | None:
    """Где на клипе КАЖДЫЙ герой на самом деле открывает рот.

    Модель получает нашу дорожку, но раскладывает реплики по собственному
    темпу: на LESSON05 реплика в 11.05 с уместилась у неё в 8.3 с, а реплика в
    4.04 с растянулась до 4.9 с. Подгонка одной общей длины этого не видит —
    внутри плана губы разъезжаются со словами до секунды в обе стороны, что
    заказчик и услышал как «озвучка идёт быстрее».

    Поэтому спрашиваем сам клип: у кого из двоих рот активнее в каждый момент.
    Возвращаем окно на каждую реплику или None, если разметка не сошлась с
    ожидаемой очередью — тогда лучше оставить как есть, чем рвать дорожку по
    ошибочным границам.
    """
    import numpy as np

    boxes = boxes or MOUTH
    tracks = {who: await _mouth_activity(seg, box) for who, box in boxes.items()}
    if any(v is None for v in tracks.values()):
        return None
    n = min(len(v) for v in tracks.values())
    left, right = tracks["manager"][:n], tracks["owner"][:n]
    who = np.where(left > right, "manager", "owner")

    runs: list[list] = []
    start = 0
    for i in range(1, n):
        if who[i] != who[i - 1]:
            runs.append([who[i - 1], start, i])
            start = i
    runs.append([who[-1], start, n])

    # Короткие обрывки — это дрожание замера, а не смена говорящего: сливаем их
    # с соседями, пока разметка не станет ровной.
    floor = int(1.0 * _MOUTH_FPS)
    changed = True
    while changed and len(runs) > 1:
        changed = False
        for i, run in enumerate(runs):
            if run[2] - run[1] >= floor:
                continue
            nb = i - 1 if i else 1
            runs[nb][1] = min(runs[nb][1], run[1])
            runs[nb][2] = max(runs[nb][2], run[2])
            runs.pop(i)
            changed = True
            break
    merged: list[list] = []
    for run in runs:
        if merged and merged[-1][0] == run[0]:
            merged[-1][2] = run[2]
        else:
            merged.append(list(run))

    if len(merged) != len(expected) or [m[0] for m in merged] != expected:
        logger.warning("dialog: разметка ртов не сошлась с очередью реплик "
                       "({} против {}) — дорожку не перекладываю",
                       [m[0] for m in merged], expected)
        return None

    edges = [(m[1] / _MOUTH_FPS, m[2] / _MOUTH_FPS) for m in merged]
    # Граница «у кого рот активнее» срабатывает РАНЬШЕ, чем герой открывает рот:
    # сперва он поворачивается к собеседнику и подаётся вперёд, и рамка уже
    # ловит это движение. Проверено покадрово на LESSON05: левый открыл рот на
    # 6.2 с при границе 5.8 с, правый — на 11.0–11.2 с при границе 10.9 с.
    # Отсюда постоянная поправка: без неё дорожка вступает раньше губ ровно с
    # первой смены говорящего, что заказчик и услышал.
    shifted: list[tuple[float, float]] = []
    for n, (start, end) in enumerate(edges):
        # Начало ПЕРВОЙ реплики не двигаем: план и дорожка стартуют вместе.
        a = start + _MOUTH_ANTICIPATION if n else start
        b = end + _MOUTH_ANTICIPATION if n + 1 < len(edges) else end
        shifted.append((a, max(a + 0.2, b)))
    return shifted


# Пределы правки темпа. Верхний поднят выше «приличного» 1.25 намеренно: за
# ним начинается не ускоренная речь, а ОБРЕЗАННАЯ, и это несравнимо хуже —
# заказчик услышал на LESSON05, как левый герой не договорил фразу.
# Речь только УСКОРЯЕМ и никогда не замедляем: растянутая реплика уползает
# назад внутри себя. `_TEMPO_OK` — граница, за которой ускорение уже слышно и
# пишется в лог; `_TEMPO_MAX` — последний рубеж перед обрезкой, а обрезать
# речь нельзя вовсе.
_TEMPO_OK, _TEMPO_MAX = 1.25, 1.60


def _plan_windows(windows: list[tuple[float, float]],
                  lengths: list[float]) -> list[tuple[float, float]]:
    """Раздаёт окна так, чтобы реплика поместилась целиком и вступила вовремя.

    НАЧАЛО окна — якорь синхрона: это момент, когда герой открывает рот, и
    сдвигать его нельзя. Первая версия этого не понимала: длинной реплике не
    хватало места, она забирала его у соседей, и вместе с местом уезжали ИХ
    начала — поправка на открывание рта отменялась, и звук снова шёл впереди
    губ. На LESSON05 граница второй реплики уехала с 6.05 обратно на 5.66 при
    рте, открывающемся на 6.2.

    Поэтому нехватку гасим ТЕМПОМ, а не сдвигом начал: до 1.60 речь звучит
    быстрее обычного, но попадает в губы и сказана целиком. И только если даже
    этого мало — двигаем следующие начала, а совсем в крайнем случае ужимаем
    план целиком.
    """
    if not windows:
        return windows
    starts = [a for a, _ in windows]
    finish = windows[-1][1]

    # Минимальная длина окна: короче реплику не уложить даже предельным темпом.
    need = [max(0.2, have / _TEMPO_MAX) for have in lengths]
    for i in range(len(starts)):
        end = starts[i + 1] if i + 1 < len(starts) else finish
        short = need[i] - (end - starts[i])
        if short <= 1e-6:
            continue
        if i + 1 < len(starts):
            # Двигаем начало СЛЕДУЮЩЕЙ реплики позже: там звук отстанет от губ
            # на эту долю, а отставание слушается спокойнее опережения.
            logger.warning("dialog: реплике {} тесно на {:.2f}с — сдвигаю следующую",
                           i, short)
            for j in range(i + 1, len(starts)):
                starts[j] += short
        else:
            logger.warning("dialog: последней реплике тесно на {:.2f}с — "
                           "ужимаю план", short)
            k = (finish - starts[0]) / (starts[-1] - starts[0] + need[-1])
            starts = [starts[0] + (s - starts[0]) * k for s in starts]

    out: list[tuple[float, float]] = []
    for i, start in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else finish
        out.append((start, max(start + 0.2, end)))
    return out


async def _fit_turns_to_mouths(wavs: list[Path], windows: list[tuple[float, float]],
                               work: Path, idx: int) -> Path:
    """Каждую реплику — в её окно на клипе, а не в общую длину плана."""
    lengths = [(await probe(w)).duration_sec for w in wavs]
    windows = _plan_windows(windows, lengths)

    pieces: list[Path] = []
    for n, (wav, (start, end), have) in enumerate(
            zip(wavs, windows, lengths, strict=True)):
        want = max(0.2, end - start)
        dest = work / f"sync_{idx:02d}_{n:02d}.wav"
        # Темп правим МЯГКО: за этими пределами речь слышна как ускоренная
        # плёнка. Остаток добираем тишиной — рот, который двигается лишнюю
        # долю секунды, читается куда спокойнее, чем голос, ушедший вперёд.
        # Замедлять речь НЕЛЬЗЯ, только ускорять. Растянутая на всё окно реплика
        # уползает назад внутри себя: на медленных кусках второго плана LESSON05
        # звук отставал к концу реплики до полутора секунд — заказчик услышал
        # это как «после 25-й секунды началось отставание». Коротка реплика —
        # говорим её СВОИМ темпом от начала окна, а хвост окна домалчиваем.
        tempo = max(1.0, min(_TEMPO_MAX, (have / want) if want > 0 else 1.0))
        if tempo > _TEMPO_OK:
            logger.warning("dialog: план {:02d} реплика {} — темп {:.2f}, речь звучит "
                           "быстрее обычного; зато сказана целиком", idx, n, tempo)
        left = max(0.0, want - have / tempo)
        # Зазор ПЕРЕД репликой не оставляем: он сдвигает голос позже, а жалоба
        # ровно обратная — звук и так отстаёт от губ. Молчание уходит в конец
        # окна, где рот уже закрывается.
        await run_checked("ffmpeg", "-y", "-v", "error", "-i", str(wav),
                          "-af", f"atempo={tempo:.5f},apad",
                          "-t", f"{want:.3f}", "-ar", "44100", "-ac", "1", str(dest))
        logger.info("dialog: план {:02d} реплика {} — {:.2f}с в окно {:.2f}с, "
                    "темп {:.3f}, молчания {:.2f}с", idx, n, have, want, tempo, left)
        pieces.append(dest)

    lst = work / f"sync_{idx:02d}.txt"
    # Путь ПОЛНЫЙ: ffmpeg разбирает список относительно самого списка, и на
    # относительных путях каталог задваивается.
    lst.write_text("".join(f"file '{p.resolve()}'\n" for p in pieces))
    joined = work / f"synced_{idx:02d}.wav"
    await run_checked("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0",
                      "-i", str(lst), "-ar", "44100", "-ac", "1", str(joined))
    return joined


async def _long_take(group: list[int], turns: list[Turn], voiced: list[tuple[Path, float]],
                     start: Path, work: Path, idx: int) -> tuple[Path, Path]:
    """Один план на несколько реплик: общая дорожка, одна генерация.

    Возвращает клип и дорожку, подтянутую под его фактическую длину.
    """
    picked = [turns[i] for i in group]
    wavs = [voiced[i][0] for i in group]
    secs = sum(voiced[i][1] for i in group)

    joined = work / f"take_{idx:02d}.wav"
    if not joined.exists():
        lst = work / f"take_{idx:02d}.txt"
        lst.write_text("".join(f"file '{w}'\n" for w in wavs))
        await run_checked("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0",
                          "-i", str(lst), "-ar", "44100", "-ac", "1", str(joined))

    base = work / f"base_{idx:02d}.mp4"
    if not base.exists():
        base.write_bytes(await higgsfield_mcp.animate_speaking(
            start.read_bytes(), joined.read_bytes(), _take_prompt(picked), duration=secs))
    seg = await _normalize(base, work, idx)
    # Сперва пробуем уложить КАЖДУЮ реплику в её окно на клипе: модель ведёт
    # реплики своим темпом, и подгонка одной общей длины оставляет расхождение
    # губ и слов до секунды. Не сошлось — откатываемся на общую длину.
    windows = await _mouth_windows(seg, [t.who for t in picked],
                                   boxes=await _mouth_boxes(seg, work, idx))
    if windows:
        return seg, await _fit_turns_to_mouths(wavs, windows, work, idx)
    return seg, await _fit_audio_to_clip(joined, seg, work, idx)


async def build_dialog(turns: list[Turn], work: Path, task_id: int | None = None) -> bytes:
    """Реплики → готовый ролик. Без базы и без LLM: этим же кодом можно собрать
    диалог руками с сервера по заранее написанным репликам (`scripts/gen.py`).

    `task_id` нужен только для отметок о прогрессе на панели.
    """
    # Очереди требует только цепочка базовых клипов: каждый начинается с хвоста
    # предыдущего, иначе герои телепортируются между репликами. Всё остальное —
    # озвучка, липсинк, вклейка — от соседей не зависит и идёт параллельно.
    # Замер на живом ролике: 8 реплик по очереди — 54 минуты, из них 52 на сцены.
    voiced = await asyncio.gather(*(_voice(turn, work) for turn in turns))
    voices = [wav for wav, _ in voiced]
    for turn, (wav, _) in zip(turns, voiced, strict=True):
        await mark(task_id, AssetKind.voice, str(wav), {"turn": turn.idx, "who": turn.who})
    # Смету считаем ЗДЕСЬ: озвучка готова, значит длительность каждой сцены
    # известна точно, и оценка перестаёт быть гаданием.
    seconds = sum(round(secs) for _, secs in voiced)
    shot = len(list(work.glob("base_*.mp4")))
    warning = await media.preflight(
        max(0, seconds - shot * 6) * settings.dialog_credits_per_second,
        what=f"{len(turns)} сцен ({seconds} секунд)")
    if warning:
        await notify(task_id, warning)
    await notify(task_id, f"🎙 Озвучены все {len(turns)} реплик.\n"
                          f"🎬 Снимаю {len(turns)} сцен, это примерно "
                          f"{_eta_minutes(len(turns))} минут.")

    # Монтаж планами: реплика снимается с настоящей точки съёмки, остаток
    # уходит на реакцию слушателя и перебивки. Заказчик выбрал этот формат по
    # образцу; заодно отпадают длинный план со всеми его бедами — уползающий
    # цветокор, шов на стыке, подгонка дорожки под окна ртов.
    if settings.dialog_montage and dialog_shots.available():
        await notify(task_id, f"🎙 Озвучены все {len(turns)} реплик.\n"
                              f"🎬 Снимаю диалог планами — как в утверждённом образце.")
        shots = await dialog_shots.build(turns, voices, [s for _, s in voiced], work)
        for n, shot in enumerate(shots):
            await mark(task_id, AssetKind.avatar, str(shot), {"shot": n})
        return await dialog_shots.assemble(shots, voices, work)

    # Длинный план: сколько реплик влезает в один клип, столько и снимаем разом.
    # Стык — это пересъём фона со стоп-кадра, то есть заново перерисованная
    # комната (замер по DIALOG16: уход фона 7 уровней после первого стыка, 16
    # после второго). Чем меньше стыков, тем меньше нечему копиться.
    limit = higgsfield_mcp.speech_limit()
    if settings.dialog_native_speech and settings.dialog_long_take and limit > 15:
        groups = _group_turns(turns, [s for _, s in voiced], limit)
        await notify(task_id, f"🎙 Озвучены все {len(turns)} реплик.\n"
                              f"🎬 Снимаю {len(groups)} "
                              f"{'план' if len(groups) == 1 else 'плана'} "
                              f"на {len(turns)} реплик — без склеек внутри плана.")
        takes: list[Path] = []
        tracks: list[Path] = []
        start = work / "start_00.png"
        await run_checked("ffmpeg", "-y", "-v", "error", "-i", str(MASTER),
                          "-frames:v", "1", str(start))
        for idx, group in enumerate(groups):
            seg, track = await _long_take(group, turns, voiced, start, work, idx)
            scene = await _compose(seg, [], work, idx)
            await mark(task_id, AssetKind.avatar, str(scene),
                       {"take": idx, "turns": [turns[i].idx for i in group]})
            takes.append(scene)
            tracks.append(track)
            if idx + 1 < len(groups):
                raw = work / f"base_{idx:02d}.mp4"
                start = await _seed(raw if raw.exists() else seg,
                                    work / f"start_{idx + 1:02d}.png")
        return await _assemble(takes, tracks, work)

    lost_all: list[str] = []

    async def finish(turn: Turn, seg: Path, wav: Path, secs: float) -> Path:
        if settings.dialog_native_speech:
            # Губы уже ведёт сама модель: остаётся только банка с надписью.
            scene, lost = await _compose(seg, [], work, turn.idx), []
        else:
            scene, lost = await _heads(turn, seg, wav, secs, work)
        lost_all.extend(lost)
        # Поштучные «снято сцен: k из N» не шлём — см. `story.py`: заказчик
        # просил убрать эту череду сообщений. Отметка в базе остаётся.
        await mark(task_id, AssetKind.avatar, str(scene), {"turn": turn.idx, "who": turn.who})
        return scene

    tasks: list[asyncio.Task[Path]] = []
    start = work / "start_00.png"
    await run_checked("ffmpeg", "-y", "-v", "error", "-i", str(MASTER),
                      "-frames:v", "1", str(start))

    async def one(turn: Turn, wav: Path, secs: float, first: Path) -> Path:
        seg = await _base_clip(turn, first, secs, work, voice=wav)
        if settings.dialog_native_speech:
            # Клип пришёл своей длины, и говорит модель по ней же — значит под
            # неё подгоняется дорожка, иначе губы отстают от слов.
            voices[turn.idx] = await _fit_audio_to_clip(wav, seg, work, turn.idx)
        return seg

    if settings.dialog_chain_scenes:
        # Цепочкой сцены снимаются ТОЛЬКО по очереди: каждая начинается с хвоста
        # предыдущей, раньше это и делало сборку длинной.
        for turn, (wav, secs) in zip(turns, voiced, strict=True):
            seg = await one(turn, wav, secs, start)
            raw = work / f"base_{turn.idx:02d}.mp4"
            start = await _seed(raw if raw.exists() else seg,
                                work / f"start_{turn.idx + 1:02d}.png")
            tasks.append(asyncio.create_task(finish(turn, seg, wav, secs)))
    else:
        # Все сцены стартуют с ОДНОГО мастер-кадра, значит друг от друга не
        # зависят — и снимать их можно разом. Восемь сцен по очереди занимали
        # 50 минут; параллельно упираемся только в лимит подписки (шесть видео),
        # то есть примерно в два захода вместо восьми.
        room = asyncio.Semaphore(max(1, settings.media_parallel_videos))

        async def shoot(turn: Turn, wav: Path, secs: float) -> Path:
            async with room:
                return await one(turn, wav, secs, start)

        segs = await asyncio.gather(*(shoot(t, w, s)
                                      for t, (w, s) in zip(turns, voiced, strict=True)))
        for turn, seg, (wav, secs) in zip(turns, segs, voiced, strict=True):
            tasks.append(asyncio.create_task(finish(turn, seg, wav, secs)))

    scenes = list(await asyncio.gather(*tasks))
    if lost_all:
        await notify(task_id, "⚠️ Синхрон губ не получился в сценах: "
                              + ", ".join(sorted(lost_all)) + ". Ролик собран, но там рот "
                              "живёт своей жизнью — можно пересобрать эти сцены.")
    return await _assemble(scenes, voices, work)


async def run_dialog_pipeline(task_id: int) -> None:
    async with get_session() as session:
        task = await session.get(Task, task_id)
        if task is None:
            logger.error("dialog: task_id={} не найдена", task_id)
            return
        task.status = TaskStatus.in_progress

    logger.info("dialog: task_id={} старт", task_id)

    try:
        async with get_session() as session:
            task = await session.get(Task, task_id)

        transcript = await step_transcribe(task)
        brief = transcript or task.brief_text or task.title
        approved, note = task.script_approved, task.script_note

        work = WORK_ROOT / f"dialog_{task_id}"
        work.mkdir(parents=True, exist_ok=True)
        logger.info("dialog: рабочий каталог {}", work)

        # Реплики фиксируем на диске: перезапуск после падения обязан продолжить
        # ТОТ ЖЕ диалог, иначе уже снятые сцены не подойдут к новому тексту.
        plan = work / "turns.json"
        if plan.exists():
            turns = [Turn(idx=i, **d) for i, d in enumerate(json.loads(plan.read_text("utf-8")))]
            logger.info("dialog: продолжаем прежний диалог, {} реплик", len(turns))
        else:
            turns = _split_long(await make_dialog(
                brief, max_turns=settings.dialog_max_turns, note=note))
            plan.write_text(json.dumps(
                [{"who": t.who, "text": t.text, "mood": t.mood} for t in turns],
                ensure_ascii=False, indent=2,
            ), "utf-8")
        await mark(task_id, AssetKind.script, str(plan), {"turns": len(turns)},
                   say=f"✍️ Сценарий готов: {len(turns)} реплик.")
        if settings.script_review and not approved:
            await hold_for_review(task_id, dialog_script_text(turns))
            return
        mp4 = await build_dialog(turns, work, task_id=task_id)

        key = f"tasks/{task_id}/render.mp4"
        storage.put(settings.s3_bucket_renders, key, mp4, "video/mp4")
        async with get_session() as session:
            session.add(Asset(
                task_id=task_id, kind=AssetKind.render, s3_key=key, mime="video/mp4",
                meta_json={"size_bytes": len(mp4), "pipeline": "dialog", "turns": len(turns)},
            ))
        logger.info("dialog: task_id={} готово, {} байт", task_id, len(mp4))
        # Отправляем сам файл, а не сообщение о нём: по задаче #37 заказчица
        # получила «лежит в архиве» и спросила, где ролик.
        caption = f"🎬 <b>#{task_id}</b> · {escape(task.title[:60])}\nГотов."
        if await prepare_send(task_id, work / "dialog.mp4"):
            await send_render(task_id, caption)
        else:
            await notify(task_id, "✅ Ролик готов. Файл великоват для личных сообщений, "
                                  f"заберите частями: /archive {task_id}")

        await step_mark_review(task_id, qc_result={"passed": True, "pipeline": "dialog"})

        # Тест составляем ЗДЕСЬ, пока реплики на руках: под роликом в группе
        # должна быть рабочая ссылка, а не обещание.
        made = await ensure_test(task_id, task.title, dialog_script_text(turns))
        if made:
            await notify(task_id, f"📝 Тест к уроку готов: {made} вопросов.")

        if settings.telegram_channel_id and settings.publish_to_channel:
            try:
                num_parts = await prepare_publish_parts(task_id)
                await notify_publish(task_id, num_parts)
            except Exception:
                logger.exception("dialog: подготовка публикации не прошла, task_id={}", task_id)

    except Exception as exc:
        logger.exception("dialog: task_id={} упало: {}", task_id, exc)
        await notify(task_id, f"⛔️ Сборка остановилась: {_human(exc)}")
        async with get_session() as session:
            t = await session.get(Task, task_id)
            if t:
                t.status = TaskStatus.failed
                t.error = str(exc)
