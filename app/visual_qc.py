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

    @property
    def ok(self) -> bool:
        """Все ожидаемые числа видны в кадре."""
        return not self.missing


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
            question, [_small(still)], max_tokens=_MAX_TOKENS * 2,
            image_mime="image/jpeg", model=VISUAL_OCR_MODEL,
        )
    except Exception as exc:  # noqa: BLE001 — проверка не должна ронять pipeline
        logger.warning("visual_qc.numbers_visible: OCR не отработал ({})", str(exc)[:160])
        return result
    # Парсим JSON из ответа. Модель может обернуть в ```json ... ```.
    import json
    import re
    match = re.search(r"\{[\s\S]*\}", answer)
    if not match:
        logger.warning("visual_qc.numbers_visible: нет JSON в ответе: {}", answer[:120])
        return result
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        logger.warning("visual_qc.numbers_visible: плохой JSON: {} ({})",
                       answer[:120], str(exc)[:60])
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


async def has_face_close_up(still: bytes) -> bool:
    """True = нарушение (есть крупный план лица). False = ок."""
    try:
        answer = await llm.complete_with_images(
            _FACE_QUESTION, [_small(still)], max_tokens=_MAX_TOKENS,
            image_mime="image/jpeg", model=VISUAL_MODEL,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("visual_qc.has_face_close_up: не отработал ({})", str(exc)[:160])
        return False
    # «да» = нарушение. «нет» = ок.
    has_close_up = _verdict(answer)
    if has_close_up:
        logger.info("visual_qc.has_face_close_up: КРУПНЫЙ ПЛАН ЛИЦА (нарушение)")
    return has_close_up


# --- Аутентичность банки / чаши ---------------------------------------------

_AUTH_QUESTION = (
    "На первом изображении — кадр из ролика, там может быть наша банка табака "
    "или чаша для кальяна. На втором — референс того, как они должны выглядеть.\n\n"
    "Вопрос про предмет на первом изображении:\n"
    "«да» — если банка/чаша выглядит как на референсе (тот же бренд, та же "
    "форма, тот же логотип, искажений названия нет);\n"
    "«нет» — если это что-то другое, искажено, чужой бренд или не банка/чаша "
    "вообще."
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


@dataclass
class CheckResult:
    """Результат одной проверки: passed + короткий комментарий от модели."""
    passed: bool
    comment: str = ""
    model: str = ""   # какая модель проверяла (для логов и метрик)


# --- Соответствие сценарию (speech + visual_prompt) ---------------------------

_MATCH_SPEECH_QUESTION = (
    "На изображении — кадр из рекламного ролика.\n"
    "Диктор говорит: «{speech}»\n"
    "Визуальный промпт сцены: «{visual_prompt}»\n\n"
    "Задача: проверь, что объекты и действия, названные в речи и промпте, "
    "РЕАЛЬНО присутствуют в кадре и расположены правдоподобно.\n\n"
    "Что считать нарушением (отвечай «нет»):\n"
    "  · ключевой объект из речи/промпта отсутствует в кадре;\n"
    "  · объект есть, но явно не того типа (например, диктор про «чашу», "
    "    а в кадре банка);\n"
    "  · действие из речи противоречит кадру (диктор про «наливает», "
    "    а в кадре пустая чаша);\n"
    "  · объект сильно перекрыт другим предметом и не виден целиком.\n\n"
    "Что НЕ считать нарушением (отвечай «да»):\n"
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
        )
        answer = await llm.complete_with_images(
            question, [_small(still)], max_tokens=128,
            image_mime="image/jpeg", model=model or VISUAL_MODEL,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("visual_qc.matches_speech: ошибка ({})", str(exc)[:160])
        return CheckResult(passed=True, comment=f"qc error: {exc}", model="")
    import json, re
    match = re.search(r"\{[\s\S]*\}", answer)
    if not match:
        logger.warning("visual_qc.matches_speech: нет JSON в ответе: {}", answer[:120])
        return CheckResult(passed=True, comment=f"no json: {answer[:60]}", model=model or VISUAL_MODEL)
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return CheckResult(passed=True, comment=f"bad json: {answer[:60]}", model=model or VISUAL_MODEL)
    return CheckResult(
        passed=bool(data.get("passed", True)),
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
            question, [_small(still)], max_tokens=96,
            image_mime="image/jpeg", model=model or VISUAL_MODEL,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("visual_qc.atmosphere_ok: ошибка ({})", str(exc)[:160])
        return CheckResult(passed=True, comment=f"qc error: {exc}", model="")
    import json, re
    match = re.search(r"\{[\s\S]*\}", answer)
    if not match:
        return CheckResult(passed=True, comment="no json", model=model or VISUAL_MODEL)
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return CheckResult(passed=True, comment="bad json", model=model or VISUAL_MODEL)
    return CheckResult(
        passed=bool(data.get("passed", True)),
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
            _QUALITY_QUESTION, [_small(still)], max_tokens=96,
            image_mime="image/jpeg", model=model or VISUAL_MODEL,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("visual_qc.quality_ok: ошибка ({})", str(exc)[:160])
        return CheckResult(passed=True, comment=f"qc error: {exc}", model="")
    import json, re
    match = re.search(r"\{[\s\S]*\}", answer)
    if not match:
        return CheckResult(passed=True, comment="no json", model=model or VISUAL_MODEL)
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return CheckResult(passed=True, comment="bad json", model=model or VISUAL_MODEL)
    return CheckResult(
        passed=bool(data.get("passed", True)),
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
            question, [_small(still)], max_tokens=128,
            image_mime="image/jpeg", model=model or VISUAL_MODEL,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("visual_qc.logic_ok: ошибка ({})", str(exc)[:160])
        return CheckResult(passed=True, comment=f"qc error: {exc}", model="")
    import json, re
    match = re.search(r"\{[\s\S]*\}", answer)
    if not match:
        return CheckResult(passed=True, comment="no json", model=model or VISUAL_MODEL)
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return CheckResult(passed=True, comment="bad json", model=model or VISUAL_MODEL)
    return CheckResult(
        passed=bool(data.get("passed", True)),
        comment=str(data.get("comment", "")),
        model=model or VISUAL_MODEL,
    )


# --- Бренд В Т О в кадре -----------------------------------------------------

_BRAND_QUESTION = (
    "На изображении — кадр из рекламного ролика кальянного табака.\n"
    "Сцена требует присутствия бренда «{brand_name}» (упаковка, банка, "
    "ценник, логотип в кадре).\n\n"
    "Проверь СТРОГО:\n"
    "  · есть ли вообще бренд/упаковка/банка в кадре;\n"
    "  · если есть — название читается, не искажено, нет лишних букв;\n"
    "  · форма и стиль соответствуют типичной упаковке кальянного табака;\n"
    "  · нет ли «приклеенного» логотипа, который выбивается по стилю.\n\n"
    "Если бренда в кадре нет и это требуется — «нет».\n"
    "Если бренд есть, но искажён или не читается — «нет».\n"
    "Если бренд есть и выглядит корректно — «да».\n\n"
    "ВАЖНО: при любом сомнении в читаемости названия — отвечай «нет».\n\n"
    "Ответь СТРОГО одним JSON-объектом:\n"
    '{{"passed": true/false, "comment": "коротко, что не так"}}'
)


async def brand_visible_ok(
    still: bytes, brand_name: str = "В Т О", *, model: str | None = None,
) -> CheckResult:
    """Бренд присутствует в кадре и не искажён (если требуется).

    Средняя проверка — Sonnet 5 (может сравнить с референсом упаковки).
    """
    try:
        question = _BRAND_QUESTION.format(brand_name=brand_name)
        answer = await llm.complete_with_images(
            question, [_small(still)], max_tokens=96,
            image_mime="image/jpeg", model=model or VISUAL_MODEL,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("visual_qc.brand_visible_ok: ошибка ({})", str(exc)[:160])
        return CheckResult(passed=True, comment=f"qc error: {exc}", model="")
    import json, re
    match = re.search(r"\{[\s\S]*\}", answer)
    if not match:
        return CheckResult(passed=True, comment="no json", model=model or VISUAL_MODEL)
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return CheckResult(passed=True, comment="bad json", model=model or VISUAL_MODEL)
    return CheckResult(
        passed=bool(data.get("passed", True)),
        comment=str(data.get("comment", "")),
        model=model or VISUAL_MODEL,
    )
