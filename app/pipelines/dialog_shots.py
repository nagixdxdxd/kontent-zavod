"""Диалог планами: реплика снимается с настоящей точки, а не кропается.

Заказчик дал образец (`IMG_6394.MP4`) и потребовал такой же монтаж. Разбор
образца: 78 секунд, 23 плана, средний 3.4 секунды. Объём там даёт не нарезка, а
настоящая смена точки съёмки, предмет на переднем плане и планы-детали без лиц.

Почему НЕ кроп одного кадра. Первую версию я собрал кропами общего плана —
заказчик назвал монтаж ужасным, и был прав: камера между планами не сдвигается
ни на градус, значит по правилу тридцати градусов каждый рез выходит
джамп-катом, а фон не смещается и объёма не возникает.

Правила, по которым расставлены планы (из образца и из ремесла):
  · НЕ начинать с общего. Заказчик выбрал началом план через плечо и отверг
    общий; образец тоже открывается крупным, а общий даёт на девятой секунде;
  · реплика начинается на говорящем и уходит на РЕАКЦИЮ слушателя — в диалоге
    лицо слушающего важнее лица говорящего;
  · общий — редко, для передышки; на длинной реплике перебивка-деталь идёт
    ПОВЕРХ продолжающейся речи;
  · соседние планы разнесены точкой съёмки, а не только крупностью.

Побочная выгода: длинный план держать больше не нужно, и вместе с ним отпадают
уползающий цветокор, шов на стыке и подгонка дорожки под окна ртов — каждый
план снимается ровно под свой кусок озвучки.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import httpx
from loguru import logger

from app.agents.dialog import Turn
from app.config import settings
from app.integrations import higgsfield_mcp, replicate
from app.montage.ffmpeg import probe, run_checked

ASSETS = Path(__file__).resolve().parents[2] / "assets"
ANGLES = ASSETS / "angles"
BROLL = ASSETS / "broll"

SIZE = (1920, 1080)
FPS = 24

# Модель принимает только целые секунды и не меньше четырёх: реплику короче
# показываем целиком, длинную — режем на видимую часть и перебивки.
MIN_SHOT = 4.0
# Заказчик по ролику 08.09: «слишком много всего, в конце каша». Говорящего
# держим дольше, режем реже: перебивка — только когда хвост реплики сам по
# себе план, а в финальных двух репликах резов нет вовсе.
MAX_SAY = 8.0
# Короче этого перебивка не ставится — говорящий дорассказывает сам.
MIN_REST = 2.5
# Планов-деталей не бывает на хвосте короче этого: деталь плюс реакция на
# трёх секундах и есть та самая «каша».
MIN_INSERT_REST = 4.0
# Последние реплики — развязка: зритель должен видеть, кто и что сказал, а не
# банку и кивки. Общий план и перебивки здесь запрещены.
CLOSING_TURNS = 2


# Разгон модели. Первые кадры клипа — ещё почти исходный стилл: на ролике задачи
# 53 владелец начинал артикулировать через секунду после первого слова, хотя
# дорожка стартовала с нуля. Поэтому у дорожки, которую слышит модель, впереди
# стоит секунда тишины, и в готовый план этот разгон не попадает.
LEAD = 1.0


def ask_seconds(seconds: float) -> int:
    """Сколько секунд просить у модели под план длиной `seconds`.

    Целое число и не меньше четырёх — короче модель просто не снимает. Сверх
    плана нужен ещё разгон `LEAD`. Лишнее потом отрезается, и платим мы всё
    равно за минимум: 2.4-секундный план стоит столько же, сколько
    четырёхсекундный.
    """
    return max(int(MIN_SHOT), math.ceil(LEAD + seconds - 1e-6))

# Ракурсы под говорящего. Через плечо — основа, общий даёт передышку.
SPEAK_ANGLE = {"owner": "ots_left_fix", "manager": "ots_right_fix"}
WIDE_ANGLE = "wide_jar"
# Перебивки сняты один раз и переиспользуются между уроками: липсинк им не
# нужен, а герои и локация те же.
REACT = {"owner": "react_owner", "manager": "react_manager"}
INSERTS = ("insert_jar", "insert_open")

# Как герои одеты НА РАКУРСАХ. Описание обязано совпадать с кадром: пока здесь
# стояла «серая футболка» от прежних, выдуманных героев, модель переодевала
# продавца посреди реплики.
_WHO = {
    "owner": "the older man with the salt-and-pepper beard in the dark green shirt",
    "manager": "the younger man with the short dark beard, in a dark jacket over a white shirt",
}
_OTHER = {"owner": "manager", "manager": "owner"}

# Размер банки задаём В САНТИМЕТРАХ. Пока в задании стояло «крупно на переднем
# плане», модель раздувала её до размера бочки — заказчик это и забраковал.
# Предмет на переднем плане держит объём положением, а не размером.
# Банка описана по съёмке 30.06 (`assets/product/aa_wto_jar_lid_medallion.jpg`):
# приземистая, с золотой печатью НА КРЫШКЕ и чёрно-золотой этикеткой. Пока
# печати не было в описании, модель рисовала пустую стеклянную крышку и
# кремовую этикетку — заказчик такую банку своей не признал.
_JAR = ("The small glass jar of tobacco stays exactly where it is on the table and keeps "
        "its real size — squat, wider than it is tall, no bigger than the tea glass beside "
        "it. A gold wire bail clamp holds its clear glass lid, a round gold medallion sits "
        "on top of the lid, and its body wears a black label with ornate gold borders. "
        "Nobody touches it. ")
_STAGE = (
    "The premium dark hookah lounge from the reference frame: brown tufted leather Chesterfield "
    "couches, black panelled walls with slim gold trim, marble inserts, a crystal chandelier "
    "and warm amber sconces, hookah smoke drifting. The men behave like real people in an "
    "unhurried evening "
    "conversation: relaxed posture, easy natural gestures, unforced expressions. One "
    "continuous shot, documentary realism, natural skin texture. No cuts, no scene change."
)
_LISTEN = (
    "The other man LISTENS IN SILENCE: his lips stay CLOSED, he does not say a word, but he "
    "reacts like a real person — unhurried breathing, natural blinks, small nods, his gaze "
    "on his companion."
)


# Головы на общем плане (по `wide_jar.png`, 1920×1080): x, y, w, h. Нужны,
# чтобы закрыть рот СЛУШАЮЩЕМУ: модель речи открывает рот обоим (на ролике
# 07.09 владелец «говорил» вместе с продавцом на 24-й секунде), а липсинк по
# дорожке ведёт все лица в кадре. Слушающему делаем свой проход с тишиной по
# кропу его головы и вклеиваем обратно овальной маской.
WIDE_HEADS = {"manager": (364, 298, 520, 460), "owner": (1070, 312, 520, 460)}


@dataclass(frozen=True)
class Shot:
    """Один план готового ролика."""
    kind: str          # say | react | insert
    source: str        # ракурс для съёмки или имя готовой перебивки
    turn: int          # к какой реплике относится
    seconds: float


def available() -> bool:
    """Есть ли всё, из чего собирается такой монтаж."""
    stills = [ANGLES / f"{n}.png" for n in
              (*SPEAK_ANGLE.values(), WIDE_ANGLE)]
    clips = [BROLL / f"{n}.mp4" for n in (*REACT.values(), *INSERTS)]
    missing = [p.name for p in (*stills, *clips) if not p.exists()]
    if missing:
        logger.warning("dialog: нет материала для монтажа планами: {}", ", ".join(missing))
    return not missing


def plan(turns: list[Turn], seconds: list[float]) -> list[Shot]:
    """Раскадровка: что показывать на каждой секунде каждой реплики.

    Говорящего показываем не дольше `MAX_SAY` — дальше зритель устаёт от одного
    лица, и остаток реплики уходит на слушателя или на предмет. Именно это
    отличает монтаж от нарезки: перебивка идёт ПОВЕРХ речи, а не в паузе.
    """
    shots: list[Shot] = []
    closing = max(0, len(turns) - CLOSING_TURNS)
    for i, (turn, total) in enumerate(zip(turns, seconds, strict=True)):
        ending = i >= closing
        # Каждая третья реплика — с общего плана: пауза для глаза и заодно
        # напоминание, где герои сидят. Первая реплика общей не бывает никогда,
        # финальные — тоже: развязку смотрят в лицо.
        angle = WIDE_ANGLE if i and i % 3 == 2 and not ending else SPEAK_ANGLE[turn.who]
        say = min(MAX_SAY, total)
        # Хвост короче `MIN_REST` планом не считается — мелькнёт и пропадёт:
        # на ролике 07.09 реакция в 0.63 с на 26-й секунде читалась как
        # «вылез какой-то клип». В развязке хвоста нет вообще, если реплика
        # влезает в один клип модели.
        if total - say < MIN_REST or (ending and total <= 20.0):
            say = total
        shots.append(Shot("say", angle, i, round(say, 2)))

        rest = round(total - say, 2)
        if rest < 0.3:
            continue
        # Длинную реплику разбавляем предметом, короткую — только реакцией.
        if rest >= MIN_INSERT_REST:
            half = round(rest / 2, 2)
            shots.append(Shot("insert", INSERTS[i % len(INSERTS)], i, half))
            shots.append(Shot("react", REACT[_OTHER[turn.who]], i, round(rest - half, 2)))
        else:
            shots.append(Shot("react", REACT[_OTHER[turn.who]], i, rest))
    return shots


# Чем один заход на ракурс отличается от следующего. Без этого возврат на тот
# же ракурс давал ТУ ЖЕ картинку: замер по ролику задачи 53 — средняя разница
# кадров между планами одного ракурса 0.03–0.09 при шкале 0..1, то есть кадр
# буквально повторялся. Заказчик увидел это как «зацикленные анимации».
_MOVES = (
    "The camera drifts slowly to the left and settles.",
    "The camera pushes in a few centimetres.",
    "The camera drifts slowly to the right and settles.",
    "The camera eases back a little, widening the frame.",
)
_BEATS = (
    "He leans forward slightly as he speaks.",
    "He sits back and gestures with an open hand.",
    "He tilts his head and lifts his eyebrows on the key word.",
    "He turns a little more toward his companion as he talks.",
)


def _prompt(turn: Turn, angle: str, take: int = 0) -> str:
    """Задание на съёмку. `take` — какой это по счёту заход на тот же ракурс.

    От захода к заходу меняются движение камеры и пластика героя: иначе модель
    оживляет один и тот же кадр одинаково, и монтаж читается как зацикленная
    гифка.
    """
    speaker = _WHO[turn.who]
    move = _MOVES[take % len(_MOVES)]
    beat = _BEATS[take % len(_BEATS)]
    if angle == WIDE_ANGLE:
        # Лицом в камеру — не вкусовщина: на общем плане задачи 53 модель
        # развернула обоих в профиль друг к другу, и губы стало не прочитать
        # ни глазом, ни липсинку (см. project_dialog_solo_recipe: профиль
        # ломает синхрон у трёх моделей подряд).
        frame = (f"Wide two-shot from table level: {speaker} speaks, {turn.mood}, his lips "
                 f"move in sync with the audio track, while {_WHO[_OTHER[turn.who]]} listens "
                 f"beside him. Both men keep their faces toward the camera, shoulders square "
                 f"to the lens, mouths fully visible; they glance at each other only with "
                 f"their eyes and never turn their heads into profile. {move} {beat} ")
    else:
        frame = (f"Over-the-shoulder shot: {speaker} speaks to his companion, {turn.mood}, "
                 f"his lips move in sync with the audio track, easy natural gestures. The "
                 f"other man's shoulder and the back of his head stay large and out of focus "
                 f"in the foreground. {move} {beat} ")
    return frame + _JAR + _LISTEN + " " + _STAGE


def still_for(source: str, take: int) -> Path:
    """Исходный кадр ракурса. Если сняты варианты — чередуем их по заходам."""
    variants = sorted(ANGLES.glob(f"{source}_v*.png"))
    if not variants:
        return ANGLES / f"{source}.png"
    pool = [ANGLES / f"{source}.png", *variants]
    return pool[take % len(pool)]


async def _shoot(shot: Shot, turn: Turn, voice: Path, work: Path, n: int,
                 take: int = 0) -> Path:
    """Речевой план: снимаем ровно ту часть реплики, где героя видно.

    Платим за показанные секунды, а не за всю реплику: остальное закрывают
    перебивки, которые уже сняты и ничего не стоят.

    Модель отдаёт ЦЕЛЫЕ секунды и не меньше четырёх: на ролике задачи 53 план в
    2.4 с вернулся четырёхсекундным, а дорожка склеена из точных длительностей —
    картинка уехала от звука и дальше накапливала расхождение. Поэтому просим
    целое число секунд, а вернувшийся клип РЕЖЕМ до запланированной длины.

    Резать мало: речь модель раскладывает по ВСЕЙ длине клипа, а не по дорожке.
    Покадровый разбор того же ролика: реплика продавца в 2.4 с, а рот шевелится
    все четыре секунды, и владелец ещё договаривает, когда звучит уже чужая
    реплика. Значит, дорожка для модели обязана быть длиной ровно с клип: впереди
    разгон `LEAD`, после реплики — тишина до целой секунды. Тогда рот открывается
    там, где начинается слово, и закрывается вместе с ним.
    """
    dest = work / f"shot_{n:02d}.mp4"
    if dest.exists():
        return dest
    ask = ask_seconds(shot.seconds)
    part = work / f"part_{n:02d}.wav"
    if not part.exists():
        lead_ms = int(LEAD * 1000)
        await run_checked(
            "ffmpeg", "-y", "-v", "error", "-i", str(voice), "-af",
            f"atrim=0:{shot.seconds:.2f},asetpts=PTS-STARTPTS,"
            f"adelay={lead_ms}:all=1,apad=whole_dur={ask}",
            "-ar", "44100", "-ac", "1", str(part),
        )
    still = still_for(shot.source, take)
    logger.info("dialog: план {:02d} — реплика {}, {}, {:.1f}с (заход {}, кадр {})",
                n, shot.turn, shot.source, shot.seconds, take, still.name)
    raw = work / f"raw_{n:02d}.mp4"
    if not raw.exists():
        raw.write_bytes(await higgsfield_mcp.animate_speaking(
            still.read_bytes(), part.read_bytes(),
            _prompt(turn, shot.source, take), duration=ask))
    got = (await probe(raw)).duration_sec
    if got + 0.05 < LEAD + shot.seconds:
        logger.warning("dialog: план {:02d} вернулся короче плана — {:.2f}с вместо {:.2f}с",
                       n, got, LEAD + shot.seconds)
    cut = work / f"cut_{n:02d}.mp4"
    await run_checked(
        "ffmpeg", "-y", "-v", "error", "-ss", f"{LEAD:.2f}", "-i", str(raw),
        "-t", f"{shot.seconds:.2f}",
        "-vf", f"scale={SIZE[0]}:{SIZE[1]},fps={FPS},format=yuv420p", "-an",
        "-c:v", "libx264", "-crf", "17", "-preset", "medium", str(cut),
    )
    if not settings.dialog_lipsync_pass:
        cut.rename(dest)
        return dest
    say = work / f"say_{n:02d}.wav"
    await run_checked("ffmpeg", "-y", "-v", "error", "-i", str(voice),
                      "-t", f"{shot.seconds:.2f}", "-ar", "44100", "-ac", "1", str(say))
    listener = _OTHER[turn.who] if shot.source == WIDE_ANGLE else None
    return await _lipsync_pass(cut, say, dest, shot.seconds, n, listener=listener)


async def _lipsync_pass(cut: Path, say: Path, dest: Path, seconds: float, n: int,
                        *, listener: str | None = None) -> Path:
    """Губы по дорожке поверх снятого плана.

    Нативная речь модели двигает рот примерно в такт, но не складывает слова:
    покадровый разбор 07.09 — губные п/б/м сомкнуты в 5 случаях из 9, и рот
    «говорит» в тишине так же, как в речи. Липсинк-модель рисует губы по самой
    дорожке: 8 из 9, а сдвига нет по построению, потому что кадр и звук у неё
    один и тот же отрезок. Отказ модели план не роняет — остаётся снятый.
    """
    synced = dest.with_name(f"sync_{n:02d}.mp4")
    if not synced.exists():
        try:
            async with httpx.AsyncClient(timeout=180.0) as client:
                vid_url = await replicate.upload(client, cut.read_bytes(), cut.name)
                aud_url = await replicate.upload(client, say.read_bytes(), say.name)
            synced.write_bytes(await replicate.lipsync(vid_url, aud_url, label=f"план {n:02d}"))
        except Exception as exc:  # noqa: BLE001 — внешняя модель, падает изнутри
            logger.error("dialog: липсинк плана {:02d} не вышел, беру снятый: {}",
                         n, str(exc)[:160])
            cut.rename(dest)
            return dest
    if listener:
        synced = await _hush_listener(synced, seconds, n, listener)
    # Модель отдаёт свой контейнер и свою длину — приводим к общему знаменателю.
    await run_checked(
        "ffmpeg", "-y", "-v", "error", "-i", str(synced), "-t", f"{seconds:.2f}",
        "-vf", f"scale={SIZE[0]}:{SIZE[1]},fps={FPS},format=yuv420p", "-an",
        "-c:v", "libx264", "-crf", "17", "-preset", "medium", str(dest),
    )
    return dest


async def _hush_listener(synced: Path, seconds: float, n: int, who: str) -> Path:
    """Закрыть рот слушающему на общем плане: липсинк его головы под тишину.

    Кроп головы → липсинк с немой дорожкой той же длины → обратно в кадр
    овальной растушёванной маской (см. `headswap.feather_mask`: прямые края
    читаются рамкой). Любой сбой — оставляем как есть: план с говорящим
    слушателем хуже, чем без него, но лучше, чем ничего.
    """
    from app.montage.headswap import feather_mask

    x, y, w, h = WIDE_HEADS[who]
    work = synced.parent
    crop = work / f"hush_{n:02d}_crop.mp4"
    quiet = work / f"hush_{n:02d}_silence.wav"
    patch = work / f"hush_{n:02d}_sync.mp4"
    mask = work / f"hush_{n:02d}_mask.png"
    out = work / f"hush_{n:02d}.mp4"
    if out.exists():
        return out
    try:
        await run_checked("ffmpeg", "-y", "-v", "error", "-i", str(synced), "-t", f"{seconds:.2f}",
                          "-vf", f"scale={SIZE[0]}:{SIZE[1]},crop={w}:{h}:{x}:{y},fps={FPS}",
                          "-an", "-c:v", "libx264", "-crf", "17", "-preset", "medium", str(crop))
        await run_checked("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                          "anullsrc=r=44100:cl=mono", "-t", f"{seconds:.2f}", str(quiet))
        if not patch.exists():
            async with httpx.AsyncClient(timeout=180.0) as client:
                vid_url = await replicate.upload(client, crop.read_bytes(), crop.name)
                aud_url = await replicate.upload(client, quiet.read_bytes(), quiet.name)
            patch.write_bytes(await replicate.lipsync(vid_url, aud_url, label=f"тишина {n:02d}"))
        feather_mask(mask, (0, 0, w, h), blur=40, size=(w, h))
        await run_checked(
            "ffmpeg", "-y", "-v", "error", "-i", str(synced), "-i", str(patch), "-i", str(mask),
            "-filter_complex",
            f"[1:v]scale={w}:{h},fps={FPS}[p];[p][2:v]alphamerge[a];"
            f"[0:v]scale={SIZE[0]}:{SIZE[1]},fps={FPS}[b];[b][a]overlay={x}:{y}:shortest=1",
            "-an", "-c:v", "libx264", "-crf", "17", "-preset", "medium", str(out),
        )
    except Exception as exc:  # noqa: BLE001 — внешняя модель, падает изнутри
        logger.error("dialog: не вышло закрыть рот слушающему на плане {:02d}: {}", n, str(exc)[:160])
        return synced
    return out


async def _slice(src: Path, dest: Path, start: float, seconds: float) -> Path:
    """Кусок готовой перебивки, приведённый к общему знаменателю."""
    await run_checked(
        "ffmpeg", "-y", "-v", "error", "-ss", f"{start:.2f}", "-t", f"{seconds:.2f}",
        "-i", str(src), "-vf", f"scale={SIZE[0]}:{SIZE[1]},fps={FPS},format=yuv420p",
        "-an", "-c:v", "libx264", "-crf", "17", "-preset", "medium", str(dest),
    )
    return dest


async def build(turns: list[Turn], voices: list[Path], seconds: list[float],
                work: Path) -> list[Path]:
    """Снимает и режет все планы ролика. Возвращает их по порядку."""
    shots = plan(turns, seconds)
    said = sum(s.seconds for s in shots if s.kind == "say")
    logger.info("dialog: раскадровка — {} планов, из них речевых {:.0f}с из {:.0f}с",
                len(shots), said, sum(seconds))

    # Один и тот же кусок перебивки, показанный дважды, бросается в глаза —
    # поэтому каждый раз берём её с нового места.
    used: dict[str, float] = {}
    # Который раз подряд мы возвращаемся на этот ракурс. От этого числа зависят
    # движение камеры, пластика героя и выбор варианта исходного кадра — иначе
    # каждый возврат даёт ту же самую картинку.
    takes: dict[str, int] = {}
    out: list[Path] = []
    for n, shot in enumerate(shots):
        if shot.kind == "say":
            take = takes.get(shot.source, 0)
            takes[shot.source] = take + 1
            out.append(await _shoot(shot, turns[shot.turn], voices[shot.turn],
                                    work, n, take))
            continue
        src = BROLL / f"{shot.source}.mp4"
        have = (await probe(src)).duration_sec
        start = used.get(shot.source, 0.0)
        if start + shot.seconds > have:
            start = 0.0
        used[shot.source] = start + shot.seconds
        out.append(await _slice(src, work / f"shot_{n:02d}.mp4", start, shot.seconds))
    return out


async def assemble(shots: list[Path], voices: list[Path], work: Path) -> bytes:
    """Планы встык плюс сплошная дорожка. Наплывов нет: они сдвигают звук."""
    vl = work / "_shots.txt"
    vl.write_text("".join(f"file '{p.resolve()}'\n" for p in shots))
    video = work / "_shots.mp4"
    await run_checked("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0",
                      "-i", str(vl), "-c", "copy", str(video))

    al = work / "_voice.txt"
    al.write_text("".join(f"file '{p.resolve()}'\n" for p in voices))
    audio = work / "_voice.wav"
    await run_checked("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0",
                      "-i", str(al), "-ar", "44100", "-ac", "1", str(audio))

    out = work / "dialog_montage.mp4"
    grade = ["-vf", settings.dialog_grade] if settings.dialog_grade else []
    await run_checked(
        "ffmpeg", "-y", "-v", "error", "-i", str(video), "-i", str(audio), *grade,
        "-r", str(FPS), "-c:v", "libx264", "-crf", "17", "-preset", "medium",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-shortest", str(out),
    )
    return out.read_bytes()
