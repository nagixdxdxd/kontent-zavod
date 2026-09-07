"""Формат «история»: эстетичная картинка и закадровый голос.

На экране никто не говорит — идут планы предметов, рук, мест, — а поверх звучит
дикторский текст. Отсюда два следствия: липсинк не нужен вовсе, и дефект
«второй герой открывает рот» структурно невозможен.

Цепочка на реплику: Nano Banana Pro рисует кадр → Kling его оживляет → планы
режутся под смысловые куски закадрового текста и клеятся встык. Эталон —
`test_output/WTO_STORY.mp4`.

Почему кадр рисует картиночная модель, а не видео-модель с нуля: на одной и той
же сцене Nano Banana Pro дал резкость 303 против 142 у собственной композиции
видео-модели. Почему озвучка одним файлом, а не по планам: на склейках рвётся
интонация, а пауза между планами получается механической.
"""
from __future__ import annotations

import asyncio
from html import escape
import json
import math
import re
from hashlib import md5
from pathlib import Path

from loguru import logger

from app import label_check, voice
from app.agents.story import Shot, make_story
from app.config import settings
from app.db.models import Asset, AssetKind, Task, TaskStatus
from app.db.session import get_session
from app.integrations import media
from app.montage.ffmpeg import probe, run_checked
from app.pipelines.status import mark
from app.pipelines.steps import step_mark_review, step_transcribe
from app.publish.deliver import prepare as prepare_send
from app.publish.progress import ask_script, notify, send_render
from app.publish.telegram_channel import notify_publish, prepare_publish_parts
from app.quiz import ensure_test
from app.storage.s3 import storage

FPS = 24
# Рабочий каталог задачи ПОСТОЯННЫЙ, а не временный. Кадры и клипы стоят денег,
# и когда сборка падает на последнем плане (провайдер регулярно уходит в
# перегрузку), перезапуск обязан переиспользовать уже оплаченное, а не платить
# второй раз. Каталог проброшен на диск сервера.
WORK_ROOT = Path(__file__).resolve().parents[2] / "test_output" / "tasks"
# Фотографии реальной продукции, снятые заказчиком.
PRODUCT_DIR = Path(__file__).resolve().parents[2] / "assets" / "product"
# Снимки заведения заказчика: ролики должны идти в ЕГО зале, а не в придуманном.
LOCATION_DIR = Path(__file__).resolve().parents[2] / "assets" / "location"
# Общий план диалога: тот самый зал, которым заказчик уже доволен в формате
# «диалог». Заказчик 07.09: перенести его и в «историю». Снимки заведения дают
# модели материалы, а этот кадр — готовую сборку: свет, точку съёмки, стол с
# банкой; по нему оба формата читаются как один мир.
LOUNGE_MASTER = Path(__file__).resolve().parents[2] / "assets" / "angles" / "wide_jar.png"
# Русская речь идёт примерно 14 знаков в секунду — по этой оценке считаем,
# сколько планов заказать, ещё до синтеза.
CHARS_PER_SEC = 14.0
# Kling принимает только эти длительности.
_ALLOWED_CLIP_SEC = (5, 10)


def story_script_text(shots: list[Shot]) -> str:
    """Сценарий человеческим видом: закадровый текст и на чём план держится."""
    lines = [f"<b>Закадровый текст</b> · {len(shots)} планов\n"]
    for s in shots:
        mark = "🛍 " if s.product else ""
        lines.append(f"{mark}{s.text}")
    return "\n\n".join(lines)[:3500]


async def hold_for_review(task_id: int, text: str) -> None:
    """Ставим задачу на паузу до решения автора."""
    async with get_session() as session:
        task = await session.get(Task, task_id)
        if task:
            task.status = TaskStatus.script_review
    await ask_script(task_id, text)
    logger.info("story: task_id={} ждёт подтверждения сценария", task_id)


def _human(exc: Exception) -> str:
    """Причина отказа человеческим языком.

    Заказчик читает эти строки в телефоне: сырой JSON провайдера ему ничего не
    говорит, а «кончились деньги» говорит всё.
    """
    text = str(exc).lower()
    if "insufficient credit" in text or "not enough credits" in text or "402" in text:
        return "кончились деньги у провайдера видео — пополните счёт и запустите заново"
    if "кредитов" in text and "нужно" in text:
        return str(exc)
    if "quota" in text or "429" in text:
        return "провайдер ограничил частоту запросов, попробуйте позже"
    if "elevenlabs" in text:
        return "не отвечает озвучка"
    if "empty llm response" in text or "модель не ответила" in text:
        return "нейросеть не смогла сформировать сценарий, попробуйте перезапустить задачу (/retry)"
    return str(exc)[:200]


# Масштаб и забивка — две ошибки, названные заказчиком по ролику 17.08: банка в
# кадре выходила «большой», а табак «вбивали в стакан». Правило есть в задании
# сценаристу, но модель про него забывает, поэтому дублируем в коде: так оно
# применяется всегда.
# Банка СТЕКЛЯННАЯ — уточнено заказчиком 18.08. Раньше в описании допускались
# оба варианта, и модель выбирала сама: на пробных кадрах вышли и жестянка, и
# стекло. Пропорции и замок описаны по реальной съёмке 30.06 (`assets/product/
# ac_wto_jar_side.jpg`): «gold seal lid» модель читала как крышку жестянки, а без
# указания высоты рисовала шайбу — заказчик 18.08: «у нас они более узкие, более
# высокие, на видео иногда как шайбы».
_SCALE = ("The product is a SMALL 20-gram GLASS jar with a CLEAR GLASS LID held by a "
          "GOLD WIRE BAIL CLAMP on the side, dark tobacco visible through the glass. "
          "The glass body is SQUAT AND ROUNDED — WIDER THAN IT IS TALL, its height only "
          "about four fifths of its diameter, like a small preserve jar; with the glass "
          "lid on, the whole jar is roughly as tall as it is wide. Never a tall narrow "
          "cylinder, never a slim tube. It fits between two fingers. Keep a hand or a "
          "glass in frame for scale. Not a metal tin, not a screw cap. "
          "ONE jar only, standing upright, close to camera and facing it square, "
          "filling at least a third of the frame height. "
          "ON TOP OF THE GLASS LID sits a round gold foil medallion: a scalloped gold "
          "rim, a black ring bearing WORLD TOBACCO ORIGINAL in gold serif capitals with "
          "the word EXTRACT in RED, and a small dark crest in the centre. "
          "Its label is BLACK with ornate gold borders and reads, "
          "in gold serif capitals, CIGAR TOBACCO on the top line and HOOKAHCIGAR on the "
          "bottom line, with the sharp readable word MEXICO large between them, framed "
          "by a thin gold ornamental border. Every letter is crisp and fully legible.")
# Жестянка лезет и в планы, НЕ помеченные как товарные: сценарист пишет
# «a matte black tin partly visible at the edge» фоном, туда описание банки не
# подставлялось, и в кадре выходила металлическая коробочка. Ловим по слову.
_WRONG_TIN = re.compile(r"\b(tin|tins|metal can|canister|canisters)\b", re.IGNORECASE)
_WRONG_PACKING = re.compile(
    r"\b(pack|packs|packed|packing|press|presses|pressed|pressing|"
    r"stuff|stuffs|stuffed|stuffing|tamp|tamps|tamped|tamping)\b", re.IGNORECASE)
# Как забивают на самом деле — снято на камеру 30.06, клип cam1/C0388: банку
# наклоняют над чашей, табак ложится сам, второй рукой его разравнивают пальцами
# и шилом вровень с бортиком. Никто ничего не приминает.
_RIGHT_PACKING = ("Fingers lay small pinches of tobacco loosely into the bowl straight from "
                  "the tilted jar, then level it flush with the rim with fingertips or a "
                  "thin pick, leaving it airy. No tamping, no stuffing, no pressing down, "
                  "no heaping mound above the rim.")


async def product_refs() -> list[bytes]:
    """Фотографии настоящей продукции для кадров с товаром.

    Без них модель рисует «какую-то банку»: у бренда узнаваемая вещь — круглая
    стеклянная банка с золотой печатью, чёрно-золотая коробка на двенадцать банок и
    чаша с золотой ножкой. Их и подкладываем.

    Первыми идут свежие фото из вкладки «Исходники» (созвон 24.08: «банка то
    наша, то из подворотни») — это самая актуальная правда о товаре; статичный
    каталог добирает остаток. Всего не больше шести: дальше внимание модели
    размывается и банка снова теряется.
    """
    from app.refs import image_refs

    client = await image_refs()
    static = [p.read_bytes() for p in sorted(PRODUCT_DIR.glob("*.jpg"))]
    # Шестое место — за залом из диалога, чтобы и товарный план стоял в нём.
    lounge = _lounge_master()
    return (client + static)[:6 - len(lounge)] + lounge


def location_refs() -> list[bytes]:
    """Снимки зала заказчика — подкладываются в планы БЕЗ товара.

    Словами лаунж описан в задании сценариста, но одного описания мало: «тёмная
    премиальная кальянная» модель понимает как угодно, и каждый план выходил в
    новом помещении. Фотографии держат зал тем же самым — тот же приём, что с
    лицами героев и с банкой.

    В товарные планы их НЕ добавляем: там уже шесть фотографий продукции, а
    дальше внимание модели размывается и банка теряется.
    """
    return _lounge_master() + [p.read_bytes() for p in sorted(LOCATION_DIR.glob("*.jpg"))]


def _lounge_master() -> list[bytes]:
    return [LOUNGE_MASTER.read_bytes()] if LOUNGE_MASTER.exists() else []


# Сколько раз пересматриваем кадр, если на банке не читается название. Кадр
# стоит 2 кредита, оживлённый план — 20, поэтому пересъём кадра дешевле брака.
_LABEL_TRIES = 3
# Чем давим на модель при пересъёме: она срывается на мелком тексте, значит
# банку надо придвинуть и подсветить.
_LABEL_NUDGE = ("Move the jar closer to the camera and turn it square to the lens so the "
                "label fills the centre of the frame in sharp focus, lit clearly enough "
                "to read every letter.")


async def _readable_still(look: str, refs: list[bytes] | None) -> bytes:
    """Кадр с банкой, на которой видно название.

    Заказчик ловил пропажу надписи пять раз: сначала четыре кадра в пробе №34,
    потом ещё один на 1:50 пробы №36, уже после правки задания. Правило в промте
    работает не всегда, поэтому смотрим на результат и переснимаем.
    """
    data = await media.image(look, aspect="16:9", refs=refs)
    for attempt in range(2, _LABEL_TRIES + 1):
        if await label_check.readable(data):
            return data
        logger.info("story: название на банке не вышло, пересъём кадра {} из {}",
                    attempt, _LABEL_TRIES)
        data = await media.image(f"{look} {_LABEL_NUDGE}", aspect="16:9", refs=refs)
    return data


def _clip_seconds(need: float) -> int:
    for allowed in _ALLOWED_CLIP_SEC:
        if need <= allowed + 0.01:
            return allowed
    return _ALLOWED_CLIP_SEC[-1]


def _allocate(shots: list[Shot], total: float) -> list[float]:
    """Раздаёт длительность планам пропорционально длине их текста.

    Зажимает каждый план в допустимые границы и раздаёт остаток тем, кто ещё не
    упёрся в потолок, — иначе один длинный кусок текста съедает больше, чем
    модель умеет сгенерить одним планом.
    """
    lo, hi = settings.story_shot_min_sec, settings.story_shot_max_sec
    weights = [float(max(1, len(s.text))) for s in shots]
    # У добранных планов текста нет, и по длине текста им доставался минимум:
    # 2.5 секунды вместо десяти. Даём им средний вес живого плана, иначе весь
    # остаток валится на последний план, а он длиннее потолка не бывает.
    voiced = [w for s, w in zip(shots, weights, strict=True) if s.text]
    if voiced and len(voiced) < len(shots):
        average = sum(voiced) / len(voiced)
        weights = [w if s.text else average for s, w in zip(shots, weights, strict=True)]
    durs = [total * w / sum(weights) for w in weights]

    for _ in range(8):
        fixed = [i for i, d in enumerate(durs) if d <= lo or d >= hi]
        durs = [min(hi, max(lo, d)) for d in durs]
        gap = total - sum(durs)
        free = [i for i in range(len(durs)) if i not in fixed]
        if abs(gap) < 0.01 or not free:
            break
        share = sum(weights[i] for i in free)
        for i in free:
            durs[i] += gap * weights[i] / share
    durs = [min(hi, max(lo, d)) for d in durs]

    if total - len(durs) * hi > 0.01:
        # Сюда попадать не должны: планы под длинный текст добирает вызывающий.
        logger.warning("story: планов не хватает на {:.1f}с текста, потолок {:.1f}с",
                       total, len(durs) * hi)

    # Остаток раздаём тем планам, у кого остался запас до потолка. Свалить его
    # на последний план нельзя: клип длиннее `hi` модель не снимает, лишние
    # секунды просто пропадали — и с ними хвост речи. Так ролик 33 оборвался на
    # полуслове, недосчитавшись восемнадцати секунд.
    for _ in range(len(durs)):
        gap = total - sum(durs)
        if abs(gap) < 0.01:
            break
        if gap > 0:
            room = [i for i, d in enumerate(durs) if hi - d > 0.01]
            if not room:
                break
            share = gap / len(room)
            for i in room:
                durs[i] += min(share, hi - durs[i])
        else:
            room = [i for i, d in enumerate(durs) if d - lo > 0.01]
            if not room:
                break
            share = -gap / len(room)
            for i in room:
                durs[i] -= min(share, durs[i] - lo)
    return durs


# Планы снимаются ЗАХОДАМИ по числу параллельных генераций. Замер: девять
# планов тремя заходами шли 19 минут, то есть заход ≈ 6.5 минуты. Плюс минуты
# на сценарий, озвучку и сборку.
_MINUTES_PER_WAVE = 6.5
_MINUTES_AROUND = 5


def _eta_minutes(shots: int) -> int:
    at_once = max(1, settings.media_parallel_videos)
    waves = -(-shots // at_once)
    return max(1, round(waves * _MINUTES_PER_WAVE + _MINUTES_AROUND))


async def _voice(text: str, work: Path) -> tuple[Path, float]:
    mp3 = work / "voice.mp3"
    wav = work / "voice.wav"
    if not wav.exists():      # озвучка тоже платная — на перезапуске не повторяем
        # Через `voice.speak`, а не напрямую: он чистит текст и переснимает
        # дубль, если в нём повтор слова или обрыв (жалобы заказчика 17.08).
        mp3.write_bytes(
            await voice.speak(text, settings.story_voice_id, speaker="narrator")
        )
        await run_checked("ffmpeg", "-y", "-v", "error", "-i", str(mp3),
                          "-af", voice.LOUDNORM, "-ar", "44100", "-ac", "1", str(wav))
    return wav, (await probe(wav)).duration_sec


async def _shot_clip(shot: Shot, seconds: float, work: Path) -> Path:
    """Кадр → оживление. Возвращает готовый план нужной длительности."""
    dest = work / f"shot_{shot.idx:02d}.mp4"
    if dest.exists():
        return dest
    # Кадр кэшируем по самому промту, а не по номеру плана: добор планов под
    # длинный текст повторяет уже описанную сцену, и платить за неё дважды незачем.
    jar_in_frame = shot.product or bool(_WRONG_TIN.search(shot.image))
    look = shot.image
    if jar_in_frame:
        if _WRONG_TIN.search(look):
            logger.info("story: план {} — правлю жестянку на банку", shot.idx)
            look = _WRONG_TIN.sub("glass jar", look)
        look = f"{look} {_SCALE}"
    key = md5(f"{look}|{jar_in_frame}".encode()).hexdigest()[:12]
    still = work / f"still_{key}.png"
    if not still.exists():
        still.write_bytes(
            await _readable_still(look, await product_refs()) if jar_in_frame
            else await media.image(look, aspect="16:9", refs=location_refs() or None)
        )

    motion = shot.motion
    if _WRONG_PACKING.search(motion):
        logger.info("story: план {} — правлю забивку в задании", shot.idx)
        motion = f"{motion} {_RIGHT_PACKING}"

    raw = work / f"raw_{shot.idx:02d}.mp4"
    if not raw.exists():
        raw.write_bytes(await media.animate(
            still.read_bytes(), motion, duration=_clip_seconds(seconds),
        ))

    await run_checked(
        "ffmpeg", "-y", "-v", "error", "-i", str(raw), "-t", f"{seconds:.2f}",
        "-vf", f"scale=1920:1080,fps={FPS},format=yuv420p",
        "-c:v", "libx264", "-crf", "16", "-preset", "medium", "-an", str(dest),
    )
    logger.info("story: план {} готов, {:.2f}с", shot.idx, seconds)
    return dest


async def _assemble(parts: list[Path], voice: Path, total: float, work: Path) -> bytes:
    lst = work / "_parts.txt"
    lst.write_text("".join(f"file '{p}'\n" for p in parts))
    silent = work / "_silent.mp4"
    await run_checked("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0",
                      "-i", str(lst), "-c", "copy", str(silent))

    out = work / "story.mp4"
    fade_out_at = max(0.0, total - settings.story_fade_out_sec)
    # Последний рубеж: если картинка всё же короче речи, `-shortest` обрежет
    # звук и ролик оборвётся на полуслове. Держим последний кадр столько,
    # сколько не хватает, — лучше замерший план, чем недоговорённая фраза.
    have = (await probe(silent)).duration_sec
    pad = max(0.0, total - have)
    if pad > 0.05:
        logger.warning("story: картинка короче речи на {:.2f}с — держу последний кадр", pad)
    hold = f"tpad=stop_mode=clone:stop_duration={pad:.2f}," if pad > 0.05 else ""
    await run_checked(
        "ffmpeg", "-y", "-v", "error", "-i", str(silent), "-i", str(voice),
        "-vf", f"{hold}fade=t=in:st=0:d={settings.story_fade_in_sec},"
               f"fade=t=out:st={fade_out_at:.2f}:d={settings.story_fade_out_sec}",
        "-af", f"afade=t=out:st={fade_out_at:.2f}:d={settings.story_fade_out_sec},apad",
        "-t", f"{total:.2f}",
        "-c:v", "libx264", "-crf", "16", "-preset", "medium",
        "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-shortest", str(out),
    )
    return out.read_bytes()


async def build_story(
    shots: list[Shot], work: Path, task_id: int | None = None
) -> tuple[bytes, float]:
    """Планы → готовый ролик. Без базы и без LLM, чтобы этот же код можно было
    гонять руками с сервера по заранее написанным планам (см. `scripts/gen.py`).

    `task_id` нужен только для отметок о прогрессе на панели — без него всё
    работает так же.
    """
    # Считаем деньги ДО первой генерации: недоделанный ролик хуже, чем честный
    # отказ на старте — за брошенные посередине планы уже заплачено.
    left = len(shots) - len(list(work.glob("shot_*.mp4")))
    warning = await media.preflight(left * settings.story_credits_per_shot,
                                    what=f"{left} планов")
    if warning:
        await notify(task_id, warning)
    narration = " ".join(s.text for s in shots)
    voice, total = await _voice(narration, work)
    logger.info("story: озвучка {:.2f}с на {} планов", total, len(shots))
    # Одно сообщение вместо череды: сколько снимаем и сколько это займёт.
    # Ожидание переносится легче, когда назван срок (жалоба на «сорок минут»).
    await mark(task_id, AssetKind.voice, str(voice), {"duration_sec": round(total, 2)},
               say=f"🎙 Озвучка готова — {total:.0f} секунд.\n"
                   f"🎬 Снимаю {len(shots)} планов, это примерно "
                   f"{_eta_minutes(len(shots))} минут.")

    capacity = len(shots) * settings.story_shot_max_sec
    if total > capacity:
        # Текст длиннее, чем закрывают заказанные планы. Обрезать речь нельзя,
        # поэтому добираем планы повторной съёмкой уже описанных сцен — с другим
        # движением камеры, чтобы это не читалось как зацикленный кадр.
        extra = math.ceil((total - capacity) / settings.story_shot_max_sec)
        logger.warning("story: планов не хватает, добираю {} копиями — в ролике "
                       "будут повторы, стоит поднять story_max_shots", extra)
        # Копии берём ОТ НАЧАЛА и вразбивку, а не подряд с конца. Раньше добор
        # шёл с хвоста (`shots[-k-1]`), и копии ложились сплошной группой в
        # финале: заказчик увидел пять почти одинаковых рукопожатий за минуту.
        # Начало ролика зритель к финалу уже забыл, поэтому повтор оттуда не
        # читается как зацикленный кадр.
        # И РАССТАВЛЯЕМ их по всему ролику, а не дописываем в хвост. У добранного
        # плана нет своего текста, значит закадровый голос идёт поверх него —
        # то есть в середине он работает перебивкой, а сваленный в конец
        # читается как «кончились идеи».
        step = max(1, len(shots) // (extra + 1))
        spread: list[Shot] = []
        made = 0
        for i, shot in enumerate(shots):
            spread.append(shot)
            if made < extra and i and i % step == 0:
                src = shots[(made * step) % len(shots)]
                # `product` обязателен: без него добранный план теряет и
                # фотографии продукции, и описание этикетки, и проверку
                # названия — хотя кадр у него ТОТ ЖЕ. Заказчик видел пустую
                # этикетку на 1:50 пробы №36 и в хвосте пробы №39.
                spread.append(Shot(
                    idx=0, text="", image=src.image, product=src.product,
                    motion=f"{src.motion} Wider framing, the camera drifts the other way.",
                ))
                made += 1
        while made < extra:
            src = shots[(made * step) % len(shots)]
            spread.append(Shot(idx=0, text="", image=src.image, product=src.product,
                               motion=f"{src.motion} Wider framing, the camera drifts "
                                      f"the other way."))
            made += 1
        shots = [Shot(idx=i, text=s.text, image=s.image, product=s.product, motion=s.motion)
                 for i, s in enumerate(spread)]

    durs = _allocate(shots, total)

    async def _one(shot: Shot, seconds: float) -> Path:
        # Своего ограничителя здесь больше нет: он держал три клипа разом, тогда
        # как подписка разрешает шесть, и съёмка шла тремя заходами вместо двух.
        # Общий предел на весь воркер стоит в `media.animate` — он и защищает
        # подписку, когда параллельно идут несколько задач.
        clip = await _shot_clip(shot, seconds, work)
        # О планах человеку НЕ пишем вовсе: «снято 1 из 9», «снято 3 из 9» —
        # это и есть «тринь-тринь через каждые две минуты», от которого
        # заказчик просил избавиться (встреча 17.08). Ход съёмки виден в панели,
        # где он не звенит; отметка в базе остаётся — на ней держится
        # продолжение после перезапуска.
        await mark(task_id, AssetKind.broll, str(clip),
                   {"shot": shot.idx, "seconds": round(seconds, 2),
                    "product": shot.product})
        return clip

    parts = list(await asyncio.gather(
        *(_one(s, d) for s, d in zip(shots, durs, strict=True))
    ))
    return await _assemble(parts, voice, total, work), total


async def run_story_pipeline(task_id: int) -> None:
    async with get_session() as session:
        task = await session.get(Task, task_id)
        if task is None:
            logger.error("story: task_id={} не найдена", task_id)
            return
        task.status = TaskStatus.in_progress

    logger.info("story: task_id={} старт", task_id)

    try:
        async with get_session() as session:
            task = await session.get(Task, task_id)

        transcript = await step_transcribe(task)
        brief = transcript or task.brief_text or task.title
        approved, note = task.script_approved, task.script_note

        work = WORK_ROOT / f"story_{task_id}"
        work.mkdir(parents=True, exist_ok=True)
        logger.info("story: рабочий каталог {}", work)

        # План съёмки фиксируем на диске. Иначе перезапуск после падения зовёт
        # сценариста заново, тот выдаёт другие формулировки кадров — и уже
        # оплаченные планы не находятся в кэше, потому что он по промту.
        plan = work / "shots.json"
        if plan.exists():
            shots = [Shot(idx=i, **d) for i, d in enumerate(json.loads(plan.read_text("utf-8")))]
            logger.info("story: продолжаем прежний план, {} планов", len(shots))
        else:
            # Планов заказываем столько, чтобы каждый закрывался одним клипом:
            # оценка длительности речи ÷ комфортная длина плана.
            est_sec = len(brief) / CHARS_PER_SEC
            # Просим столько планов, чтобы текст закрылся РАЗНЫМИ кадрами.
            # Считаем по ПОТОЛКУ длины плана, а не по «комфортной» длине: при
            # заниженной оценке не хватает планов, и добор идёт копиями — на
            # «Презентации» так и вышло пять одинаковых рукопожатий подряд.
            want = max(6, min(settings.story_max_shots,
                              math.ceil(est_sec / settings.story_shot_max_sec) + 1))
            shots = await make_story(brief, min_shots=want,
                                     max_shots=settings.story_max_shots, note=note)
            plan.write_text(json.dumps(
                [{"text": s.text, "image": s.image, "motion": s.motion,
                  "product": s.product} for s in shots],
                ensure_ascii=False, indent=2,
            ), "utf-8")
        await mark(task_id, AssetKind.script, str(plan), {"shots": len(shots)},
                   say=f"✍️ Сценарий готов: {len(shots)} планов.")
        if settings.script_review and not approved:
            await hold_for_review(task_id, story_script_text(shots))
            return
        mp4, total = await build_story(shots, work, task_id=task_id)

        key = f"tasks/{task_id}/render.mp4"
        storage.put(settings.s3_bucket_renders, key, mp4, "video/mp4")
        async with get_session() as session:
            session.add(Asset(
                task_id=task_id, kind=AssetKind.render, s3_key=key, mime="video/mp4",
                meta_json={"size_bytes": len(mp4), "pipeline": "story",
                           "shots": len(shots), "duration_sec": round(total, 2)},
            ))
        logger.info("story: task_id={} готово, {} байт", task_id, len(mp4))
        # Про группу пишем ТОЛЬКО когда отправка включена: пока она стояла
        # выключенной, сообщение обещало то, чего не происходило.
        # Сам файл, а не сообщение о нём: заказчица по задаче #37 получила
        # «лежит в архиве» и спросила, где ролик.
        caption = f"🎬 <b>#{task_id}</b> · {escape(task.title[:60])}\nГотов, {total:.0f} секунд."
        if await prepare_send(task_id, work / "story.mp4"):
            await send_render(task_id, caption)
        else:
            await notify(task_id, f"✅ Ролик готов — {total:.0f} секунд. Файл великоват "
                                  f"для личных сообщений, заберите частями: /archive {task_id}")

        await step_mark_review(task_id, qc_result={"passed": True, "pipeline": "story"})

        # Тест составляем ЗДЕСЬ, пока сценарий на руках: под роликом в группе
        # должна быть рабочая ссылка, а не обещание. Ошибки внутри не рушат
        # ролик — он уже снят и оплачен.
        made = await ensure_test(task_id, task.title, story_script_text(shots))
        if made:
            await notify(task_id, f"📝 Тест к уроку готов: {made} вопросов.")

        if settings.telegram_channel_id and settings.publish_to_channel:
            try:
                num_parts = await prepare_publish_parts(task_id)
                await notify_publish(task_id, num_parts)
            except Exception:
                logger.exception("story: подготовка публикации не прошла, task_id={}", task_id)

    except Exception as exc:
        logger.exception("story: task_id={} упало: {}", task_id, exc)
        await notify(task_id, f"⛔️ Сборка остановилась: {_human(exc)}")
        async with get_session() as session:
            t = await session.get(Task, task_id)
            if t:
                t.status = TaskStatus.failed
                t.error = str(exc)
