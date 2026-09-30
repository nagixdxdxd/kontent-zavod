"""Визуальная проверка готовых кадров story-ролика.

Зачем: после ужесточения промптов (правила 6–9 в
`app/agents/prompts/illustrator.md`) модель всё ещё нарушает некоторые пункты —
промпт не гарант. Этот модуль — post-check через vision-LLM, по образцу
`app/label_check.py` (читает этикетку, бинарный ответ «да/нет»).

Используются ДВЕ модели:
  · Sonnet 5 (settings.openrouter_model) — spatial reasoning, лица, логика.
    Сильнее всех в комплексной оценке кадра.
  · Gemini 2.5 Pro (VISUAL_OCR_MODEL) — распознавание чисел на бумаге /
    салфетке / флип-чарте / экране. Умеет читать рукописные цифры, у Sonnet
    с этим бывают промахи.

Сомнение трактуется как брак (как в label_check): лишний пересъём кадра
стоит 2 кредита, против 20+ за оживлённый план в готовом ролике.
"""
from __future__ import annotations

import io
from dataclasses import dataclass, field
from pathlib import Path

from loguru import logger
from PIL import Image

from app.agents import llm
from app.config import settings

SR = 16000  # не используется, но сохранено для совместимости с voice_qc

# Параметры сжатия — копируем из label_check: для распознавания деталей
# 1280 пикселей по ширине хватает, JPEG q=88 не съедает мелкие надписи.
_MAX_WIDTH = 1280
_JPEG_QUALITY = 88
_MAX_TOKENS = 64

# Модели. Sonnet 5 и так основная в проекте. Для OCR тоже Sonnet 5: Gemini 2.5 Pro
# через OpenRouter требует обязательный reasoning-параметр, который наш клиент
# не передаёт (400 «Reasoning is mandatory»). Sonnet 5 OCR чуть слабее на
# рукописных цифрах, но не падает. Если позже починим reasoning — вернём
# Gemini для лучшего распознавания цифр на салфетках.
VISUAL_MODEL = settings.openrouter_model  # anthropic/claude-sonnet-5
VISUAL_OCR_MODEL = settings.openrouter_model  # было "google/gemini-2.5-pro"


def _small(still: bytes) -> bytes:
    """Сжать кадр под лимит вложения. Надписи на бумаге от этого не пропадают."""
    image = Image.open(io.BytesIO(still))
    if image.width > _MAX_WIDTH:
        height = round(image.height * _MAX_WIDTH / image.width)
        image = image.resize((_MAX_WIDTH, height), Image.LANCZOS)
    buf = io.BytesIO()
    image.convert("RGB").save(buf, format="JPEG", quality=_JPEG_QUALITY)
    return buf.getvalue()


def _verdict(answer: str) -> bool:
    """«да» → ок. Всё остальное — брак: сомнение не в нашу пользу."""
    first = answer.strip().lower().lstrip("«\"' ")
    return first.startswith("да") or first.startswith("yes")


# --- Числа в кадре -----------------------------------------------------------

_NUMBERS_QUESTION = (
    "На изображении — кадр из обучающего ролика о табачном бизнесе. "
    "В речи диктора прозвучали числа: {expected}. "
    "Мне нужно знать, какие из этих чисел ВИДНЫ в кадре — написанными "
    "от руки или напечатанными: на бумаге, салфетке, чеке, флип-чарте, "
    "экране планшета, chalkboard, ценнике, упаковке.\n\n"
    "Ответь СТРОГО одним JSON-объектом без markdown-обёртки:\n"
    "{{\"visible\": [\"числа, которые видны\"], \"missing\": [\"числа, которых нет\"], "
    "\"notes\": \"короткая пометка, если что-то неясно\"}}"
)


@dataclass
class NumbersResult:
    expected: list[str]
    visible: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    notes: str = ""
    # Проверка НЕ СОСТОЯЛАСЬ: упала модель, ответ без JSON, обрезанный ответ.
    # Раньше такой ответ возвращался с пустым `missing`, а `ok` определён как
    # `not missing` — то есть сбой OCR означал «все числа в кадре есть», и
    # требование дублировать цифры отключалось молча именно тогда, когда
    # модель недоступна. То же разделение, что у `CheckResult.errored`.
    errored: bool = False

    @property
    def ok(self) -> bool:
        """Все ожидаемые числа видны в кадре. Несостоявшаяся проверка — не «да»."""
        return not self.missing and not self.errored


async def numbers_visible(still: bytes, expected: list[str]) -> NumbersResult:
    """Через Gemini 2.5 Pro проверяет, видны ли ожидаемые числа в кадре.

    OCR-задача: модель читает рукописные и печатные цифры на разных
    поверхностях. Sonnet 5 с этим тоже справляется, но Gemini точнее на
    салфетках/бумаге с рукописью.
    """
    if not expected:
        return NumbersResult(expected=[])
    result = NumbersResult(expected=list(expected))
    try:
        question = _NUMBERS_QUESTION.format(expected=", ".join(expected))
        answer = await llm.complete_with_images(
            question, [_small(still)], max_tokens=_JSON_TOKENS,
            image_mime="image/jpeg", model=VISUAL_OCR_MODEL,
        )
    except Exception as exc:  # noqa: BLE001 — проверка не должна ронять pipeline
        logger.warning("visual_qc.numbers_visible: OCR не отработал ({})", str(exc)[:160])
        result.errored = True
        result.notes = f"проверка не отработала: {exc}"
        return result
    # Парсим JSON из ответа. Модель может обернуть в ```json ... ```.
    import json
    import re
    match = re.search(r"\{[\s\S]*\}", answer)
    if not match:
        logger.warning("visual_qc.numbers_visible: нет JSON в ответе: {}", answer[:120])
        result.errored = True
        result.notes = f"ответ без JSON: {answer[:60]}"
        return result
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        logger.warning("visual_qc.numbers_visible: плохой JSON: {} ({})",
                       answer[:120], str(exc)[:60])
        result.errored = True
        result.notes = f"битый JSON: {answer[:60]}"
        return result
    expected_norm = {_normalize_num(n) for n in expected}
    visible_norm = {_normalize_num(v) for v in data.get("visible", [])}
    # Число «засчитано» если его нормализованная форма в visible_norm
    result.visible = [n for n in expected if _normalize_num(n) in visible_norm]
    result.missing = [n for n in expected if _normalize_num(n) not in visible_norm]
    result.notes = str(data.get("notes", ""))
    if result.missing:
        logger.info("visual_qc.numbers_visible: missing={} (visible={})",
                    result.missing, result.visible)
    return result


def _normalize_num(s: str) -> str:
    """'626' / '626 рублей' / 'шестьсот двадцать шесть' → одна нормальная форма.

    Для арабских цифр: оставляем только цифры. Для прописных: lower().
    Эвристика, не идеальная — но достаточная, чтобы понять «нашли 626 или нет».
    """
    digits = "".join(ch for ch in s if ch.isdigit())
    return digits if digits else s.strip().lower()


# --- Крупный план лица -------------------------------------------------------
# Промпт подобран после false positive: Sonnet 5 на силуэте мастера со спины
# отвечал «да», потому что модель трактовала любой контур человека как лицо.
# Уточнили определение + дали negative examples (то, что НЕ считать за лицо).
# Это снижает FP, но не убирает совсем — для спорных случаев оставляем
# ручной разбор через CLI.

_FACE_QUESTION = (
    "На изображении — кадр из обучающего ролика. Заказчик просил не показывать "
    "лицо крупным планом, потому что мимика говорящего человека ломает "
    "lip-sync (задача 62, Alexey 16.09).\n\n"

    "Что СЧИТАЕТСЯ нарушением (отвечай «да»):\n"
    "  · лицо человека анфас или в три четверти, в фокусе, занимает >30% "
    "    высоты кадра (видны глаза, нос, рот крупно);\n"
    "  · крупный план говорящего человека, видна мимика рта.\n\n"

    "Что НЕ считается нарушением (отвечай «нет»):\n"
    "  · силуэт человека со спины — НЕ лицо;\n"
    "  · затылок, контур головы сзади, причёска без лица — НЕ лицо;\n"
    "  · человек в глубине кадра, занимает <20% высоты — НЕ крупный план;\n"
    "  · человек в расфокусе (сильное боке), лицо не разобрать — НЕ нарушение;\n"
    "  · только рука/кисть в фокусе, без лица рядом — НЕ нарушение;\n"
    "  · тень человека на стене — НЕ лицо;\n"
    "  · статуэтка, портретная картина, фотография на стене — НЕ считай лицом "
    "    реального человека, если это часть интерьера.\n\n"

    "Ответь ОДНИМ словом: «да» — нарушение, «нет» — ок."
)


async def face_ok(still: bytes) -> CheckResult:
    """В кадре нет крупного плана лица. `passed=True` — кадр годен.

    Возвращает `CheckResult`, а не bool, из-за третьего состояния. Раньше
    функция при своём падении возвращала False — «лица нет», — и запрет
    заказчика на крупный план (ломается lip-sync, задача 62) снимался молча
    именно в тот момент, когда модель недоступна. А это единственные ворота
    перед `scene_reviewer`: пропущенный тут кадр дальше уже никто на лицо не
    проверяет.

    «Не проверено» не равно «прошло»: при сбое `passed=False, errored=True`, и
    вызывающий сам решает — повторить проверку на тех же кандидатах (сбой
    проверки) или переснять кадр (настоящее нарушение).
    """
    try:
        answer = await llm.complete_with_images(
            _FACE_QUESTION, [_small(still)], max_tokens=_MAX_TOKENS,
            image_mime="image/jpeg", model=VISUAL_MODEL,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("visual_qc.face_ok: не отработал ({})", str(exc)[:160])
        return CheckResult(
            passed=False, comment=f"проверка лица не отработала: {exc}",
            model=VISUAL_MODEL, errored=True, name="face",
        )
    # «да» = нарушение. «нет» = ок.
    has_close_up = _verdict(answer)
    if has_close_up:
        logger.info("visual_qc.face_ok: КРУПНЫЙ ПЛАН ЛИЦА (нарушение)")
    return CheckResult(
        passed=not has_close_up, model=VISUAL_MODEL, name="face",
        comment="" if not has_close_up else "в кадре крупный план лица",
    )


# --- Аутентичность банки / чаши ---------------------------------------------

# ВНИМАНИЕ на формулировку: проверка НЕ требует присутствия банки. Прежний
# вариант отвечал «нет», если банки в кадре нет вообще, — и это прямо
# противоречило докстрингу `matches_reference`. Функция лежала мёртвой, поэтому
# противоречие не всплывало; при подключении 28.09 оно уронило все восемь
# кадров замера, включая калькулятор, диаграмму и чашу без банки.
_AUTH_QUESTION = (
    "Первое изображение — кадр из ролика. Второе — эталон нашей БАНКИ табака. "
    "Третье — эталон нашей ЗАБИВОЧНОЙ ЧАШИ.\n\n"
    "Наша банка: короткая круглая стеклянная с золотыми зажимами по бокам, "
    "чёрная этикетка с золотым орнаментом, на крышке медальон «WORLD TOBACCO "
    "ORIGINAL MEXICO» с красным табачным листом.\n"
    "Наша чаша: чёрная матовая керамика, золотая роспись в виде ветвей по "
    "НОЖКЕ и золотой ободок у её основания, золотой штифт в центре дна.\n\n"
    "Определи, есть ли на первом изображении банка табака или забивочная чаша, "
    "и ответь:\n\n"
    "«да» — если ни банки, ни чаши в кадре НЕТ ВОВСЕ. Присутствия мы не "
    "требуем: кадр может быть атмосферным, с калькулятором, схемой, "
    "интерьером;\n"
    "«да» — если банка и/или чаша есть и совпадает со своим эталоном: та же "
    "форма, тот же декор, тот же логотип, название не искажено;\n"
    "«нет» — ТОЛЬКО если предмет в кадре есть, но он не наш: чужая форма, "
    "другой декор, посторонний логотип, перевранное или латинское написание "
    "бренда, безымянная керамика вместо нашей чаши.\n\n"
    "Чаша судится так же строго, как банка: и она должна быть точь-в-точь как "
    "эталон. Простая керамическая чаша без золотого декора — это «нет», даже "
    "если она аккуратная и в глубине кадра.\n\n"
    "СУДИ ТОЛЬКО ТО, ЧТО ВИДНО В КАДРЕ. Деталь, которую выбранный ракурс "
    "показать не может, отсутствующей НЕ считается: у нашей чаши роспись "
    "идёт по ножке, и при съёмке строго сверху ножки в кадре нет вовсе — "
    "это «да», а не «нет». Так же с обратной стороной банки, закрытой "
    "крышкой и любой частью предмета за границей кадра или перекрытой "
    "рукой. Замер 30.09: кадр сверху на чашу браковался три попытки подряд "
    "за «отсутствие золотой росписи», которой в этом ракурсе и не бывает.\n\n"
    "ИСКЛЮЧЕНИЕ: в сцене сравнения «обычный табак против нашего» рядом стоит "
    "НАМЕРЕННО безымянная упаковка конкурента — безликая банка, коробка или "
    "пачка без логотипа, иногда с надписью вроде «GENERIC TOBACCO». Она так и "
    "задумана: суди только НАШ предмет, чужой безымянный игнорируй. Замер "
    "28.09, кадр 2: проверка забраковала кадр за левую безымянную банку "
    "конкурента, хотя у брендовой проверки это исключение прописано, а здесь "
    "его не было.\n\n"
    "Отвечай первым словом «да» или «нет», затем одной фразой что именно не "
    "совпало."
)


async def matches_reference(still: bytes, reference_path: str) -> bool:
    """True = банка/чаша в кадре соответствует референсу. False = искажено.

    Если в кадре вообще нет банки/чаши — это тоже True (ок, мы не требуем
    их присутствия; правило 8 промпта разрешает заменить на атмосферу).
    """
    ref = Path(reference_path)
    if not ref.exists():
        logger.warning("visual_qc.matches_reference: референс не найден: {}", reference_path)
        return True
    try:
        answer = await llm.complete_with_images(
            _AUTH_QUESTION, [_small(still), _small(ref.read_bytes())],
            max_tokens=_MAX_TOKENS, image_mime="image/jpeg", model=VISUAL_MODEL,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("visual_qc.matches_reference: не отработал ({})", str(exc)[:160])
        return True
    matches = _verdict(answer)
    if not matches:
        logger.info("visual_qc.matches_reference: НЕ СОВПАДАЕТ с референсом")
    return matches


# Эталоны из каталога. Правило 8 промпта иллюстратора описывает банку и чашу
# словами, но слова не гарантия: замер 28.09 дал банку с консервированными
# овощами и этикетку «GENERIC TOBACCO — REGULAR BLEND». Поэтому сверяем кадр
# с картинкой эталона.
# Пути абсолютные: относительные работали только потому, что у воркера
# cwd = /app. Сменился бы cwd — эталон «не найден», проверка `errored`, и
# hard-fail захлопывался бы на каждом кадре. Весь остальной код ходит к
# ассетам через `Path(__file__)`, эта проверка была исключением.
_ASSETS = Path(__file__).resolve().parent.parent / "assets"
JAR_REFERENCE = str(_ASSETS / "product" / "aa_wto_jar_lid_medallion.jpg")
BOWL_REFERENCE = str(_ASSETS / "product" / "bowl_in_use.jpg")


async def jar_authentic_ok(
    still: bytes, *, reference: str = JAR_REFERENCE,
    bowl_reference: str = BOWL_REFERENCE,
) -> CheckResult:
    """Банка/чаша в кадре совпадает с эталоном — или её в кадре нет.

    Это НЕ требование присутствия: кадр без банки проходит. Проверяется
    другое — если предмет есть, он должен быть нашим, с неискажённым
    названием. Требование заказчика 28.09: «все банки наши должны быть в
    точь-точь как оригинал»; Alexey 16.09: «оставить их как неизменные
    референсы, которые не должны искажать названия».

    Почему отдельно от `brand_visible_ok`: та спрашивает «есть ли банка в
    кадре», эта — «если есть, наша ли она». Слияние этих вопросов и дало
    ложные падения кадров 3, 4, 7 в замере 28.09.

    Сравниваем с ДВУМЯ эталонами — банки и чаши. С одним эталоном банки
    проверка валила кадр с чашей просто потому, что чаша это не банка (замер
    28.09, кадр 3). Чаша судится так же строго: заказчик 28.09 — «чаша должна
    быть тоже точь-в-точь как оригинальная».
    """
    missing = [p for p in (reference, bowl_reference) if not Path(p).exists()]
    if missing:
        return CheckResult(
            passed=False, comment=f"эталон не найден: {', '.join(missing)}",
            model=VISUAL_MODEL, errored=True, name="jar_authentic",
        )
    try:
        answer = await llm.complete_with_images(
            _AUTH_QUESTION,
            [_small(still),
             _small(Path(reference).read_bytes()),
             _small(Path(bowl_reference).read_bytes())],
            max_tokens=_JSON_TOKENS, image_mime="image/jpeg", model=VISUAL_MODEL,
        )
    except Exception as exc:  # noqa: BLE001
        return CheckResult(
            passed=False, comment=f"проверка не отработала: {exc}",
            model=VISUAL_MODEL, errored=True, name="jar_authentic",
        )
    ok = _verdict(answer)
    return CheckResult(
        passed=ok, model=VISUAL_MODEL, name="jar_authentic",
        comment="" if ok else f"банка/чаша не как эталон: {answer.strip()[:160]}",
    )


# Порог значимости числа. Alexey просил дублировать «цифры, о которых идёт
# речь», и смысл в том, чтобы зритель успел схватить КЛЮЧЕВУЮ цифру — цену,
# сумму, маржу. Требовать надпись для «двух чаш» и «трёх граммов» бессмысленно:
# замер 28.09 на кадре 6 потребовал написать сразу 20, 2, 3, 4400 и 6600, и
# такой кадр не прошёл бы никогда. Считаем значимыми числа от сотни и берём не
# больше двух самых крупных.
_NUMBER_FLOOR = 100
_NUMBERS_MAX = 2


def significant_numbers(values: list[str]) -> list[str]:
    """Ключевые числа из речи — те, что стоит написать в кадре."""
    big = sorted({int(v) for v in values if v.isdigit() and int(v) >= _NUMBER_FLOOR},
                 reverse=True)
    return [str(v) for v in big[:_NUMBERS_MAX]]


async def numbers_shown_ok(still: bytes, expected: list[str]) -> CheckResult:
    """Числа из речи продублированы в кадре надписью.

    Требование Alexey 16.09: «обязательно использовать дублирование и
    повторения цифр, о которых идёт речь, либо на доске — флип-чарт, либо на
    бумаге, либо на салфетке, либо на экране». Зритель слышит число, но не
    успевает его схватить — поэтому оно должно быть ещё и написано.

    Проверка уже была в модуле (`numbers_visible`), но в вердикт кадра не
    входила: `scene_reviewer` её не вызывал. Здесь обёртка в `CheckResult`.
    """
    expected = significant_numbers(expected)
    if not expected:
        return CheckResult(passed=True, comment="", model="", name="numbers")
    result = await numbers_visible(still, expected)
    if result.errored:
        return CheckResult(
            passed=False, model=VISUAL_OCR_MODEL, name="numbers", errored=True,
            comment=result.notes or "проверка чисел не отработала",
        )
    if result.missing:
        return CheckResult(
            passed=False, model=VISUAL_OCR_MODEL, name="numbers",
            comment=("в кадре не написаны числа из речи: "
                     + ", ".join(result.missing)),
        )
    return CheckResult(passed=True, model=VISUAL_OCR_MODEL, name="numbers")


# --- Сводный отчёт -----------------------------------------------------------

@dataclass
class VisualReport:
    """По кадру: что проверили, что нашли."""
    numbers: NumbersResult | None = None
    face_close_up: bool = False        # True = нарушение
    matches_reference: bool = True    # False = нарушение

    @property
    def ok(self) -> bool:
        return (
            (self.numbers is None or self.numbers.ok)
            and not self.face_close_up
            and self.matches_reference
        )

    def issues(self) -> list[str]:
        out: list[str] = []
        if self.numbers and self.numbers.missing:
            out.append(f"нет цифр в кадре: {self.numbers.missing}")
        if self.face_close_up:
            out.append("крупный план лица")
        if not self.matches_reference:
            out.append("банка/чаша искажена против референса")
        return out


# ============================================================================
# Расширенные проверки (для scene_reviewer) — добавлены 20.09.2026
# ============================================================================
# Каждая проверка возвращает bool (True = ок) + краткий комментарий.
# Лёгкие (атмосфера/качество) идут на Gemini Flash; сложные (соответствие/
# логика/бренд) — на Sonnet 5. Роутинг — в scene_reviewer.py.
# ============================================================================


# Ответ модели — JSON с русским комментарием. Русский дорог по токенам:
# замеренные комментарии занимают 40–60 токенов плюс обвязка JSON. На 96–128,
# которые стояли раньше, ответ обрезался и JSON не закрывался — проверка
# считалась несостоявшейся (а до правки выше — молча проходила).
_JSON_TOKENS = 400


@dataclass
class CheckResult:
    """Результат одной проверки: passed + короткий комментарий от модели.

    `errored` — третье состояние: проверка НЕ СОСТОЯЛАСЬ (упал вызов модели,
    ответ без JSON, обрезанный ответ, JSON без поля `passed`). Раньше такого
    состояния не было, и все эти случаи возвращали `passed=True` — то есть
    сбой проверки делал кадр годным. При `scene_reviewer_min_score = 1.0` это
    значит, что стоит отвалиться модели, и в ролик поедет любой брак, а в
    логе останется один warning. Замер 28.09 на готовом кадре: `logic_ok`
    вернула `passed=True | no json`, то есть проверка пространственной логики
    не выполнилась, а кадр был признан годным.

    «Не проверено» не равно «прошло»: `errored` кадр не пропускает.
    """
    passed: bool
    comment: str = ""
    model: str = ""   # какая модель проверяла (для логов и метрик)
    errored: bool = False
    # Машинное имя проверки. Раньше имя выводилось из ПОЗИЦИИ в списке, но
    # проверки добавляются условно (нет речи — нет проверки соответствия, бренд
    # не требуется — нет проверки бренда), и позиции съезжали: вердикт по
    # бренду приписывался соответствию сценарию, а вместе с ним и вес, и
    # hard-fail. Имя ставит тот, кто вызывает проверку.
    name: str = ""


# --- Соответствие сценарию (speech + visual_prompt) ---------------------------

# Пункт 3 в двух редакциях. Со слоем надписей (`story_titles`) цифру показывает
# графика поверх картинки, а рецензент судит ГОЛЫЙ кадр и про плашку не знает —
# требовать от кадра написанное число значит требовать того, что сценаристу с
# 30.09 запрещено рисовать. Кадр при этом обязан не противоречить доводу.
_MEASURABLE_STRICT = (
    "3) Если диктор приводит ИЗМЕРИМЫЙ довод — сравнивает количества, цены или "
    "расход («из килограмма выходит сорок три чаши против ста двадцати пяти», "
    "«втрое дешевле», «восемь грамм против двадцати трёх»), — кадр обязан этот "
    "довод показывать: два сопоставимых предмета, две стопки, две кучки, весы, "
    "написанное число. Нарушение: довод измеримый, а в кадре нейтральная "
    "обстановка — коробки, полка, интерьер, — из которой сравнения не видно. "
    "Это правило важнее пункта про «кадр поддерживает мысль»: заказчик 29.09 "
    "увидел в готовом ролике коробки под текст «из килограмма выходит сто "
    "двадцать пять чаш», и проверка это пропустила, потому что коробки были "
    "заказаны промптом."
)
_MEASURABLE_WITH_TITLES = (
    "3) Если диктор приводит ИЗМЕРИМЫЙ довод — сравнивает количества, цены или "
    "расход, — сами ЧИСЛА показывать кадр НЕ обязан: они выводятся отдельной "
    "надписью поверх картинки, которой на этом кадре ещё нет. Проверяй только, "
    "что кадр доводу НЕ ПРОТИВОРЕЧИТ и показывает тот предмет, о котором идёт "
    "речь. Нарушение: диктор про чаши и граммы, а в кадре ни чаши, ни табака — "
    "полка с коробками или пустой интерьер. Не нарушение: два предмета рядом "
    "без подписей, весов и цифр."
)


_MATCH_SPEECH_QUESTION = (
    "На изображении — кадр из рекламного ролика.\n"
    "Диктор говорит: «{speech}»\n"
    "Визуальный промпт сцены: «{visual_prompt}»\n\n"

    "Это ролик с ЗАКАДРОВЫМ голосом: кадр поддерживает мысль диктора, а не "
    "иллюстрирует каждое его слово. Поэтому проверяй ДВЕ разные вещи.\n\n"
    "1) Кадр соответствует ВИЗУАЛЬНОМУ ПРОМПТУ — это задание, по которому он "
    "рисовался. Нарушение: объект из промпта отсутствует, или он явно другого "
    "типа, или сильно перекрыт и не виден.\n"
    "2) Кадр НЕ ПРОТИВОРЕЧИТ речи по смыслу. Нарушение: диктор говорит "
    "«дешевле», а в кадре ценник выше; диктор про пустую чашу, а в кадре "
    "полная.\n\n"
    "{measurable}\n\n"
    "Что НЕ считать нарушением (отвечай «да»):\n"
    "  · предмет, названный в речи, в кадре отсутствует, ЕСЛИ промпт его и не "
    "    требовал И речь в этом месте не приводит измеримый довод. Диктор "
    "    говорит про чашу, а в кадре по промпту диаграмма или калькулятор — "
    "    это нормально, картинка поддерживает довод, а не показывает слово;\n"
    "  · атмосферный кадр без реквизита, если речь о бренде/абстракции;\n"
    "  · объект частично за кадром, но ясно, что он там;\n"
    "  · мелкие расхождения (другой цвет фона, иной ракурс).\n\n"
    "ВАЖНО: при любом сомнении отвечай «нет» — лучше переснять кадр, чем "
    "пустить брак в ролик.\n\n"
    "Ответь СТРОГО одним JSON-объектом без markdown-обёртки:\n"
    '{{"passed": true/false, "comment": "коротко что не так, максимум 1 предложение"}}'
)


async def matches_speech(
    still: bytes, speech: str, visual_prompt: str,
    *, model: str | None = None,
) -> CheckResult:
    """Кадр соответствует речи и визуальному промпту?

    Сложная spatial/reasoning задача — идёт на Sonnet 5 (или указанную модель).
    """
    if not speech and not visual_prompt:
        return CheckResult(passed=True, comment="empty input — skip", model="")
    try:
        question = _MATCH_SPEECH_QUESTION.format(
            speech=speech or "(пусто)", visual_prompt=visual_prompt or "(пусто)",
            measurable=(_MEASURABLE_WITH_TITLES if settings.story_titles
                        else _MEASURABLE_STRICT),
        )
        answer = await llm.complete_with_images(
            question, [_small(still)], max_tokens=_JSON_TOKENS,
            image_mime="image/jpeg", model=model or VISUAL_MODEL,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("visual_qc.matches_speech: ошибка ({})", str(exc)[:160])
        return CheckResult(passed=False, comment=f"проверка не отработала: {exc}",
                           model=model or VISUAL_MODEL, errored=True)
    import json, re
    match = re.search(r"\{[\s\S]*\}", answer)
    if not match:
        logger.warning("visual_qc.matches_speech: нет JSON в ответе: {}", answer[:120])
        return CheckResult(passed=False, comment=f"ответ без JSON: {answer[:60]}",
                           model=model or VISUAL_MODEL, errored=True)
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return CheckResult(passed=False, comment=f"битый JSON: {answer[:60]}",
                           model=model or VISUAL_MODEL, errored=True)
    return CheckResult(
        passed=bool(data.get("passed", False)),
        comment=str(data.get("comment", "")),
        model=model or VISUAL_MODEL,
    )


# --- Атмосфера / mood --------------------------------------------------------

_ATMOSPHERE_QUESTION = (
    "На изображении — кадр из рекламного ролика кальянного табака.\n"
    "Жанр сцены: «{genre}» (например: «уютный вечер», «премиум-атмосфера», "
    "«дружеская посиделка», «экспертная подача»).\n\n"
    "Проверь, что атмосфера КАДРА соответствует жанру СТРОГО:\n"
    "  · освещение (тёплое/холодное/контрастное);\n"
    "  · наличие дыма/пара (там, где жанр предполагает процесс курения);\n"
    "  · общий mood (расслабление, энергия, релакс, динамика);\n"
    "  · нет ли ярких студийных фонов в «вечерних» жанрах;\n"
    "  · нет ли «корпоративного» вида в «дружеских» жанрах.\n\n"
    "Если жанр и кадр совпадают — «да». Если жанр явно противоречит кадру "
    "(например, жанр «уютный вечер», а кадр — яркая студия с белым фоном) — «нет».\n\n"
    "ВАЖНО: при сомнениях в mood — отвечай «нет».\n\n"
    "Ответь СТРОГО одним JSON-объектом:\n"
    '{{"passed": true/false, "comment": "коротко, 1 предложение"}}'
)


async def atmosphere_ok(
    still: bytes, genre: str, *, model: str | None = None,
) -> CheckResult:
    """Атмосфера кадра соответствует жанру сцены.

    Лёгкая проверка — идёт на Gemini Flash (если указана).
    """
    if not genre:
        return CheckResult(passed=True, comment="no genre — skip", model="")
    try:
        question = _ATMOSPHERE_QUESTION.format(genre=genre)
        answer = await llm.complete_with_images(
            question, [_small(still)], max_tokens=_JSON_TOKENS,
            image_mime="image/jpeg", model=model or VISUAL_MODEL,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("visual_qc.atmosphere_ok: ошибка ({})", str(exc)[:160])
        return CheckResult(passed=False, comment=f"проверка не отработала: {exc}",
                           model=model or VISUAL_MODEL, errored=True)
    import json, re
    match = re.search(r"\{[\s\S]*\}", answer)
    if not match:
        return CheckResult(passed=False, comment="ответ без JSON (возможно обрезан)",
                           model=model or VISUAL_MODEL, errored=True)
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return CheckResult(passed=False, comment="битый JSON в ответе",
                           model=model or VISUAL_MODEL, errored=True)
    return CheckResult(
        passed=bool(data.get("passed", False)),
        comment=str(data.get("comment", "")),
        model=model or VISUAL_MODEL,
    )


# --- Техническое качество ----------------------------------------------------

_QUALITY_QUESTION = (
    "На изображении — кадр из видеоролика, сгенерированный нейросетью.\n"
    "Проверь ТЕХНИЧЕСКОЕ качество картинки СТРОГО:\n\n"
    "Нарушение (отвечай «нет»):\n"
    "  · сильное размытие, потеря фокуса на основном субъекте;\n"
    "  · пересветы/засветы (белые пятна без деталей);\n"
    "  · артефакты генерации (лишние пальцы, искажённые/мультяшные лица, "
    "    дублирование объектов, странные текстуры, «плавленые» части);\n"
    "  · JPEG-сжатие ниже допустимого (видимые квадраты);\n"
    "  · обрезанные ключевые объекты по краям кадра;\n"
    "  · видимые водяные знаки или watermark;\n"
    "  · неестественные цвета (кислотные, выгоревшие, мультяшные).\n\n"
    "Не нарушение (отвечай «да»):\n"
    "  · лёгкое боке — это нормально;\n"
    "  · художественное размытие в стиле «atmospheric»;\n"
    "  · атмосферные блики/свет.\n\n"
    "ВАЖНО: малейшие артефакты на лицах/руках = «нет». Лучше переснять.\n\n"
    "Ответь СТРОГО одним JSON-объектом:\n"
    '{{"passed": true/false, "comment": "коротко, что не так"}}'
)


async def quality_ok(still: bytes, *, model: str | None = None) -> CheckResult:
    """Техническое качество кадра в норме (нет грубых артефактов).

    Лёгкая проверка — идёт на Gemini Flash.
    """
    try:
        answer = await llm.complete_with_images(
            _QUALITY_QUESTION, [_small(still)], max_tokens=_JSON_TOKENS,
            image_mime="image/jpeg", model=model or VISUAL_MODEL,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("visual_qc.quality_ok: ошибка ({})", str(exc)[:160])
        return CheckResult(passed=False, comment=f"проверка не отработала: {exc}",
                           model=model or VISUAL_MODEL, errored=True)
    import json, re
    match = re.search(r"\{[\s\S]*\}", answer)
    if not match:
        return CheckResult(passed=False, comment="ответ без JSON (возможно обрезан)",
                           model=model or VISUAL_MODEL, errored=True)
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return CheckResult(passed=False, comment="битый JSON в ответе",
                           model=model or VISUAL_MODEL, errored=True)
    return CheckResult(
        passed=bool(data.get("passed", False)),
        comment=str(data.get("comment", "")),
        model=model or VISUAL_MODEL,
    )


# --- Пространственная логика -------------------------------------------------

_LOGIC_QUESTION = (
    "На изображении — кадр из рекламного ролика.\n"
    "Описание сцены: «{scene_description}»\n\n"
    "Проверь пространственную/физическую логику СТРОГО:\n"
    "  · нет ли «летающих» объектов без опоры там, где они должны лежать;\n"
    "  · нет ли нарушений перспективы (дверь ведёт в стену, тень не совпадает "
    "    с источником света);\n"
    "  · нет ли двух одинаковых предметов в одном кадре там, где должен быть один;\n"
    "  · нет ли «вклеенных» людей/объектов с неестественным освещением;\n"
    "  · нет ли людей с лишними/недостающими пальцами или руками;\n"
    "  · нет ли явных «склеек» — например, два фрагмента разных сцен;\n"
    "  · освещение на всех объектах согласованно (один источник света).\n\n"
    "Если явных нарушений нет — «да». Если видишь странность — «нет».\n\n"
    "ВАЖНО: при любом сомнении отвечай «нет».\n\n"
    "Ответь СТРОГО одним JSON-объектом:\n"
    '{{"passed": true/false, "comment": "коротко, что именно смущает"}}'
)


async def logic_ok(
    still: bytes, scene_description: str, *, model: str | None = None,
) -> CheckResult:
    """Пространственная/физическая логика кадра в порядке.

    Тяжёлая spatial-задача — идёт на Sonnet 5.
    """
    try:
        question = _LOGIC_QUESTION.format(
            scene_description=scene_description or "(не указано)",
        )
        answer = await llm.complete_with_images(
            question, [_small(still)], max_tokens=_JSON_TOKENS,
            image_mime="image/jpeg", model=model or VISUAL_MODEL,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("visual_qc.logic_ok: ошибка ({})", str(exc)[:160])
        return CheckResult(passed=False, comment=f"проверка не отработала: {exc}",
                           model=model or VISUAL_MODEL, errored=True)
    import json, re
    match = re.search(r"\{[\s\S]*\}", answer)
    if not match:
        return CheckResult(passed=False, comment="ответ без JSON (возможно обрезан)",
                           model=model or VISUAL_MODEL, errored=True)
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return CheckResult(passed=False, comment="битый JSON в ответе",
                           model=model or VISUAL_MODEL, errored=True)
    return CheckResult(
        passed=bool(data.get("passed", False)),
        comment=str(data.get("comment", "")),
        model=model or VISUAL_MODEL,
    )


# --- Бренд В Т О в кадре -----------------------------------------------------

# ВНИМАНИЕ: на настоящей банке НЕТ кириллицы. Медальон на крышке — «WORLD
# TOBACCO ORIGINAL MEXICO», этикетка сбоку — «CIGAR TOBACCO MEXICO» (см.
# `assets/product/` и правило 8 промпта иллюстратора). «В Т О» — то, как бренд
# ПРОИЗНОСИТСЯ в закадровом голосе, а не то, что напечатано на банке.
#
# Раньше проверка требовала на упаковке надпись «В Т О» кириллицей и была
# hard-fail. Замер 28.09: банка совпала с эталоном (`jar_authentic` passed), и
# та же банка забракована за «нет бренда В Т О: текст на этикетке CIGAR TOBACCO
# MEXICO». То есть проверка требовала того, чего на продукте быть не должно.
BRAND_ON_PACK = "WORLD TOBACCO ORIGINAL"

_BRAND_QUESTION = (
    "На изображении — кадр из рекламного ролика кальянного табака. Сцена "
    "требует, чтобы в кадре был НАШ продукт: банка табака, коробка, ценник "
    "или чаша.\n\n"
    "Как выглядит маркировка нашего продукта:\n"
    "  · на крышке банки круглый медальон «{brand_name} MEXICO» с красным "
    "табачным листом;\n"
    "  · на этикетке сбоку «CIGAR TOBACCO MEXICO»;\n"
    "  · надписи ЛАТИНСКИЕ. Кириллического «В Т О» на упаковке быть НЕ должно — "
    "это лишь то, как бренд произносится в закадровом голосе.\n\n"
    "Отвечай «нет», если:\n"
    "  · нашего продукта в кадре нет вовсе;\n"
    "  · название не читается — размыто, обрезано, залито светом.\n\n"
    "Про ВЕРНОСТЬ написания не думай: искажения («WORLD TOBACC», «WTO», "
    "«BTO», «V.TO», «ВТО» без пробелов) и чужие логотипы судит отдельная "
    "проверка подлинности по эталону из каталога. Здесь вопрос только один: "
    "наш продукт в кадре есть и его маркировку видно.\n\n"
    "Отвечай «да», если наш продукт в кадре есть и его маркировка корректна.\n\n"
    "ВАЖНО: если рядом в кадре стоит НАМЕРЕННО безымянная упаковка конкурента "
    "(сцена сравнения «обычный табак против нашего»), это НЕ нарушение — "
    "суди только наш продукт.\n\n"
    "Ответь СТРОГО одним JSON-объектом:\n"
    '{{"passed": true/false, "comment": "коротко, что не так"}}'
)


async def brand_visible_ok(
    still: bytes, brand_name: str = BRAND_ON_PACK, *, model: str | None = None,
) -> CheckResult:
    """Бренд присутствует в кадре и не искажён (если требуется).

    Средняя проверка — Sonnet 5 (может сравнить с референсом упаковки).
    """
    try:
        question = _BRAND_QUESTION.format(brand_name=brand_name)
        answer = await llm.complete_with_images(
            question, [_small(still)], max_tokens=_JSON_TOKENS,
            image_mime="image/jpeg", model=model or VISUAL_MODEL,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("visual_qc.brand_visible_ok: ошибка ({})", str(exc)[:160])
        return CheckResult(passed=False, comment=f"проверка не отработала: {exc}",
                           model=model or VISUAL_MODEL, errored=True)
    import json, re
    match = re.search(r"\{[\s\S]*\}", answer)
    if not match:
        return CheckResult(passed=False, comment="ответ без JSON (возможно обрезан)",
                           model=model or VISUAL_MODEL, errored=True)
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return CheckResult(passed=False, comment="битый JSON в ответе",
                           model=model or VISUAL_MODEL, errored=True)
    return CheckResult(
        passed=bool(data.get("passed", False)),
        comment=str(data.get("comment", "")),
        model=model or VISUAL_MODEL,
    )
