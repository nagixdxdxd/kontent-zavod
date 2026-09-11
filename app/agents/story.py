"""Агент-режиссёр формата «история»: задача → закадровый текст + кадры под него.

Отличается от сториборда обычного пайплайна тем, что в кадре никто не говорит:
план описывается как самостоятельная картинка с одним физическим действием, а
речь идёт поверх. Поэтому текст и картинка планируются вместе, одним проходом —
иначе кадр перестаёт попадать в смысловой блок.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from loguru import logger

from app.agents._utils import load_prompt, parse_llm_json
from app.agents.context import build_for_brief
from app.agents.llm import complete
from app.config import settings
from app.refs import notes_block

_PROMPT = load_prompt("story")


@dataclass(slots=True)
class Shot:
    idx: int
    text: str            # закадровый текст этого плана, по-русски
    image: str           # промт кадра, по-английски
    motion: str          # промт оживления, по-английски
    product: bool = False  # в кадре настоящая продукция → подкладываем фото-референсы


# ---- Цифры сценария -------------------------------------------------------
# Урок «Этапы продаж» (задача 57, 10.09): сценарист придумал «три банки на
# линейку, двадцать семь позиций» и «тысячу триста двадцать четыре рубля
# прибыли с банки», а в ролике 56 прозвучали «четырнадцать линеек» при девяти.
# Запрет выдумывать цифры в его задании есть, он о нём забывает. Поэтому каждое
# число текста, словами и в любом падеже, сверяем с материалами и заданием.

def _forms(value: int, *words: str) -> dict[str, int]:
    return {w: value for w in words}


_WORDS: dict[str, int] = {
    **_forms(1, "один", "одна", "одно", "одного", "одной", "одному", "одним", "одном",
             "одну", "одни", "одних"),
    **_forms(2, "два", "две", "двух", "двум", "двумя"),
    **_forms(3, "три", "трёх", "трём", "тремя"),
    **_forms(4, "четыре", "четырёх", "четырём", "четырьмя"),
    **_forms(5, "пять", "пяти", "пятью"),
    **_forms(6, "шесть", "шести", "шестью"),
    **_forms(7, "семь", "семи"),
    **_forms(8, "восемь", "восьми", "восемью", "восьмью"),
    **_forms(9, "девять", "девяти", "девятью"),
    **_forms(10, "десять", "десяти", "десятью"),
    **_forms(40, "сорок", "сорока"),
    **_forms(90, "девяносто", "девяноста"),
    **_forms(100, "сто", "ста"),
    **_forms(200, "двести", "двухсот", "двумстам", "двухстах"),
}
for _value, _stem in ((11, "одиннадцат"), (12, "двенадцат"), (13, "тринадцат"),
                      (14, "четырнадцат"), (15, "пятнадцат"), (16, "шестнадцат"),
                      (17, "семнадцат"), (18, "восемнадцат"), (19, "девятнадцат"),
                      (20, "двадцат"), (30, "тридцат")):
    _WORDS.update(_forms(_value, _stem + "ь", _stem + "и", _stem + "ью"))
for _value, *_words in ((50, "пятьдесят", "пятидесяти"), (60, "шестьдесят", "шестидесяти"),
                        (70, "семьдесят", "семидесяти"), (80, "восемьдесят", "восьмидесяти"),
                        (300, "триста", "трёхсот"), (400, "четыреста", "четырёхсот"),
                        (500, "пятьсот", "пятисот"), (600, "шестьсот", "шестисот"),
                        (700, "семьсот", "семисот"), (800, "восемьсот", "восьмисот"),
                        (900, "девятьсот", "девятисот")):
    _WORDS.update(_forms(_value, *_words))
# Сравниваем без «ё»: сценарист пишет то «трёх», то «трех».
_NUMBER_WORDS = {k.replace("ё", "е"): v for k, v in _WORDS.items()}
_SCALES = {**_forms(1000, "тысяча", "тысячи", "тысяч", "тысячу", "тысячей", "тысяче",
                    "тысячам", "тысячами", "тысячах"),
           **_forms(1_000_000, "миллион", "миллиона", "миллионов", "миллионе")}
_TOKEN = re.compile(r"\d+(?:[   ]\d{3})*(?:[.,]\d+)?|[а-я]+|[-–—]")
# До десяти — «две-три чаши», «одна банка»: такие числа звучат не как факт.
_SMALL = frozenset(range(11))


def spoken_numbers(text: str) -> list[int]:
    """Все числа текста — и цифрами, и словами в любом падеже."""
    out: list[int] = []
    total = chunk = 0
    seen = False

    def flush() -> None:
        nonlocal total, chunk, seen
        if seen:
            out.append(total + chunk)
        total = chunk = 0
        seen = False

    for tok in _TOKEN.findall(text.lower().replace("́", "").replace("ё", "е")):
        if tok[0].isdigit():
            flush()
            out.append(int(float(re.sub(r"[   ]", "", tok).replace(",", "."))))
        elif tok in _NUMBER_WORDS:
            chunk += _NUMBER_WORDS[tok]
            seen = True
        elif tok in _SCALES:
            total += (chunk or 1) * _SCALES[tok]
            chunk = 0
            seen = True
        else:
            flush()
    flush()
    return out


def allowed_numbers(*sources: str) -> set[int]:
    """Числа, которые можно называть: из материалов и задания, плюс мелкие."""
    got = set(_SMALL)
    for src in sources:
        for n in spoken_numbers(src):
            got.add(n)
            if n >= 1000 and n % 1000 == 0:
                got.add(n // 1000)   # «31 000 ₽ за килограмм» → «31 рубль за грамм»
    return got


def unsupported(shots: list[Shot], allowed: set[int]) -> dict[int, list[int]]:
    """Номер плана → числа, которых нет в материалах."""
    bad: dict[int, list[int]] = {}
    for s in shots:
        miss = sorted({n for n in spoken_numbers(s.text) if n not in allowed})
        if miss:
            bad[s.idx] = miss
    return bad


_FIX_NUMBERS = """Ты правишь закадровый текст учебного ролика WTO. В перечисленных планах
звучат числа, которых НЕТ в материалах, — сценарист их выдумал.

Материалы — единственный источник цифр:

{context}

Перепиши ТОЛЬКО тексты этих планов: замени выдуманное число точным числом из
материалов, а если такого нет — убери утверждение с числом, сохранив смысл и
примерную длину. Числа пиши словами. Больше ничего не меняй.

Планы:
{plans}

Ответ — только JSON-массив: [{{"idx": номер, "text": "новый текст плана"}}]"""


async def _fix_numbers(shots: list[Shot], context: str, allowed: set[int]) -> list[Shot]:
    bad = unsupported(shots, allowed)
    if not bad:
        return shots
    logger.warning("make_story: числа не из материалов — {}", bad)
    plans = "\n".join(f"{i}: {shots[i].text}  [нет в материалах: "
                      f"{', '.join(map(str, nums))}]" for i, nums in bad.items())
    try:
        data = parse_llm_json(await complete(
            _FIX_NUMBERS.format(context=context, plans=plans), max_tokens=4000,
            model=settings.scriptwriter_model or None))
    except Exception as exc:  # noqa: BLE001 — не вышло поправить, предупредим автора
        logger.warning("make_story: числа не поправились — {}", str(exc)[:160])
        return shots
    fixed = list(shots)
    for item in data if isinstance(data, list) else []:
        try:
            i, text = int(item["idx"]), str(item["text"]).strip()
        except (KeyError, TypeError, ValueError):
            continue
        if i in bad and text:
            s = fixed[i]
            fixed[i] = Shot(idx=s.idx, text=text, image=s.image, motion=s.motion,
                            product=s.product)
    left = unsupported(fixed, allowed)
    if left:
        logger.warning("make_story: после правки числа всё ещё не из материалов — {}", left)
    return fixed


# ---- Длина плана ----------------------------------------------------------
# Правило «10–22 слова на план» сценарист нарушает: в задаче 57 — по 25–35
# слов, диктор читал их дольше десяти секунд, и почти каждый план показывали
# дважды одним кадром (21 план → 42 клипа, 4:41 и ~800 кредитов). Делим такие
# планы на два по границе предложения, и второму достаётся свой кадр.
# 18, а не 22: диктор Леонид (с 10.09) читает медленнее прежнего, и в уроке 59
# 20–22 слова заняли почти десять секунд — 14 планов из 29 шли повтором кадра.
MAX_WORDS = 18

_SPLIT = """Ты режиссёр учебных роликов WTO. Эти планы слишком длинные: диктор читает
их дольше десяти секунд, а один кадр столько не держится.

Раздели КАЖДЫЙ план на два по границе предложения (если предложение одно — по
запятой), чтобы в каждой части было не больше {max_words} слов. Текст не меняй
ни на букву, только раздели.

Первой части оставь её кадр и движение. Второй придумай НОВЫЙ кадр в том же
лаунже: другой предмет или другая крупность, по-английски и тем же стилем, что
у первого. Мастер, если он в кадре, занят делом руками и молчит. Ни дыма, ни
других людей, ни денег, ни надписей.

Планы:
{plans}

Ответ — только JSON-массив:
[{{"idx": номер, "first_text": "первая часть", "second": {{"text": "вторая часть",
"image": "...", "motion": "...", "product": true}}}}]"""


def _word_count(text: str) -> int:
    return len(re.findall(r"\w+", text))


def _letters(text: str) -> str:
    return re.sub(r"[^а-яёa-z0-9]", "", text.lower())


async def _split_long(shots: list[Shot]) -> list[Shot]:
    long = [s for s in shots if _word_count(s.text) > MAX_WORDS]
    if not long:
        return shots
    plans = "\n\n".join(f"{s.idx}: ТЕКСТ: {s.text}\nКАДР: {s.image}\nДВИЖЕНИЕ: {s.motion}\n"
                        f"ТОВАР: {'да' if s.product else 'нет'}" for s in long)
    try:
        data = parse_llm_json(await complete(
            _SPLIT.format(plans=plans, max_words=MAX_WORDS), max_tokens=12000,
            model=settings.scriptwriter_model or None))
    except Exception as exc:  # noqa: BLE001 — оставляем как есть, сборка разрежет сама
        logger.warning("make_story: длинные планы не разделились — {}", str(exc)[:160])
        return shots
    halves: dict[int, tuple[Shot, Shot]] = {}
    for item in data if isinstance(data, list) else []:
        try:
            i = int(item["idx"])
            first = str(item["first_text"]).strip()
            sec = item["second"]
            second = Shot(idx=0, text=str(sec["text"]).strip(), image=str(sec["image"]).strip(),
                          motion=str(sec.get("motion") or "").strip()
                          or "Slow push-in, one continuous take.",
                          product=bool(sec.get("product")))
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if not 0 <= i < len(shots) or not first or not second.text or not second.image:
            continue
        src = shots[i]
        if _letters(first + second.text) != _letters(src.text):
            logger.warning("make_story: план {} при делении изменил текст — оставляю целым", i)
            continue
        halves[i] = (Shot(idx=0, text=first, image=src.image, motion=src.motion,
                          product=src.product), second)
    out: list[Shot] = []
    for s in shots:
        out.extend(halves.get(s.idx, (s,)))
    logger.info("make_story: разделил длинные планы — {} из {}", len(halves), len(long))
    return [Shot(idx=n, text=s.text, image=s.image, motion=s.motion, product=s.product)
            for n, s in enumerate(out)]


# ---- Грамматика ---------------------------------------------------------------
# Задача 58 (11.09): сценарист развернул «ЛПР» в «лица, принимающего решение» и
# вставил эту форму во все фразы — «если лица, принимающего решение, говорит».
# Озвучка прочитала бы это вслух. Корректор правит только падежи и согласование.
_PROOFREAD = """Ты корректор закадрового текста учебного ролика WTO. Исправь в планах
ТОЛЬКО грамматику: падежи, согласование, род и число. Смысл, слова, их порядок и
числа не меняй. Частая ошибка — одна и та же форма вставлена во все фразы:
«если лица, принимающего решение, говорит» вместо «если лицо, принимающее
решение, говорит».

Планы:
{plans}

Верни только планы, где что-то исправил: JSON-массив
[{{"idx": номер, "text": "исправленный текст"}}]. Если ошибок нет — []."""


async def _proofread(shots: list[Shot]) -> list[Shot]:
    plans = "\n".join(f"{s.idx}: {s.text}" for s in shots)
    try:
        data = parse_llm_json(await complete(
            _PROOFREAD.format(plans=plans), max_tokens=6000,
            model=settings.scriptwriter_model or None))
    except Exception as exc:  # noqa: BLE001 — без корректора текст остаётся как был
        logger.warning("make_story: корректор не ответил — {}", str(exc)[:160])
        return shots
    fixed = list(shots)
    changed = 0
    for item in data if isinstance(data, list) else []:
        try:
            i, text = int(item["idx"]), str(item["text"]).strip()
        except (KeyError, TypeError, ValueError):
            continue
        if not 0 <= i < len(shots) or not text or text == shots[i].text:
            continue
        old = shots[i].text
        # Корректор не должен трогать числа и переписывать смысл.
        if spoken_numbers(text) != spoken_numbers(old):
            logger.warning("make_story: корректор тронул числа в плане {} — не беру", i)
            continue
        if not 0.8 <= len(text) / max(1, len(old)) <= 1.25:
            logger.warning("make_story: корректор переписал план {} — не беру", i)
            continue
        s = fixed[i]
        fixed[i] = Shot(idx=s.idx, text=text, image=s.image, motion=s.motion,
                        product=s.product)
        changed += 1
    if changed:
        logger.info("make_story: корректор поправил {} планов", changed)
    return fixed


# ---- Сколько банок в ролике ----------------------------------------------------
# Заказчик 11.09 по уроку 58: «очень много банок… давай уменьшим их количество
# и там показывать кальяны… чтоб не в каждом кадре была банка». Банка стояла в
# 26 планах из 33. Оставляем её примерно в каждом третьем плане и в последнем,
# остальным даём новый кадр с кальяном по тому же тексту.
_JAR_WORD = re.compile(r"\b(jars?|tins?)\b", re.IGNORECASE)

_NO_JAR = """Ты режиссёр учебных роликов WTO. В ролике слишком много кадров с банкой
табака: заказчик просит, чтобы банка была не в каждом кадре, а в остальных
показывали кальяны.

Для каждого плана ниже придумай НОВЫЙ кадр БЕЗ банки под тот же закадровый
текст: собранный кальян на низком столике лаунжа, мастер несёт собранный кальян
к столу, чаша с тонким слоем табака крупно, стеклянная колба, шланг с
мундштуком, щипцы, зал. Кальян всегда уже собран: тёмная керамическая чаша
стоит на самом верху тонкой металлической шахты, сбоку длинный шланг; чашу на
кальян в кадре не ставят. Мастер, если он в кадре, занят делом руками и молчит.
Ни дыма, ни других людей, ни денег, ни надписей. Кадр по-английски и тем же
стилем, что исходный; движение — одна-две фразы, в конце `one continuous take`.

Планы:
{plans}

Ответ — только JSON-массив: [{{"idx": номер, "image": "...", "motion": "..."}}]"""


def _has_jar(shot: Shot) -> bool:
    return shot.product or bool(_JAR_WORD.search(shot.image))


def _jar_slots(n: int) -> set[int]:
    """Где банке можно остаться: каждый третий план и последний."""
    return {i for i in range(n) if i % 3 == 2} | {n - 1}


async def _limit_jars(shots: list[Shot]) -> list[Shot]:
    slots = _jar_slots(len(shots))
    extra = [s for s in shots if _has_jar(s) and s.idx not in slots]
    if not extra:
        return shots
    plans = "\n\n".join(f"{s.idx}: ТЕКСТ: {s.text}\nИСХОДНЫЙ КАДР: {s.image}" for s in extra)
    try:
        data = parse_llm_json(await complete(
            _NO_JAR.format(plans=plans), max_tokens=12000,
            model=settings.scriptwriter_model or None))
    except Exception as exc:  # noqa: BLE001 — останутся банки, но ролик соберётся
        logger.warning("make_story: кадры без банки не придумались — {}", str(exc)[:160])
        return shots
    out = list(shots)
    done = 0
    wanted = {s.idx for s in extra}
    for item in data if isinstance(data, list) else []:
        try:
            i = int(item["idx"])
            image = str(item["image"]).strip()
            motion = str(item.get("motion") or "").strip() or "Slow push-in, one continuous take."
        except (KeyError, TypeError, ValueError):
            continue
        if i not in wanted or not image or _JAR_WORD.search(image):
            continue
        out[i] = Shot(idx=i, text=shots[i].text, image=image, motion=motion, product=False)
        done += 1
    logger.info("make_story: банка осталась в {} планах из {}, заменил кадров {}",
                sum(_has_jar(s) for s in out), len(out), done)
    return out


async def numbers_note(shots: list[Shot], brief: str) -> str:
    """Строка-предупреждение к сценарию на согласование, если числа не сошлись."""
    context = build_for_brief(brief) + await notes_block()
    bad = unsupported(shots, allowed_numbers(brief, context))
    if not bad:
        return ""
    listed = "; ".join(f"план {i + 1}: {', '.join(map(str, nums))}" for i, nums in bad.items())
    return f"\n\n⚠️ Этих чисел нет в материалах — проверьте перед «Снимаем»: {listed}"


_SCRIPT_ATTEMPTS = 3


async def make_story(
    brief: str, *, min_shots: int = 6, max_shots: int = 12, note: str | None = None
) -> list[Shot]:
    """`note` — замечания автора к прошлому варианту: он их и правит."""
    if note:
        brief = f"{brief.strip()}\n\nЗАМЕЧАНИЯ К ПРОШЛОМУ ВАРИАНТУ, учти их: {note.strip()}"
    context = build_for_brief(brief) + await notes_block()
    prompt = _PROMPT.format(
        brief=brief.strip(),
        product_context=context,
        min_shots=min_shots,
        max_shots=max_shots,
    )
    # 12.09 задача 62 упала на ответе в 630 знаков, оборванном посреди JSON:
    # разовый сбой провайдера. Сценарий ещё бесплатный — просим заново.
    for attempt in range(1, _SCRIPT_ATTEMPTS + 1):
        raw = await complete(prompt, max_tokens=16000,
                             model=settings.scriptwriter_model or None)
        try:
            data = parse_llm_json(raw)
        except ValueError as exc:
            if attempt == _SCRIPT_ATTEMPTS:
                raise
            logger.warning("make_story: ответ сценариста не разобрался (попытка {}/{}): {}",
                           attempt, _SCRIPT_ATTEMPTS, str(exc)[:160])
            continue
        if isinstance(data, list):
            break
        if attempt == _SCRIPT_ATTEMPTS:
            raise ValueError(f"режиссёр вернул не список планов: {raw[:200]}")

    shots: list[Shot] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        image = str(item.get("image") or "").strip()
        if not text or not image:
            continue
        shots.append(
            Shot(
                idx=len(shots),
                text=text,
                image=image,
                motion=str(item.get("motion") or "").strip()
                or "Small natural movement in the frame, slow push-in, one continuous take.",
                product=bool(item.get("product")),
            )
        )
    if not shots:
        raise ValueError(f"режиссёр не дал ни одного пригодного плана: {raw[:200]}")

    shots = shots[:max_shots]
    shots = await _proofread(shots)
    shots = await _fix_numbers(shots, context, allowed_numbers(brief, context))
    shots = await _split_long(shots)
    shots = await _limit_jars(shots)
    logger.info(
        "make_story: {} планов, закадровый текст {} знаков",
        len(shots), sum(len(s.text) for s in shots),
    )
    return shots
