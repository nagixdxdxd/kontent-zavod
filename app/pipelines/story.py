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
from dataclasses import dataclass
from hashlib import md5
from pathlib import Path

from loguru import logger

import difflib

from app import label_check, scenario_lint, storyboard_lint, visual_qc, voice
from app.agents import scene_reviewer
from app.agents.story import Shot, make_story, numbers_note
from app.config import settings
from app.db.models import Asset, AssetKind, Task, TaskStatus
from app.db.session import get_session
from app.integrations import media, whisperx
from app.voice_qc import _tokens as speech_tokens
from app.montage import titles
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
# Зал для товарных планов — пустой снимок заведения заказчика (07.09: «перенести
# зал в историю»). Раньше здесь стоял общий план диалога `assets/angles/
# wide_jar.png`, но на нём сидят оба героя, и модель переносила в «историю»
# второго человека: в задаче 56 за мастером на диване сидел владелец.
HALL_PHOTO = LOCATION_DIR / "lounge_1.jpg"
# Лицо героя «истории»: продавец заказчика (вариант А, выбран 04.09). В ролике 54
# на второй секунде был один бармен, на сто пятидесятой — другой: без фотографии
# модель рисует нового человека в каждом плане.
SELLER_FACE = Path(__file__).resolve().parents[2] / "assets" / "faces" / "seller_a_1.jpg"
# Русская речь идёт примерно 14 знаков в секунду — по этой оценке считаем,
# сколько планов заказать, ещё до синтеза.
CHARS_PER_SEC = 14.0
# Сколько секунд речи просить на план у сценариста. Не потолок в десять: при
# заказе «по потолку» он писал по тридцать слов, и девять планов из
# четырнадцати в уроке 54 вылезли за десять секунд — их пришлось бы снимать
# дважды одним и тем же кадром.
#
# 30.09: пробовали 5.0 ради частого реза — откатано. Рычаг не тот:
# сценарист пишет больше планов И больше текста, средний план сдвинулся
# с 7.2 до 6.0 с, а стоимость выросла втрое. Вместе с поднятым запасом
# по пересъёму кадра это дало 176 картинок худшим случаем против 32 и
# сожгло 554 кредита без готового ролика. Частый рез берётся резкой
# готового клипа, а не числом планов.
COMFORT_SHOT_SEC = 8.0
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
    if ("insufficient credit" in text or "not enough credits" in text
            or "out of credits" in text or "402" in text):
        return ("кончились кредиты Higgsfield, а автопополнение не пришло за три минуты. "
                "Пополните счёт и наберите /retry с номером задачи — снятое сохранено")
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
_JAR = ("The product is a SMALL 20-gram GLASS jar with a CLEAR GLASS LID held by a "
        "GOLD WIRE BAIL CLAMP on the side, dark tobacco visible through the glass. "
        "The glass body is SQUAT AND ROUNDED — WIDER THAN IT IS TALL, its height only "
        "about four fifths of its diameter, like a small preserve jar; with the glass "
        "lid on, the whole jar is roughly as tall as it is wide. Never a tall narrow "
        "cylinder, never a slim tube. It fits between two fingers. "
        "Not a metal tin, not a screw cap. "
        "The lid is CLOSED, and a round gold foil medallion is glued FLAT onto its "
        "top like a sticker, tilting with the lid and seen in the same perspective as "
        "the jar: a scalloped gold "
        "rim, a black ring bearing WORLD TOBACCO ORIGINAL in gold serif capitals with "
        "the word EXTRACT in RED, and a small dark crest in the centre. "
        "Its label is BLACK with ornate gold borders and reads, "
        "in gold serif capitals, CIGAR TOBACCO on the top line and HOOKAHCIGAR on the "
        "bottom line, with the sharp readable word MEXICO large between them — never the word EXTRACT, never any other word in its place — framed "
        "by a thin gold ornamental border. Every letter is crisp and fully legible.")
# Товарный план без лица: банка — герой кадра, крупно у объектива.
_JAR_HERO = ("Keep a hand or a glass in frame for scale. ONE jar only, standing upright, "
             "close to camera and facing it square, filling at least a third of the "
             "frame height.")
# Банка рядом с человеком. «Крупно у объектива» здесь делало её размером с торс
# мастера, и он будто разговаривал с ней (задача 56, заказчик 10.09: «пропорции
# меняются каждый раз», «мужчина разговаривает с банкой табака»).
_JAR_WITH_MAN = ("Only ONE jar, and it is tiny next to the man: no taller than his palm, "
                 "about the size of a tea glass. It rests in his hand or stands on the "
                 "table right beside his hands, at the same distance from the camera as "
                 "he is — never in the foreground between him and the lens, never "
                 "larger than his hand.")
_SCALE = f"{_JAR} {_JAR_HERO}"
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
_RIGHT_PACKING = ("Fingers lay small pinches of tobacco loosely into the ring-shaped "
                  "trough around the raised gold centre of the bowl, straight from the "
                  "tilted jar, then level it flush with the rim with fingertips or a "
                  "thin pick, leaving it airy. No tamping, no stuffing, no pressing down, "
                  "no heaping mound above the rim, and nothing laid over the gold centre.")
# Купюры модель рисует только долларами (ролик 54: три плана с долларами при
# рублях в тексте), а рубли с кириллицей нарисовать не умеет. Деньги в кадре
# заменяем весами с гирьками — предметом без надписей.
_MONEY = re.compile(
    r"\b(banknotes?|bank notes?|bills?|cash|money|dollars?|currency|coins?|"
    r"rubles?|roubles?|wads?)\b", re.IGNORECASE)
_NO_MONEY = ("In place of any paper money there is a small brass balance scale with a few "
             "gold weights on the table; the frame holds no banknotes, no coins and no "
             "printed paper of any kind.")
# Человек в кадре — всегда продавец заказчика с фотографии. Ловим по существительным,
# а не по местоимениям: «his thumbs» в плане с одними руками лицо не требует.
_PERSON = re.compile(
    r"\b(man|men|guy|master|bartender|barman|barista|host|seller|salesman|"
    r"waiter|person|people)\b", re.IGNORECASE)
_SAME_MAN = ("The only person in the frame is the man from the reference photo: the same "
             "face, beard and haircut, in a plain black shirt, with no rings, no watch and "
             "no bracelet; he never looks at the camera.")

# Разбор задачи 56 (заказчик 10.09): мастер «разговаривает с банкой», «дым идёт
# из руки», чашу забивают «на тридцать грамм вместо восьми», за мастером сидит
# второй человек. Всё это приходило из задания сценариста — «gesturing as he
# speaks to someone off-camera», «smoke drifts across the frame», «heaped
# mound», «a guest in soft focus». Правило в его задании есть, но он о нём
# забывает, поэтому такие куски фраз код вычёркивает сам.
_GESTURE = re.compile(
    r"\b(gestur\w*|explain\w*|speak\w*|spoke|talk\w*|conversation\w*|question\w*|"
    r"invit\w*|present\w*|listen\w*|address\w*|pointing|points at|open palm\w*)\b",
    re.IGNORECASE)
_SMOKE = re.compile(r"\b(smoke\w*|smoking|vapou?r\w*|steam\w*|exhal\w*|haze|mist)\b",
                    re.IGNORECASE)
# «Кальян с дымящейся чашей» — вычёркиваем дым, а кальян оставляем.
_SMOKE_TAIL = re.compile(
    r"\s+(?:emitting|trailing|releasing|giving off|with)\s+(?:a\s+)?"
    r"(?:(?:thin|soft|faint|curling|light|wisps? of)\s+)*(?:smoke|vapou?r|steam)\b",
    re.IGNORECASE)
_HEAP = re.compile(r"\b(heap\w*|mound\w*|pile\w*|overflow\w*|handful\w*|spill\w*|"
                   r"brim\w*|scoop\w*|pour\w*)\b", re.IGNORECASE)
_CROWD = re.compile(r"\b(guests?|someone|somebody|off-camera|across from|customers?|"
                    r"clients?|visitors?|owner|companion|friends?|another man|second man|"
                    r"people|crowd)\b", re.IGNORECASE)
_BOWL = re.compile(r"\bbowls?\b", re.IGNORECASE)
# Остатки задачи 57 (10.09): этикетка CARIBBEAN вместо MEXICO, люди далеко на
# фоне, дымка за банкой, «не его» руки — белый рукав, маникюр, кольца.
_OTHER_LINE = re.compile(r"\b(caribbean|dominican\w*|nicaragua\w*|honduras|cuba\w*|habanos|"
                         r"brazil\w*|peru\w*|ecuador\w*|blend)\b", re.IGNORECASE)
# Экраны — задача 58 (11.09): на фото зала телевизор с логотипом TIMELESS, и
# модель переносила его в фон трёх планов. Экраны на снимках закрашены, а в
# задание дописано, что они выключены.
# Сравнение «слева одно, справа другое» модель рисует БУКВАЛЬНО: две картинки
# с вертикальным швом посередине, как коллаж. В ролике 29.09 так вышел план 5 —
# пакет слева, кальян справа, между ними граница кадра. Зритель видит монтаж, а
# не сцену. Поэтому любое «left side / right side / split» дополняем указанием,
# что это ОДИН снимок одной комнаты.
_SPLIT = re.compile(r"\b(split\s+(?:composition|screen|frame)|diptych|"
                    r"left\s+(?:side|half)|right\s+(?:side|half)|side by side)\b",
                    re.IGNORECASE)
_ONE_SCENE = ("This is ONE photograph of ONE room, not a collage: there is no dividing "
              "line, no split screen, no border and no second panel anywhere in the "
              "frame. Both things being compared stand together on the same table in "
              "the same light, close enough to be seen in a single glance.")
_EMPTY_ROOM = ("Nobody else is anywhere in the frame, not even far in the background, and "
               "the air is perfectly clear.")
# Требование про экраны и лампы — только кадрам, где комната действительно
# видна. Замер 28.09: дописка шла в КАЖДЫЙ кадр, и на крупных планах
# калькулятора и диаграммы на бумаге она добавляла в промпт телевизоры,
# которых сцена не предполагала. Генератор рисовал синий огонёк дежурного
# режима, а `matches_speech` и `logic` судят кадр ПРОТИВ промпта — и валили
# его за то, чего сценарист не просил. Кадры 4 и 5 погибли только на этом.
# Синие и зелёные отсветы из ролика всё равно убирает цветокоррекция `_GRADE`,
# так что на крупных планах эта дописка — чистый убыток.
_SCREENS_OFF = ("Every TV screen in the room is switched off and black, and the room is lit "
                "only by warm amber lamps.")
# Комнату считаем видимой по словам сценариста о помещении и мебели. «Background»
# сюда НЕ входит: его пишут и про размытый фон крупного плана (кадры 2, 4, 8
# сценария v13), а комнаты там нет.
_INTERIOR = re.compile(
    r"\b(rooms?|lounge|interior|hall|counter|sofas?|couch|armchairs?|walls?|"
    r"ceiling|windows?|shelf|shelves|tables)\b", re.IGNORECASE)
# Заказчик 11.09 по уроку 58: «забивочная чаша вставляется как трубка, это
# неправильно». Сценарист писал «руки опускают чашу на шахту кальяна», и модель
# видео рисовала трубку, которую суют в кальян. Такие куски вычёркиваем, а
# кальян в кадре всегда описываем уже собранным.
# Ловим именно движение чаши НА кальян: «onto the top of a tall glass hookah»,
# «lower the bowl onto the hookah stem». Слово «stem» само по себе не годится —
# у нашей чаши своя золотая ножка, а «tobacco into a bowl» — нужная забивка.
# «Mounted» тоже не годится: «чаша уже стоит на собранном кальяне» — это
# состояние, а не движение, и правило стёрло забивку в плане 10 урока 59.
_BOWL_ON_HOOKAH = re.compile(
    r"(?=.*\bbowls?\b)(?:"
    r".*\b(?:onto|into|on top of|on to)\s+(?:the\s+|a\s+)?(?:top\s+of\s+(?:the\s+|a\s+)?)?"
    r"(?:[\w-]+\s+){0,3}?(?:hookah|shaft|pipe|column)\b"
    r"|.*\b(?:lower\w*|push\w*|insert\w*|attach\w*|screw\w*|slot\w*)\b.*"
    r"\b(?:hookah|shaft|pipe)\b)", re.IGNORECASE)
# Сам кальян, а не «hookah lounge», «hookah master», «hookah bowl» на столе.
_HOOKAH_OBJECT = re.compile(
    r"\bhookahs?\b(?!\s+(lounge|master|bar|menu|bowl|things|hose|tongs|tools?)\b)",
    re.IGNORECASE)
# Заказчик 12.09 по уроку 59, 1:00: «табак сразу над колбой» — модель рисовала
# чашу прямо на колбе, без шахты. Высоту шахты и поднос называем прямо, а про
# жар говорим только «на чаше ничего нет»: слово «угли» модель рисует углями.
# Отрицание перед словом: «no …», «never …», «without …», «not a …».
_NEGATED = re.compile(r"\b(no|never|without|not)\b[^.;]*$", re.IGNORECASE)
_HOOKAH_RIGHT = ("Any hookah in the frame is a single tall hookah, already fully assembled "
                 "and standing still on its own: a clear glass base at the bottom, a slim "
                 "dark metal shaft rising well above the base with a small round metal tray "
                 "on it, the dark ceramic bowl sitting on the very top of the shaft far above "
                 "the glass, and a long hose hanging loosely at the side. The bowl holds only "
                 "tobacco with nothing on top of it.")
# Банка в кадре НАЗВАНА, а не просто «план товарный». Флаг `jar` отвечает за
# два разных вопроса: слать ли фотографии продукции (да, на любом товарном
# плане) и дописывать ли описание банки (только если она в кадре есть).
# 30.09: в план с тремя чашами дописывалось «The product is a SMALL 20-gram
# GLASS jar…», промпт сам себе противоречил, и модель рисовала вместо чаш
# мундштуки — проверка потом не находила ни банки, ни чаши.
_JAR_WORD = re.compile(r"\bjars?\b", re.IGNORECASE)
_HAND = re.compile(r"\b(hand|hands|fingers?|palm|thumb|wrist)\b", re.IGNORECASE)
_HIS_HAND = ("Every hand in the frame belongs to the hookah master: a man's hand with short "
             "clean nails and a plain black shirt cuff, with no rings, no watch and no "
             "bracelet.")
# Слово «gesture» сюда не пишем даже с «never»: модель цепляется за само слово.
# Прежняя версия — «руки заняты кальянными вещами» — сама заводила мастера к
# кальяну: в уроке 59 он брал угли руками там, где по сценарию шёл по залу или
# писал в блокноте (заказчик 12.09, 0:05 и 0:25). Поэтому ничего не называем.
# Рот закрыт — это про lip-sync: говорящий человек без своей речи в кадре
# выглядит сломанным. А руки 29.09 освободили: «hands do only what is described»
# вместе с вычеркнутыми жестами и давало неживую предметную съёмку.
_BUSY = ("His mouth stays closed — he never speaks on camera — and his eyes are on what "
         "he is doing; his hands work naturally at it.")
_BUSY_MOTION = ("His mouth stays closed, he never speaks, and his hands go on working at "
                "what he is doing in an easy, unhurried way.")
# Заказчик 12.09 по уроку 59: угли руками, щипцы висят в воздухе, дым из чаши,
# которую никто не курит. Жар в кадре не нужен вовсе: кальян стоит незажжённым.
_COALS = re.compile(r"\b(coals?|charcoal\w*|embers?|tongs|kaloud\w*|"
                    r"heat[- ]?management|burning|smoulder\w*|flames?|lighters?|"
                    r"torch\w*|flashlight\w*|fire)\b", re.IGNORECASE)
# Там же, 0:05 и 4:10: мастер уносит чашу, а она остаётся на кальяне; идёт с
# кальяном и растягивает шланг «до невозможности». Руки мастера кальяна не
# касаются — вычёркиваем всю фразу: куски после запятых без неё бессмысленны.
_HANDLE_HOOKAH = re.compile(
    r"(?=.*(?:\bhookahs?\b(?!\s+(?:lounge|master|bar|menu|bowl|things|tools?)\b)"
    r"|\b(?:hose|shaft|glass base)\b))"
    r"(?=.*\b(?:master|man|he|his|hands?|fingers?)\b)"
    r"(?=.*\b(?:carr(?:y|ies|ying|ied)|lift\w*|pick\w*|brings?|bringing|brought|"
    r"moves?|moving|hold(?:s|ing)?|grab\w*|drag\w*|pull\w*|stretch\w*|extend\w*|tug\w*|"
    r"sets?|setting|plac\w*|adjust\w*|touch\w*|wip\w*|polish\w*|lower\w*|"
    r"releas\w*|withdraw\w*|reach\w*|grip\w*|turn\w*|rotat\w*|spin\w*|"
    r"assembl(?:e|es|ing))\b)", re.IGNORECASE)
# Задача 60, план 4: «рядом на столе лежит шахта кальяна» — кальян по частям.
_LOOSE_SHAFT = re.compile(r"\bshaft\b[^.;]*\b(?:lies|lying|laid|rests|resting)\b",
                          re.IGNORECASE)
_PRONOUN = re.compile(r"\b(he|his|him)\b", re.IGNORECASE)
# «Фокус переходит на дальние чаши» после вычеркнутого ряда чаш: модель видео
# их дорисует прямо в движении камеры (задача 60, план 3).
_PLURAL = re.compile(r"\b(bowls|hookahs)\b", re.IGNORECASE)
# Там же, 2:16 и 2:23: «стопка из двенадцати чаш» — чаши растут и множатся прямо
# в кадре, стоят друг на друге. Ряды и кольца из одинаковых вещей модель видео
# размножает, поэтому в кадре одна чаша и один кальян.
# План-сравнение «сколько чаш выходит с килограмма». Здесь стопка чаш — это и
# есть довод ролика, а не лишний реквизит: `story.md` прямо требует «две
# стопки/колонки чаш рядом, чем контрастнее соотношение высот, тем
# убедительнее». Ловим по речи: число от десяти рядом со словом «чаш».
_COUNT_CLAIM = re.compile(r"\b\d{2,}\b[^.;]{0,40}\bчаш", re.IGNORECASE)
_COUNT_WORDS = re.compile(
    r"\b(десять|двадцать|тридцать|сорок|пятьдесят|шестьдесят|семьдесят|"
    r"восемьдесят|девяносто|сто|сорока|ста)\b[^.;]{0,60}\bчаш", re.IGNORECASE)
# Счёт предметов в таком кадре менять нельзя — именно этим и грешит видео-модель.
_NO_MULTIPLY = ("The number of objects in the frame never changes: nothing multiplies, "
                "nothing is added and nothing is removed while the shot runs; every "
                "stack keeps exactly the height it starts with.")
_MANY = re.compile(
    r"\b(stack\w*|tower\w*|rows?\s+of|ring\s+of|circle\s+of|line\s+of|pair\s+of|"
    r"dozens?|(?:two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|several|"
    r"many|multiple|\d+)\s+(?:[\w-]+\s+){0,4}?(?:bowls|hookahs))\b", re.IGNORECASE)
# Поля запретов у Kling 3.0 на Higgsfield нет, а список запретов, вписанный в
# само задание, называл модели дым, синий свет и чашу-трубку — и она их рисовала
# (урок 59: дым на 0:25, 0:28, 0:51, синий блик на 0:46, фонарь на 3:17).
# Поэтому говорим только то, что в кадре должно быть.
# Что в кадре НЕ должно меняться. Прежняя редакция запрещала меняться вообще
# всему — «everything keeps its place… from the first frame to the last», — и
# уходила в каждое задание на оживление. Вместе с дефолтным «very slow push-in»
# это давало ролик из фотографий, по которым едет зум: заказчик 29.09 — «не
# видно людей вообще, кажется что ты просто фотки увеличиваешь». Запреты
# остаются прежними (ничего не множится, не появляется, дыма нет, свет ровный),
# но человек и камера двигаться обязаны — ради этого правило и переписано.
_STEADY = ("Nothing multiplies, appears or disappears: the count and the size of the "
           "objects stay as they are, the air stays clear and the warm lamplight stays "
           "steady. People, hands and the camera do move: the motion described above "
           "actually happens on screen, at an unhurried human pace.")
# Дефолт на случай, когда сценарист не описал движение. «Very slow push-in» —
# это и есть зум по фотографии, поэтому теперь дефолт просит живое действие.
_DEFAULT_MOTION = ("A person in the frame quietly finishes what he is doing — a hand sets "
                   "something down, a shoulder turns, a cloth is wiped — while the camera "
                   "drifts slowly past, one continuous take.")
# У нас в чаше 7–8 граммов (заказчик 10.09), это тонкий рыхлый слой.
# Задача 62, план 5: чаша лежала на боку, а табак из неё не высыпался. Кладёт её
# так модель кадра, чтобы показать табак; «стоит донышком вниз» не помогло
# (пересъём 12.09), поэтому говорим и про ракурс. Модель кадра, в отличие от
# видео-модели, запрет понимает.
# Чаша как ПРЕДМЕТ плана: вид сверху, восемь грамм, золотая розетка в центре.
# Заказчик 30.09 по пробе: «он должен вокруг забивать, а не вовнутрь».
_EIGHT_GRAMS = ("Any hookah bowl in the frame stands upright with its gold base flat on "
                "the table and its opening facing up; it is never tipped over or lying "
                "on its side. To show the tobacco inside, the camera looks down into the "
                "bowl from above. The bowl holds only a small 8-gram portion: a thin "
                "airy layer of tobacco lying below the rim, the dark ceramic rim visible "
                "all around it. "
                "At the centre of the bowl floor stands a raised gold rosette with an "
                "open hole in its middle. The tobacco fills the ring-shaped trough "
                "around that rosette, from its gold edge outwards; only the gold "
                "rosette and its open hole stay clear of tobacco, standing proud at the "
                "centre and fully visible from above.")

# Чаша ФОНОМ: стоит на столе, к делу плана отношения не имеет. Полное описание
# сюда ставить нельзя — 30.09 прогон встал на кадре 0: диктор говорил про
# расчёт прибыли, чаша стояла фоном, а рецензент требовал вид сверху с
# золотой розеткой, которого сцена и не должна показывать (score 0.30).
# Защита от горы табака остаётся, геометрия — нет.
_BOWL_BACKGROUND = ("Any hookah bowl in the frame stands upright with its opening facing "
                    "up, never tipped over; it holds only a thin airy layer of tobacco "
                    "below the rim, never a heaped mound.")

# Чаша считается предметом плана, если её забивают, снимают крупно или сверху,
# либо речь идёт о количестве табака в ней. Судим по ИСХОДНОМУ заданию: к
# моменту проверки из него уже вычеркнуты и гора табака, и лишние чаши, и по
# остаткам предмет плана не опознать.
_BOWL_SUBJECT = re.compile(
    r"\b(top[- ]down|from above|overhead|close[- ]up|macro)\b", re.IGNORECASE)


def _bowl_is_subject(raw: str) -> bool:
    return bool(_BOWL_SUBJECT.search(raw) or _WRONG_PACKING.search(raw)
                or _HEAP.search(raw))


def _drop_sentences(text: str, bad: re.Pattern[str]) -> str:
    """Вычеркнуть из задания целые предложения, где есть `bad`."""
    kept = [s for s in re.split(r"(?<=[.;])\s+", text.strip()) if s and not bad.search(s)]
    return " ".join(kept)


def _drop_clauses(text: str, bad: re.Pattern[str]) -> str:
    """Вычеркнуть из задания куски фраз (между запятыми), где есть `bad`."""
    out = []
    for sentence in re.split(r"(?<=[.;])\s+", text.strip()):
        end = sentence[-1] if sentence[-1:] in (".", ";") else ""
        body = sentence[:-1] if end else sentence
        kept = [part for part in re.split(r",\s*", body) if part.strip() and not bad.search(part)]
        if kept:
            out.append(", ".join(kept) + end)
    return " ".join(out)


@dataclass(slots=True)
class Frame:
    look: str       # задание кадра
    motion: str     # задание оживления
    jar: bool       # в кадре наша банка
    person: bool    # в кадре мастер


def _detect_genre(text: str) -> str:
    """Грубая эвристика жанра сцены по speech.

    Используется scene_reviewer.atmosphere_ok для проверки mood кадра.
    Возвращает одно из 4 жанровых ярлыков; пустую строку — если сцена
    не подходит ни под один жанр.
    """
    t = text.lower()
    if any(w in t for w in ("премиум", "элитн", "эксклюзив", "отбор", "крафт")):
        return "премиум-атмосфера"
    if any(w in t for w in ("вечер", "пятниц", "отдых", "уют", "расслаб", "закат")):
        return "уютный вечер"
    if any(w in t for w in ("друг", "компани", "вместе", "посиделк", "вечеринк")):
        return "дружеская посиделка"
    if any(w in t for w in ("истори", "бренд", "производств", "эксперт", "обзор")):
        return "экспертная подача"
    return ""


def _frame(shot: Shot) -> Frame:
    """Задание сценариста → то, что уходит модели. Без сети, чтобы проверять тестами."""
    look, motion = shot.image, shot.motion
    # Исходное задание до всех правок — по нему решаем, о чём план на самом деле.
    raw = f"{shot.image} {shot.motion}"
    jar = shot.product or bool(_WRONG_TIN.search(look))
    if _WRONG_TIN.search(look):
        logger.info("story: план {} — правлю жестянку на банку", shot.idx)
        look = _WRONG_TIN.sub("glass jar", look)
    look, motion = _SMOKE_TAIL.sub("", look), _SMOKE_TAIL.sub("", motion)
    # Стопки и ряды — целыми фразами: «каждая с тонким слоем табака» после
    # вычеркнутой «стопки из двенадцати чаш» сама по себе ничего не значит.
    # Кадр-сравнение по числу чаш: стопки в нём не вычёркиваем — без них кадр
    # перестаёт иллюстрировать довод. Полный прогон 29.09: в планах «из
    # килограмма выходит сорок три чаши» и «сто двадцать пять чаш» правило
    # `_MANY` вырезало обе стопки, и в модель ушёл хвост фразы — «вокруг полки
    # картонные коробки». Заказчик увидел на 26–33 секундах коробки под текст
    # про чаши. `matches_speech` смолчала: она сверяет кадр с промптом, а в
    # промпте к тому моменту и правда были заказаны коробки.
    counting = bool(_COUNT_CLAIM.search(shot.text or "")
                    or _COUNT_WORDS.search(shot.text or ""))
    sentence_rules = [(_HANDLE_HOOKAH, "руки на кальяне"),
                      (_LOOSE_SHAFT, "разобранный кальян")]
    if not counting:
        sentence_rules.insert(1, (_MANY, "стопки и ряды"))
    for bad, what in sentence_rules:
        if bad.search(look) or bad.search(motion):
            logger.info("story: план {} — убираю {}", shot.idx, what)
            look, motion = _drop_sentences(look, bad), _drop_sentences(motion, bad)
    if counting:
        # Стопку оставили в картинке, но размножаться ей запрещаем в задании на
        # оживление — именно там она и росла (задача 60, 2:16 и 2:23).
        logger.info("story: план {} — кадр-счёт, стопки оставляю", shot.idx)
        motion = f"{motion} {_NO_MULTIPLY}"
    # Жесты и второй человек: с 29.09 вычёркиваются ТОЛЬКО в товарных планах.
    #
    # Оба запрета писались по жалобам 10–12.09, и обе жалобы были про товарный
    # план: «мужчина разговаривает с банкой табака» — это вопросительный жест
    # рядом с банкой; «за мастером сидит второй человек» — тоже кадр с банкой.
    # Вне товарных планов они вычёркивали ровно то, чего `story.md` требует для
    # живости, и ролик выходил предметной съёмкой: заказчик 29.09 — «не видно
    # людей вообще, кажется что ты просто фотки увеличиваешь». Разбор готовых
    # роликов это подтвердил: лучший кадр обоих — единственный, где правило не
    # сработало и в кадре оказались двое за одним столом.
    #
    # Запрет крупного плана лица к этому решению не относится: он про lip-sync
    # и живёт отдельно, в `visual_qc.face_ok`.
    clause_rules = [(_SMOKE, "дым"), (_HEAP, "гору табака"),
                    (_BOWL_ON_HOOKAH, "чашу-трубку"),
                    (_COALS, "угли и щипцы")]
    if jar:
        clause_rules = ([(_GESTURE, "жесты"), (_CROWD, "второго человека")]
                        + clause_rules)
    if not counting:
        clause_rules.append((_PLURAL, "лишние чаши"))
    for bad, what in clause_rules:
        if bad.search(look) or bad.search(motion):
            logger.info("story: план {} — убираю {}", shot.idx, what)
            look, motion = _drop_clauses(look, bad), _drop_clauses(motion, bad)
    if not motion.strip():
        motion = _DEFAULT_MOTION
    if jar and _OTHER_LINE.search(look):
        logger.info("story: план {} — убираю чужую линейку с этикетки", shot.idx)
        look = _drop_clauses(look, _OTHER_LINE)
    person = bool(_PERSON.search(look))
    if not person:
        # Мастера вычеркнули вместе с кальяном в руках, а «он идёт» осталось:
        # кадр без человека, и видео-модель дорисует чужое лицо (урок 59, план 19).
        # «Его руки поправляют чашу» без самого мастера — тоже его след (задача 62,
        # план 0): рука без человека у чаши в пустом зале. Руки без «его» остаются.
        alone = [s for s in re.split(r"(?<=[.;])\s+", look.strip())
                 if not _PRONOUN.search(s)]
        still_moving = _drop_sentences(motion, re.compile(
            r"\b(man|men|master|he|his|him|person|guy)\b", re.IGNORECASE))
        if len(alone) != len(re.split(r"(?<=[.;])\s+", look.strip())) or still_moving != motion:
            logger.info("story: план {} — человека в кадре нет, убираю его из задания", shot.idx)
        look, motion = " ".join(alone), still_moving or _DEFAULT_MOTION
    # Смотрим на задание сценариста ДО наших дописок: в них самих есть слово
    # «hookah» («hookah bowl», «hookah things»), и кальян приписывался всем.
    #
    # Отрицание тоже не считается упоминанием: «no assembled hookah, no hose»
    # значит «кальяна не надо», а правило видело слово и дописывало полное
    # описание собранного кальяна — модель его послушно рисовала (замер
    # 01.10, кадр 8: «чаша на высокой ножке и развёрнутая лаунж-зона вместо
    # двух предметов»). Тот же класс, что описан выше про «gesture».
    hookah = any(m for m in _HOOKAH_OBJECT.finditer(look)
                 if not _NEGATED.search(look[max(0, m.start() - 24):m.start()]))
    if jar and _JAR_WORD.search(look):
        look = f"{look} {_JAR} {_JAR_WITH_MAN if person else _JAR_HERO}"
    if _MONEY.search(look):
        logger.info("story: план {} — убираю купюры из кадра", shot.idx)
        look = f"{look} {_NO_MONEY}"
    if person:
        look = f"{look} {_SAME_MAN} {_BUSY}"
        motion = f"{motion} {_BUSY_MOTION}"
    elif _HAND.search(look):
        look = f"{look} {_HIS_HAND}"
    if _BOWL.search(look):
        look = f"{look} {_EIGHT_GRAMS if _bowl_is_subject(raw) else _BOWL_BACKGROUND}"
    if hookah:
        look = f"{look} {_HOOKAH_RIGHT}"
    if _SPLIT.search(look):
        logger.info("story: план {} — сравнение одним кадром, без шва", shot.idx)
        look = f"{look} {_ONE_SCENE}"
    look = f"{look} {_EMPTY_ROOM}"
    if _INTERIOR.search(look):
        look = f"{look} {_SCREENS_OFF}"
    if _WRONG_PACKING.search(motion):
        logger.info("story: план {} — правлю забивку в задании", shot.idx)
        motion = f"{motion} {_RIGHT_PACKING}"
    motion = f"{motion} {_STEADY}"
    return Frame(look=look, motion=motion, jar=jar, person=person)


async def product_refs(*, face: bool = False) -> list[bytes]:
    """Фотографии настоящей продукции для кадров с товаром.

    `face` — в кадре человек: первым идёт лицо продавца, товар подвигается.

    Без них модель рисует «какую-то банку»: у бренда узнаваемая вещь — круглая
    стеклянная банка с золотой печатью, чёрно-золотая коробка на двенадцать банок и
    чаша с золотой ножкой. Их и подкладываем.

    Только отобранные снимки банки MEXICO из `assets/product/`. Фото из вкладки
    «Исходники» сюда больше не идут: среди них банка линейки CARIBBEAN в
    подарочной коробке, и модель рисовала её этикетку вместо MEXICO (задача 57).
    По той же причине в `assets/product/unused/` ушли снимки с женскими руками
    и чужими линейками — см. записку там. Всего не больше шести: дальше
    внимание модели размывается и банка снова теряется.
    """
    static = [p.read_bytes() for p in sorted(PRODUCT_DIR.glob("*.jpg"))]
    # Последнее место — за пустым залом заказчика, чтобы товарный план стоял в нём.
    lounge = _hall()
    faces = _face_refs() if face else []
    return faces + static[:6 - len(lounge) - len(faces)] + lounge


def _face_refs() -> list[bytes]:
    return [SELLER_FACE.read_bytes()] if SELLER_FACE.exists() else []


def location_refs(*, face: bool = False) -> list[bytes]:
    """Снимки зала заказчика — подкладываются в планы БЕЗ товара.

    Словами лаунж описан в задании сценариста, но одного описания мало: «тёмная
    премиальная кальянная» модель понимает как угодно, и каждый план выходил в
    новом помещении. Фотографии держат зал тем же самым — тот же приём, что с
    лицами героев и с банкой.

    В товарные планы их НЕ добавляем: там уже шесть фотографий продукции, а
    дальше внимание модели размывается и банка теряется.
    """
    faces = _face_refs() if face else []
    return faces + [p.read_bytes() for p in sorted(LOCATION_DIR.glob("*.jpg"))]


def _hall() -> list[bytes]:
    return [HALL_PHOTO.read_bytes()] if HALL_PHOTO.exists() else []


# Сколько раз пересматриваем кадр, если на банке не читается название. Кадр
# стоит 2 кредита, оживлённый план — 20, поэтому пересъём кадра дешевле брака.
_LABEL_TRIES = 3
# Чем давим на модель при пересъёме: она срывается на мелком тексте, значит
# банку надо придвинуть и подсветить.
_LABEL_NUDGE = ("Move the jar closer to the camera and turn it square to the lens so the "
                "label fills the centre of the frame in sharp focus, lit clearly enough "
                "to read every letter.")


async def _readable_still(look: str, refs: list[bytes] | None, *, nudge: bool = True) -> bytes:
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
        # Рядом с человеком банку к объективу не двигаем — она снова вырастет
        # до размера мастера; переснимаем тем же заданием.
        again = f"{look} {_LABEL_NUDGE}" if nudge else look
        data = await media.image(again, aspect="16:9", refs=refs)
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


def _shot_starts(shots: list[Shot],
                 words: list[tuple[float, float, str]]) -> list[float] | None:
    """Секунда, на которой начинается текст каждого плана, по расшифровке.

    Раньше длительность делилась по числу букв, и склейка попадала куда придётся:
    в ролике 54 рез шёл ровно каждые десять секунд, несколько раз посреди слова.
    Здесь ищем первые слова плана в потоке услышанных слов и ставим границу в
    паузу перед ними. Не нашли план — None, и работает старая раздача.
    """
    heard: list[tuple[float, float, str]] = []
    for start, end, word in words:
        for token in speech_tokens(word):
            heard.append((start, end, token))
    if not heard:
        return None

    def close(a: str, b: str) -> bool:
        return a == b or difflib.SequenceMatcher(None, a, b).ratio() >= 0.75

    starts: list[float] = []
    cursor = 0
    for shot in shots:
        want = speech_tokens(shot.text)[:4]
        if not want:
            return None
        found = None
        for k in range(cursor, min(len(heard), cursor + 60)):
            if not close(want[0], heard[k][2]):
                continue
            tail = heard[k + 1:k + len(want) + 1]
            hits = sum(close(w, h[2]) for w in want[1:] for h in tail)
            if len(want) == 1 or hits >= (len(want) - 1) / 2:
                found = k
                break
        if found is None:
            return None
        if not starts:
            starts.append(0.0)
        else:
            starts.append((heard[found - 1][1] + heard[found][0]) / 2)
        cursor = found + 1
    return starts


def _fit_to_shots(shots: list[Shot], starts: list[float], total: float,
                  ) -> tuple[list[Shot], list[float]]:
    """Границы по речи → планы допустимой длины.

    План длиннее потолка делится на части: первая с текстом, остальные — тот же
    кадр с другим движением камеры. План короче минимума добирает секунды у
    следующего, а если тому самому впритык — приклеивается к предыдущему.
    """
    lo, hi = settings.story_shot_min_sec, settings.story_shot_max_sec
    durs = [b - a for a, b in zip(starts, starts[1:] + [total], strict=True)]

    merged: list[tuple[Shot, float]] = []
    for i, (shot, dur) in enumerate(zip(shots, durs, strict=True)):
        if dur < lo:
            if i + 1 < len(durs) and durs[i + 1] - (lo - dur) >= lo:
                durs[i + 1] -= lo - dur
                dur = lo
            elif merged:
                prev, prev_dur = merged[-1]
                merged[-1] = (prev, prev_dur + dur)
                continue
        merged.append((shot, dur))

    out: list[Shot] = []
    out_durs: list[float] = []
    for shot, dur in merged:
        parts = max(1, math.ceil(dur / hi - 1e-6))
        for p in range(parts):
            if p == 0:
                out.append(Shot(idx=len(out), text=shot.text, image=shot.image,
                                motion=shot.motion, product=shot.product))
            else:
                out.append(Shot(idx=len(out), text="", image=shot.image, product=shot.product,
                                motion=f"{shot.motion} Wider framing, the camera drifts "
                                       f"the other way."))
            out_durs.append(dur / parts)
    return out, out_durs


async def _timed_plan(shots: list[Shot], mp3: Path, total: float,
                      work: Path) -> tuple[list[Shot], list[float]] | None:
    """Раскадровка по расшифровке озвучки; None — расшифровки нет."""
    cache = work / "voice_words.json"
    if cache.exists():
        words = [tuple(w) for w in json.loads(cache.read_text("utf-8"))]
    else:
        words = await whisperx.words(mp3.read_bytes(), "voice.mp3")
        if words:
            cache.write_text(json.dumps(words, ensure_ascii=False), "utf-8")
    if not words:
        logger.warning("story: расшифровки нет — планы делю по длине текста")
        return None
    starts = _shot_starts(shots, words)
    if starts is None:
        logger.warning("story: текст планов в расшифровке не нашёлся — делю по длине")
        return None
    return _fit_to_shots(shots, starts, total)


# Планы снимаются ЗАХОДАМИ по числу параллельных генераций. Замер: девять
# планов тремя заходами шли 19 минут, то есть заход ≈ 6.5 минуты. Плюс минуты
# на сценарий, озвучку и сборку.
_MINUTES_PER_WAVE = 6.5
_MINUTES_AROUND = 5

# Защита от крупного плана лица (фидбэк Alexey 16.09): после генерации кадра
# спрашиваем vision-LLM «есть лицо крупным планом?»; если да — добавляем жёсткий
# запрет в промт и переснимаем. После _MAX_FACE_ATTEMPTS попыток оставляем как
# есть — QC слой заметит нарушение.
_MAX_FACE_ATTEMPTS = 2


def _eta_minutes(shots: int) -> int:
    at_once = max(1, settings.media_parallel_videos)
    waves = -(-shots // at_once)
    return max(1, round(waves * _MINUTES_PER_WAVE + _MINUTES_AROUND))


def _lint_narration(text: str) -> str:
    """Линтер сценария перед синтезом. Возвращает текст с автозаменами.

    Часть ошибок линтер умеет чинить сам и кладёт замену в `Issue.good`:
    тире между словами → запятая или точка, сокращения → слова, ёлочки → без
    кавычек. Story-путь этой машинкой не пользовался и просто падал: прогон
    29.09 по сценарию «выявление боли» встал на E002 «— это», хотя замена
    известна и однозначна. Падать на том, что чинится само, значит терять
    сценарий и время впустую.

    Блокируем только то, для чего замены НЕТ: такие ошибки требуют другого
    текста, и решать это должен сценарист, а не конвейер.
    """
    report = scenario_lint.lint(text)
    if report.ok:
        return text
    fixable = [i for i in report.errors if i.good]
    blocking = [i for i in report.errors if not i.good]
    if fixable:
        logger.info(
            "story: линтер сценария поправил сам — {}",
            "; ".join(f"{i.code} «{i.bad}»→«{i.good}»" for i in fixable[:5]),
        )
    if blocking:
        logger.warning("story: blocked by scenario_lint: {}",
                       "; ".join(f"{i.code} {i.bad}" for i in blocking))
        raise RuntimeError("scenario_lint errors: "
                           + "; ".join(f"{i.code}:{i.bad}" for i in blocking))
    return report.fixed()


async def _voice(text: str, work: Path) -> tuple[Path, float]:
    mp3 = work / "voice.mp3"
    wav = work / "voice.wav"
    if not wav.exists():      # озвучка тоже платная — на перезапуске не повторяем
        text = _lint_narration(text)
        # Через `voice.speak`, а не напрямую: он чистит текст и переснимает
        # дубль, если в нём повтор слова или обрыв (жалобы заказчика 17.08).
        mp3.write_bytes(
            await voice.speak(text, settings.story_voice_id, speaker="narrator")
        )
        await run_checked("ffmpeg", "-y", "-v", "error", "-i", str(mp3),
                          "-af", voice.LOUDNORM, "-ar", "44100", "-ac", "1", str(wav))
    return wav, (await probe(wav)).duration_sec


# Дыхание между фразами при склейке озвучки по кадрам. Без паузы соседние
# предложения слипаются в одно, с паузой длиннее — речь рвётся на куски.
_GAP_SEC = 0.12


async def _voice_by_shots(
    shots: list[Shot], work: Path,
) -> tuple[Path, float, list[float]] | None:
    """Озвучка по кадрам: своя фраза — свой синтез, своя проверка, свой пересъём.

    Единым куском весь сценарий синтезировать нельзя. Полный прогон 29.09: на
    639 знаках модель спотыкалась в случайном месте — «двести девяносто… девять»
    (обе расшифровки услышали 290 и 9), в другом дубле разваливалось 244000.
    Каждая отдельная попытка была плоха ровно в одном месте, но проверка
    браковала весь текст, и за десять дублей чистого не вышло ни разу. Замер на
    самой фразе показал, что дело не в разметке ударений: та же фраза отдельно
    читается чисто. Значит лечится не текстом, а дроблением — одна плохая фраза
    должна стоить одного пересинтеза, а не всего ролика (так и было в замере
    26.09, где озвучка шла по кадрам и прошли все восемь).

    Возвращает (wav, общая длительность, начала планов) или None, если у
    какого-то плана нет своего текста — тогда границы считать не из чего и
    работает прежний путь с расшифровкой единого трека.
    """
    if any(not (shot.text or "").strip() for shot in shots):
        logger.info("story: есть планы без текста — озвучиваю сценарий целиком")
        return None

    wav = work / "voice.wav"
    mp3 = work / "voice.mp3"
    starts: list[float] = []
    parts: list[Path] = []
    cursor = 0.0
    for i, shot in enumerate(shots):
        part = work / f"voice_{i:02d}.mp3"
        if not part.exists():   # синтез платный — на перезапуске не повторяем
            part.write_bytes(await voice.speak(
                shot.text, settings.story_voice_id, speaker="narrator",
            ))
        starts.append(cursor)
        cursor += (await probe(part)).duration_sec + _GAP_SEC
        parts.append(part)

    if not wav.exists():
        gap = work / "_gap.mp3"
        if not gap.exists():
            await run_checked(
                "ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                "-i", "anullsrc=r=44100:cl=mono", "-t", f"{_GAP_SEC}",
                "-c:a", "libmp3lame", "-b:a", "192k", str(gap),
            )
        lst = work / "_voice_parts.txt"
        lst.write_text("".join(
            f"file '{p}'\nfile '{gap}'\n" for p in parts
        ))
        await run_checked("ffmpeg", "-y", "-v", "error", "-f", "concat",
                          "-safe", "0", "-i", str(lst), "-c", "copy", str(mp3))
        await run_checked("ffmpeg", "-y", "-v", "error", "-i", str(mp3),
                          "-af", voice.LOUDNORM, "-ar", "44100", "-ac", "1", str(wav))
    total = (await probe(wav)).duration_sec
    logger.info("story: озвучка по кадрам — {} фраз, {:.2f}с", len(parts), total)
    return wav, total, starts


async def _shot_clip(shot: Shot, seconds: float, work: Path) -> Path:
    """Кадр → оживление. Возвращает готовый план нужной длительности."""
    dest = work / f"shot_{shot.idx:02d}.mp4"
    if dest.exists():
        return dest
    # Кадр кэшируем по самому промту, а не по номеру плана: добор планов под
    # длинный текст повторяет уже описанную сцену, и платить за неё дважды незачем.
    frame = _frame(shot)
    key = md5(f"{frame.look}|{frame.jar}".encode()).hexdigest()[:12]
    still = work / f"still_{key}.png"
    raw = work / f"raw_{shot.idx:02d}.mp4"
    # Клип уже снят — кадр не нужен. Иначе правка описания банки меняет ключ
    # кадра, и перезапуск рисует заново кадры всех товарных планов, которые
    # оживлять не будет (задача 62, 12.09: лишние кредиты и падение на upload 500).
    if not raw.exists() and not still.exists():
        # Защита от крупного плана лица (Alexey 16.09: «мимика говорящего
        # человека ломается», картинки в кадре расходятся с голосом). Если
        # модель выдала лицо крупно — переснимаем с жёстким запретом в промте.
        look = frame.look
        # Scene Reviewer (20.09): после успешной проверки лица прогоняем
        # остальные проверки (соответствие/бренд/атмосфера/качество/логика).
        # Если итоговый score ниже порога — переснимаем с nudge от агента.
        # Best-of-N (20.09 v4): генерируем N кандидатов параллельно, выбираем
        # лучший через scene_reviewer. Снижает шанс пропустить брак.
        _MAX_REVIEW_ATTEMPTS = max(_MAX_FACE_ATTEMPTS, settings.scene_reviewer_max_attempts)
        _N = max(1, settings.scene_reviewer_best_of_n)
        # Бренд требуется, только если банка ДОЛЖНА быть в кадре по раскадровке.
        # Раньше сюда же входило упоминание бренда в речи — и это валило кадры,
        # где банки не предполагалось вовсе. Замер 28.09 на сценарии v13: кадры
        # 3 (керамическая чаша сверху), 4 (калькулятор крупным планом) и
        # 7 (общий план лаунжа) падали на «в кадре нет упаковки с брендом»
        # только потому, что диктор произносил «Вэ-Тэ-О». Бренд — hard-fail,
        # так что такие кадры не прошли бы никогда.
        #
        # То, что диктор называет бренд, не значит, что банка нарисована. А вот
        # если банка в кадре есть — она обязана быть нашей, и это проверяет
        # отдельная `jar_authentic_ok`, которой присутствие не требуется.
        _speech_text = shot.text or ""
        _requires_brand = bool(frame.jar)
        _genre = _detect_genre(_speech_text)
        # Сколько раз повторить ПРОВЕРКУ на том же кадре, если она сама
        # не отработала. Отдельно от попыток пересъёма: это разные поломки и
        # разные деньги — повтор проверки стоит один запрос к модели, пересъём
        # стоит N картинок.
        _MAX_RECHECKS = 2
        _recheck = 0
        # Кандидаты предыдущей итерации, если повторяем только проверку.
        _reuse: list[bytes] | None = None
        for attempt in range(_MAX_REVIEW_ATTEMPTS):
            # Best-of-N: генерируем N кандидатов параллельно.
            async def _one_gen(idx: int) -> bytes:
                # Face=True в product_refs только для одного из N — иначе
                # все кандидаты будут с одним и тем же лицом.
                if frame.jar and not frame.person:
                    return await _readable_still(look, await product_refs())
                if frame.jar:
                    return await _readable_still(
                        look,
                        await product_refs(face=(idx == 0)),
                        nudge=False,
                    )
                return await media.image(
                    look, aspect="16:9",
                    refs=location_refs(face=frame.person) or None,
                )

            # Если предыдущая итерация только повторяла проверку — берём те же
            # кандидаты. Генерация картинок стоит кредиты, а к самим кадрам
            # претензий не было: не отработала проверка.
            if _reuse is not None:
                candidates: list[bytes] = _reuse
            else:
                candidates = list(await asyncio.gather(*[
                    _one_gen(i) for i in range(_N)
                ]))

            # Шаг 1: face check для всех кандидатов параллельно. При повторной
            # проверке его пропускаем: лица на тех же картинках не изменились.
            if not frame.person and _reuse is None:
                face_results = await asyncio.gather(*[
                    visual_qc.face_ok(c) for c in candidates
                ])
                # Сбой проверки лица — это не «лица нет». Пока проверка не
                # состоялась, кандидата не берём, но и картинку не пересоздаём:
                # повторяем проверку на тех же кандидатах, как и с проверками
                # scene_reviewer.
                if all(r.errored for r in face_results) and _recheck < _MAX_RECHECKS:
                    _recheck += 1
                    logger.warning(
                        "story._shot_clip: кадр {} — проверка лица не "
                        "отработала ({}), повторяю на тех же кандидатах "
                        "({}/{}), картинку не пересоздаю",
                        shot.idx, [r.comment for r in face_results],
                        _recheck, _MAX_RECHECKS,
                    )
                    _reuse = candidates
                    continue
                face_ok_idx = [i for i, r in enumerate(face_results) if r.passed]
                if not face_ok_idx:
                    if attempt < _MAX_REVIEW_ATTEMPTS - 1:
                        logger.warning(
                            "story._shot_clip: кадр {} — все {} кандидатов "
                            "содержат лицо, переснимаю (попытка {}/{})",
                            shot.idx, _N, attempt + 1, _MAX_REVIEW_ATTEMPTS,
                        )
                        look = (
                            look + " — ABSOLUTELY NO FACES, NO PORTRAITS, NO HUMAN "
                            "FACES VISIBLE, ONLY ATMOSPHERIC BACKGROUND OR HANDS"
                        )
                        key = md5(f"{look}|{frame.jar}".encode()).hexdigest()[:12]
                        still = work / f"still_{key}.png"
                        continue
                    if settings.visual_strict:
                        # Раньше здесь писался candidates[0] и scene_reviewer
                        # ПРОПУСКАЛСЯ целиком: в ролик уезжал кадр, про который
                        # мы уже знаем, что он нарушает запрет заказчика на
                        # крупный план лица (задача 62, ломает lip-sync), и при
                        # этом ни одна из пяти проверок по нему не выполнялась.
                        # Это не «лучший» кадр — это просто первый по счёту.
                        if any(r.errored for r in face_results):
                            raise scene_reviewer.FrameNotClean(
                                f"кадр {shot.idx}: проверка лица не отработала "
                                f"на всех кандидатах за {_MAX_REVIEW_ATTEMPTS} "
                                f"попыток ({[r.comment for r in face_results]}) "
                                f"— чинить проверку, а не промпт"
                            )
                        raise scene_reviewer.FrameNotClean(
                            f"кадр {shot.idx}: все {_N} кандидатов с крупным "
                            f"планом лица за {_MAX_REVIEW_ATTEMPTS} попыток — "
                            f"нужен другой визуальный промпт, а не ещё попытки"
                        )
                    logger.warning(
                        "story._shot_clip: кадр {} после {} попыток все "
                        "кандидаты с лицом — пропускаю scene_reviewer. В ролик "
                        "уедет кадр с лицом: включите visual_strict",
                        shot.idx, _MAX_REVIEW_ATTEMPTS,
                    )
                    data = candidates[0]
                    still.write_bytes(data)
                    break
                # Оставляем только кандидатов без лица.
                candidates = [candidates[i] for i in face_ok_idx]

            # Шаг 2: Scene Reviewer для всех оставшихся кандидатов параллельно.
            results = await scene_reviewer.review_candidates(
                candidates,
                speech=_speech_text,
                visual_prompt=frame.look,
                genre=_genre,
                requires_brand=_requires_brand,
                attempts=attempt + 1,
            )
            best = scene_reviewer.select_best_candidate(results)
            if best is None:
                # Не должно случаться — review_candidates возвращает столько же,
                # сколько получили кандидатов.
                logger.error("story._shot_clip: пустой результат review_candidates")
                break

            if best.ok:
                logger.info(
                    "story._shot_clip: кадр {} ок (score={:.2f}, из {} кандидатов, "
                    "попытка {}/{})",
                    shot.idx, best.score, _N, attempt + 1, _MAX_REVIEW_ATTEMPTS,
                )
                still.write_bytes(best.still)
                break

            # Проверка не отработала (обрезанный ответ, упала модель) — плохой
            # не кадр, а проверка. Перегенерация сожжёт кредиты и ничего не
            # изменит: повторяем проверку на ТЕХ ЖЕ кандидатах. На картинки
            # тратимся только когда к кадру есть настоящие замечания.
            _reuse = None
            if best.report.errored_only and _recheck < _MAX_RECHECKS:
                _recheck += 1
                logger.warning(
                    "story._shot_clip: кадр {} — проверки не отработали ({}), "
                    "повторяю проверку на тех же кандидатах ({}/{}), картинку "
                    "не пересоздаю",
                    shot.idx, best.report.issues(), _recheck, _MAX_RECHECKS,
                )
                _reuse = candidates
                continue

            # Не ок — решаем, переснимать ли.
            if attempt < _MAX_REVIEW_ATTEMPTS - 1:
                logger.warning(
                    "story._shot_clip: кадр {} — лучший из {} не прошёл "
                    "(score={:.2f}, issues={}, попытка {}/{})",
                    shot.idx, _N, best.score, best.report.issues(),
                    attempt + 1, _MAX_REVIEW_ATTEMPTS,
                )
                look = look + (best.report.recommended_nudge or
                               " — улучши композицию, освещение и общую атмосферу кадра")
                key = md5(f"{look}|{frame.jar}".encode()).hexdigest()[:12]
                still = work / f"still_{key}.png"
            elif settings.visual_strict:
                # Ворота: непроверенный кадр в ролик не идёт. Это и есть
                # разница между «почти без брака» и «без брака» — пока здесь
                # писалось «беру лучший из N», любой брак уезжал молча.
                raise scene_reviewer.FrameNotClean(
                    f"кадр {shot.idx} не прошёл проверки за "
                    f"{_MAX_REVIEW_ATTEMPTS} попыток "
                    f"(score={best.score:.2f}, {best.report.issues()})"
                )
            else:
                logger.warning(
                    "story._shot_clip: кадр {} после {} попыток всё ещё ниже "
                    "порога (best score={:.2f}) — беру лучший из {}. Брак "
                    "уедет в ролик: включите visual_strict, чтобы этого не "
                    "происходило",
                    shot.idx, _MAX_REVIEW_ATTEMPTS, best.score, _N,
                )
                still.write_bytes(best.still)

    if not raw.exists():
        raw.write_bytes(await media.animate(
            still.read_bytes(), frame.motion, duration=_clip_seconds(seconds),
        ))

    await run_checked(
        "ffmpeg", "-y", "-v", "error", "-i", str(raw), "-t", f"{seconds:.2f}",
        "-vf", f"scale=1920:1080,fps={FPS},format=yuv420p",
        "-c:v", "libx264", "-crf", "16", "-preset", "medium", "-an", str(dest),
    )
    logger.info("story: план {} готов, {:.2f}с", shot.idx, seconds)
    return dest


# Цветокоррекция готового ролика. Заказчик 11.09: «мне не нравится этот зелёный
# цвет, который вылезает на человека». Слова «только тёплый свет» в задании не
# хватило: в уроке 59 на мастере снова вышли зелёные и синие отсветы (их модель
# берёт с синих экранов и растений на снимках зала). Весь ролик в тёплом
# янтаре, зелёный, бирюзовый и синий в кадре — только паразитные блики, поэтому
# их гасим целиком. Сила 20 подобрана на кадрах урока 59: при 5 синий остаётся,
# при 60 картинка сереет; кожа, дерево и золото на банке не задеты.
_GRADE = "huesaturation=colors=g+c+b:saturation=-1:strength=20"


async def _assemble(parts: list[Path], voice: Path, total: float, work: Path,
                    *, texts: list[str] | None = None,
                    durs: list[float] | None = None) -> bytes:
    lst = work / "_parts.txt"
    lst.write_text("".join(f"file '{p}'\n" for p in parts))
    silent = work / "_silent.mp4"
    await run_checked("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0",
                      "-i", str(lst), "-c", "copy", str(silent))

    # Номер раздела и цифра из речи — поверх картинки, а не внутри кадра.
    over = titles.build(texts, durs) if texts and durs else ""
    over = f"{over}," if over else ""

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
        # `format=yuv420p` в конце цепочки обязателен. `huesaturation` работает в
        # полной цветности и отдаёт yuv444p, libx264 так и кодирует — профиль
        # «High 4:4:4 Predictive». У отдельных планов формат задан явно
        # (`scale,fps,format=yuv420p`), а у финальной склейки его не было, и
        # готовый ролик выходил в 4:4:4: QuickTime отказывается его открывать
        # («файл содержит медиаданные, несовместимые с QuickTime Player»),
        # и это же роняет воспроизведение на iOS и в мессенджерах. Проверено
        # 29.09 на story_newrules.mp4.
        "-vf", f"{hold}{_GRADE},{over}fade=t=in:st=0:d={settings.story_fade_in_sec},"
               f"fade=t=out:st={fade_out_at:.2f}:d={settings.story_fade_out_sec},"
               f"format=yuv420p",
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
    # Линтер раскадровки: блокируем структурные нарушения ДО того, как сжечь
    # кредиты на озвучку и генерацию кадров. Поддерживает story-формат
    # (text/image/motion) и диалоговый (speech/visual_prompt).
    from dataclasses import asdict
    sb_report = storyboard_lint.lint([asdict(s) for s in shots],
                                     max_scenes=settings.story_max_shots)
    if not sb_report.ok:
        issue_summary = "; ".join(
            f"{i.code}@{i.scene_idx}:{i.message}" for i in sb_report.errors[:5]
        )
        logger.warning(
            "build_story: blocked by storyboard_lint: {}", issue_summary,
        )
        raise RuntimeError(f"storyboard_lint errors: {issue_summary}")
    if sb_report.warnings:
        logger.info(
            "build_story: warnings: {}",
            "; ".join(f"{i.code}@{i.scene_idx}" for i in sb_report.warnings[:5]),
        )
    # Считаем деньги ДО первой генерации: недоделанный ролик хуже, чем честный
    # отказ на старте — за брошенные посередине планы уже заплачено.
    left = len(shots) - len(list(work.glob("shot_*.mp4")))
    warning = await media.preflight(left * settings.story_credits_per_shot,
                                    what=f"{left} планов")
    if warning:
        await notify(task_id, warning)
    narration = " ".join(s.text for s in shots)
    # Линтер сценария одинаков для обоих путей: чиним, что чинится, блокируем
    # остальное — всё ДО первого платного вызова.
    _lint_narration(narration)
    shots = [
        Shot(idx=sh.idx, text=_lint_narration(sh.text), image=sh.image,
             motion=sh.motion, product=sh.product)
        for sh in shots
    ]
    by_shots = await _voice_by_shots(shots, work)
    starts: list[float] | None = None
    if by_shots is not None:
        voice_path, total, starts = by_shots
    else:
        voice_path, total = await _voice(narration, work)
    voice = voice_path
    logger.info("story: озвучка {:.2f}с на {} планов", total, len(shots))
    # Одно сообщение вместо череды: сколько снимаем и сколько это займёт.
    # Ожидание переносится легче, когда назван срок (жалоба на «сорок минут»).
    await mark(task_id, AssetKind.voice, str(voice), {"duration_sec": round(total, 2)},
               say=f"🎙 Озвучка готова — {total:.0f} секунд.\n"
                   f"🎬 Снимаю {len(shots)} планов, это примерно "
                   f"{_eta_minutes(len(shots))} минут.")

    # Границы планов: при озвучке по кадрам они известны точно, без расшифровки.
    timed = (_fit_to_shots(shots, starts, total) if starts is not None
             else await _timed_plan(shots, work / "voice.mp3", total, work))
    if timed is not None:
        shots, durs = timed
        logger.info("story: склейки по речи — {} планов, самый длинный {:.1f}с",
                    len(shots), max(durs))
        return await _shoot_all(shots, durs, voice, total, work, task_id)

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
    return await _shoot_all(shots, durs, voice, total, work, task_id)


async def _shoot_all(shots: list[Shot], durs: list[float], voice: Path, total: float,
                     work: Path, task_id: int | None) -> tuple[bytes, float]:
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
    return await _assemble(parts, voice, total, work,
                           texts=[s.text for s in shots], durs=list(durs)), total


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
            # Просим столько планов, чтобы текст закрылся РАЗНЫМИ кадрами, и
            # считаем по комфортным восьми секундам, а не по потолку: план
            # длиннее потолка всё равно делится на два одинаковых кадра.
            want = max(6, min(settings.story_max_shots,
                              math.ceil(est_sec / COMFORT_SHOT_SEC) + 1))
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
            warn = await numbers_note(shots, f"{brief}\n{note or ''}")
            await hold_for_review(task_id, story_script_text(shots) + warn)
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
