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

from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from app.agents.dialog import Turn
from app.config import settings
from app.integrations import higgsfield_mcp
from app.montage.ffmpeg import probe, run_checked

ASSETS = Path(__file__).resolve().parents[2] / "assets"
ANGLES = ASSETS / "angles"
BROLL = ASSETS / "broll"

SIZE = (1920, 1080)
FPS = 24

# Модель принимает только целые секунды и не меньше четырёх: реплику короче
# показываем целиком, длинную — режем на видимую часть и перебивки.
MIN_SHOT = 4.0
MAX_SAY = 6.0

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
    for i, (turn, total) in enumerate(zip(turns, seconds, strict=True)):
        # Каждая третья реплика — с общего плана: пауза для глаза и заодно
        # напоминание, где герои сидят. Первая реплика общей не бывает никогда.
        angle = WIDE_ANGLE if i and i % 3 == 2 else SPEAK_ANGLE[turn.who]
        say = min(MAX_SAY, total)
        # Хвост короче полусекунды планом не считается — мелькнёт и пропадёт.
        # Полсекунды же вполне план: в образце самый короткий именно такой.
        if total - say < 0.6:
            say = total
        shots.append(Shot("say", angle, i, round(say, 2)))

        rest = round(total - say, 2)
        if rest < 0.3:
            continue
        # Длинную реплику разбавляем предметом, короткую — только реакцией.
        if rest >= 3.0:
            half = round(rest / 2, 2)
            shots.append(Shot("insert", INSERTS[i % len(INSERTS)], i, half))
            shots.append(Shot("react", REACT[_OTHER[turn.who]], i, round(rest - half, 2)))
        else:
            shots.append(Shot("react", REACT[_OTHER[turn.who]], i, rest))
    return shots


def _prompt(turn: Turn, angle: str) -> str:
    speaker = _WHO[turn.who]
    if angle == WIDE_ANGLE:
        frame = (f"Wide two-shot from table level: {speaker} speaks, {turn.mood}, his lips "
                 f"move in sync with the audio track, while {_WHO[_OTHER[turn.who]]} listens "
                 f"beside him. Slow dolly in. ")
    else:
        frame = (f"Over-the-shoulder shot: {speaker} speaks to his companion, {turn.mood}, "
                 f"his lips move in sync with the audio track, easy natural gestures. The "
                 f"other man's shoulder and the back of his head stay large and out of focus "
                 f"in the foreground. Camera drifts a few centimetres sideways, so the "
                 f"background shifts behind him. ")
    return frame + _JAR + _LISTEN + " " + _STAGE


async def _shoot(shot: Shot, turn: Turn, voice: Path, work: Path, n: int) -> Path:
    """Речевой план: снимаем ровно ту часть реплики, где героя видно.

    Платим за показанные секунды, а не за всю реплику: остальное закрывают
    перебивки, которые уже сняты и ничего не стоят.
    """
    dest = work / f"shot_{n:02d}.mp4"
    if dest.exists():
        return dest
    part = work / f"part_{n:02d}.wav"
    if not part.exists():
        await run_checked("ffmpeg", "-y", "-v", "error", "-i", str(voice),
                          "-t", f"{shot.seconds:.2f}", "-ar", "44100", "-ac", "1", str(part))
    logger.info("dialog: план {:02d} — реплика {}, {}, {:.1f}с",
                n, shot.turn, shot.source, shot.seconds)
    dest.write_bytes(await higgsfield_mcp.animate_speaking(
        (ANGLES / f"{shot.source}.png").read_bytes(), part.read_bytes(),
        _prompt(turn, shot.source), duration=shot.seconds))
    return dest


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
    out: list[Path] = []
    for n, shot in enumerate(shots):
        if shot.kind == "say":
            out.append(await _shoot(shot, turns[shot.turn], voices[shot.turn], work, n))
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
