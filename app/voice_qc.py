"""Проверка готовой озвучки: ловит повторы и обрывы БЕЗ участия человека.

Заказчик сказал прямо: слушать ролик, отмечать таймкоды и отправлять на
переделку — «нецелесообразно». Значит дефекты должен находить сам завод.

Почему проверка идёт по ЗВУКУ, а не по расшифровке: расшифровка «понимает»
текст и склеивает повтор. На ролике задачи 14 слово «дорого» прозвучало дважды
подряд — заказчик услышал это на 50-й и 51-й секунде, а обе модели расшифровки
показали одно слово. По звуку же два участка совпадают на 0.90.

Синтез недетерминирован: повтор — это случайный сбой, и повторный запрос того
же текста обычно его не воспроизводит. Поэтому находка = повод переснять
дорожку, а не чинить её фильтрами.
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass, field

from loguru import logger

SR = 16000
_WIN = int(0.025 * SR)
_HOP = int(0.010 * SR)
# Окно сравнения: примерно длина короткого слова.
_SPAN = 35          # кадров по 10 мс = 0.35 с
# Пороги подобраны на известном примере: заказчик услышал повтор «дорого» на
# 50-й и 51-й секунде ролика задачи 14. У него схожесть 0.895 и 84% тишины
# между двумя произнесениями — модель делает паузу и говорит слово заново.
# У ложных срабатываний схожесть не выше 0.856, а тишины максимум 68%: два
# условия вместе разделяют их с запасом.
_SIMILAR = 0.87
_MIN_SILENCE = 0.75  # доля тишины между повторами
_MAX_LAG = 150       # 1.5 с — дальше это уже не повтор, а другое место фразы


@dataclass
class Report:
    repeats: list[tuple[float, float, float]] = field(default_factory=list)
    breaks: list[float] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.repeats and not self.breaks

    def human(self) -> str:
        if self.ok:
            return "озвучка чистая"
        parts = []
        if self.repeats:
            parts.append("повторы: " + ", ".join(
                f"{a:.1f}с≈{b:.1f}с" for a, b, _ in self.repeats[:4]))
        if self.breaks:
            parts.append("обрывы: " + ", ".join(f"{t:.1f}с" for t in self.breaks[:4]))
        return "; ".join(parts)


def _pcm(path: str) -> list:
    import numpy as np

    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(SR),
         "-f", "s16le", "-"], capture_output=True).stdout
    return np.frombuffer(raw, dtype="<i2").astype("float32") / 32768


def unheard_speech(path: str, words: list[tuple[float, float, str]],
                   *, min_len: float = 0.35) -> list[tuple[float, float]]:
    """Куски, где ЗВУЧИТ речь, а расшифровка слов не даёт.

    Это самый надёжный признак запинки. Расшифровка «понимает» текст и
    выбрасывает лишнее: когда синтез повторил «дорого», обе модели показали
    одно слово, зато между 49.7 и 50.8 секунды у них не оказалось НИ ОДНОГО
    слова — при том что там громко звучит речь.

    Заодно это отличает сбой синтеза от повтора В ТЕКСТЕ: на «Либо… Либо…»
    слова есть у обоих, и место чистое.
    """
    import numpy as np

    x = _pcm(path)
    if len(x) < SR or not words:
        return []
    frames = np.stack([x[i:i + _WIN] * np.hanning(_WIN)
                       for i in range(0, len(x) - _WIN, _HOP)])
    energy = (frames ** 2).mean(axis=1)
    loud = energy > energy.max() * 0.02

    covered = np.zeros(len(loud), dtype=bool)
    for start, end, _ in words:
        covered[int(start * 100):int(end * 100) + 1] = True

    # Считаем ДОЛЮ громких кадров в скользящем окне, а не непрерывную цепочку:
    # между звуками внутри слова есть микропаузы, и цепочка на них рвётся —
    # из-за этого настоящая запинка на 49.8–50.3 сначала не находилась.
    span = int(min_len * 100)
    hits = []
    for k in range(0, len(loud) - span, 5):
        window_loud = loud[k:k + span].mean()
        window_free = 1.0 - covered[k:k + span].mean()
        if window_loud >= 0.55 and window_free >= 0.9:
            hits.append(k)
    holes: list[tuple[float, float]] = []
    for k in hits:
        if holes and k * 0.01 - holes[-1][1] <= min_len:
            holes[-1] = (holes[-1][0], (k + span) * 0.01)
        else:
            holes.append((k * 0.01, (k + span) * 0.01))
    # Числа расшифровка пишет цифрами и отводит им долю реального звучания:
    # «двести сорок восемь» на 1.6 с у неё «248» на 0.6 с. Остаток выглядит
    # как речь без слов, и три чистых дубля подряд шли в брак (урок 09.09,
    # все три дубля «запинались» ровно на расчёте прибыли). Дыра рядом с
    # числом — не запинка.
    numeric = [(s, e) for s, e, w in words if any(ch.isdigit() for ch in w)]
    holes = [h for h in holes
             if not any(h[0] - 1.2 <= e and s <= h[1] + 1.2 for s, e in numeric)]

    # Запинка бывает МЕЖДУ словами. Незакрытый хвост — не запинка, а сбой
    # выравнивания: на числах, произнесённых словами, WhisperX схлопывает
    # тайминги. Замер 26.09 на кадре 6: файл длится 11.0 с, последнее слово
    # «выручки» кончается на 6.51, «4400» отведено 0.26 с вместо полутора
    # секунд, которые звучит «четыре тысячи четыреста». Дыра 7.05–10.55
    # объявлялась браком на всех четырёх дублях, хотя хвост расшифровывается
    # как «до 6600 рублей выручки» — то есть звук верный. Прежней поправки на
    # соседство с числом (±1.2 с) не хватало: сдвиг больше трёх секунд.
    # Мусор после последнего слова ловится не здесь, а `extra_words`: если
    # синтез что-то доболтал, расшифровка покажет лишние слова.
    first, last = words[0][0], words[-1][1]
    return [h for h in holes if h[1] > first and h[0] < last]


def check(path: str) -> Report:
    """Ищет в дорожке повторы слов и обрывы посреди речи."""
    import numpy as np

    x = _pcm(path)
    if len(x) < SR:
        return Report()

    idx = range(0, len(x) - _WIN, _HOP)
    frames = np.stack([x[i:i + _WIN] * np.hanning(_WIN) for i in idx])
    energy = (frames ** 2).mean(axis=1)
    loud = energy > energy.max() * 0.02

    spec = np.log1p(np.abs(np.fft.rfft(frames, axis=1))[:, :80])
    spec /= np.linalg.norm(spec, axis=1, keepdims=True) + 1e-9

    report = Report()
    seen: set[int] = set()
    for i in range(0, len(spec) - _SPAN, 3):
        if not loud[i:i + _SPAN].mean() > 0.6 or i in seen:
            continue
        for j in range(i + _SPAN, min(i + _MAX_LAG, len(spec) - _SPAN), 3):
            if not loud[j:j + _SPAN].mean() > 0.6:
                continue
            sim = float((spec[i:i + _SPAN] * spec[j:j + _SPAN]).sum() / _SPAN)
            between = ~loud[i + _SPAN:j]
            quiet = float(between.mean()) if between.size else 0.0
            if sim >= _SIMILAR and quiet >= _MIN_SILENCE:
                report.repeats.append((i * 0.01, j * 0.01, sim))
                seen.update(range(i, j + _SPAN))
                break

    # Обрыв — это тишина, начавшаяся СРАЗУ после громкого места: живая речь
    # затухает плавно, а обрубленное слово падает в ноль за один-два кадра.
    for k in range(2, len(loud) - 8):
        if loud[k - 1] and not loud[k] and not loud[k:k + 8].any():
            fall = energy[k - 2] / (energy[k] + 1e-9)
            if fall > 400:
                report.breaks.append(k * 0.01)

    if not report.ok:
        logger.info("voice_qc: {}", report.human())
    return report


# ---- Совпадение расшифровки с текстом ---------------------------------------
# Заказчик 08.09: реплика «При такой цене за килограмм она точно выше» звучала
# «как будто залагало» — синтез (v3) вставил лишний слог, расшифровка услышала
# «за килограмма есть она». Звуковые проверки этого не ловят: ни повтора, ни
# обрыва нет. Ловим по смыслу: слово, которого в тексте не было, — брак дубля.
import difflib
import re

_NUMERAL = re.compile(
    r"^(нол[ьяю]|один|одн[аоуюыи]\w*|дв[аеу]х?|дво[ех]|тр[ёи]\w*|четыр\w*|пят[ьи]\w*|"
    r"шест[ьи]\w*|сем[ьи]\w*|восем\w*|восьм\w*|девят\w*|десят\w*|одиннадцат\w*|"
    r"двенадцат\w*|тринадцат\w*|четырнадцат\w*|пятнадцат\w*|шестнадцат\w*|"
    r"семнадцат\w*|восемнадцат\w*|девятнадцат\w*|двадцат\w*|тридцат\w*|сорок\w*|"
    r"девяност\w*|ст[оа]|двест\w*|двухсот|трист\w*|трёхсот|четырест\w*|четырёхсот|"
    r"тыс\w*|целых|десятых|сотых|миллион\w*)$"
)
_PERCENT = re.compile(r"^процент\w*$")
_BRAND = re.compile(r"в[эе]\W?т[эе]\W?о\b|\bвто\b|\b[vw]\.?t\.?o\b", re.IGNORECASE)


def _tokens(text: str) -> list[str]:
    # «ё» расшифровка пишет как «е»: без этого «закроешь её» против «ее» давало
    # похожесть 0.5, и три чистых дубля подряд шли в брак (задача 57, 10.09).
    text = _BRAND.sub(" вто ", text.lower().replace("\u0301", "").replace("ё", "е"))
    words = re.findall(r"[а-яa-z0-9]+", text)
    # Числа расшифровка пишет цифрами, а текст — словами; сравнивать их нельзя,
    # поэтому и те и другие выбрасываем. «Процент» — туда же: WhisperX ставит
    # вместо слова знак «%», а whisper-1 в пословном выводе теряет и знак
    # («десяти, пятнадцати проце́нтов» → «10 15  самой»). Из-за этого
    # «процентов» всегда выглядело потерянным словом, и кадр 7 ролика не мог
    # стать чистым ни на одном дубле из четырёх (замер 26.09). Значения самих
    # чисел сверяет `numbers`, у неё свой разбор.
    return [w for w in words
            if not w.isdigit() and not _NUMERAL.match(w) and not _PERCENT.match(w)]


# Числительные — по значению, а не по написанию. Расшифровка пишет числа
# цифрами, текст словами, и падежи у них разные («десяти» против «10»), так
# что сравнивать строки бесполезно: `_tokens` их поэтому и выбрасывал. Но
# ролик — про цены, и число это самое важное, что в нём звучит. Замер 25.09:
# синтез прочитал «во́семь грамм» как «во семь», расшифровка дала «во 7», и ни
# одна текстовая проверка этого не увидела — дубль с неверной цифрой ушёл в
# ролик. Здесь числительные собираются в числа и сверяются как числа.
_NUM_STEMS: dict[str, int] = {
    "нол": 0, "один": 1, "одн": 1, "два": 2, "две": 2, "двух": 2, "дво": 2,
    "три": 3, "трех": 3, "трем": 3, "четыр": 4, "пят": 5, "шест": 6,
    "сем": 7, "восем": 8, "восьм": 8, "девят": 9, "десят": 10,
    "одиннадцат": 11, "двенадцат": 12, "тринадцат": 13, "четырнадцат": 14,
    "пятнадцат": 15, "шестнадцат": 16, "семнадцат": 17, "восемнадцат": 18,
    "девятнадцат": 19, "двадцат": 20, "тридцат": 30, "сорок": 40,
    "пятьдесят": 50, "пятидесят": 50, "шестьдесят": 60, "шестидесят": 60,
    "семьдесят": 70, "семидесят": 70, "восемьдесят": 80, "восьмидесят": 80,
    "девяност": 90, "сто": 100, "ста": 100, "двест": 200, "двухсот": 200,
    "трист": 300, "трехсот": 300, "четырест": 400, "четырехсот": 400,
    "пятьсот": 500, "пятисот": 500, "шестьсот": 600, "шестисот": 600,
    "семьсот": 700, "семисот": 700, "восемьсот": 800, "восьмисот": 800,
    "девятьсот": 900, "девятисот": 900, "тысяч": 1000, "миллион": 1_000_000,
    # Расшифровка сокращает разряд: «81 тыс», «244 тыс.». Основа короче
    # «тысяч», а _NUM_ORDER идёт от длинных к коротким — «тысячу» по-
    # прежнему ловится на «тысяч».
    "тыс": 1000,
}
# Длинные основы проверяем первыми: «восемьдесят» иначе поймается на «восем».
_NUM_ORDER: tuple[str, ...] = tuple(sorted(_NUM_STEMS, key=len, reverse=True))


def _stem_value(word: str) -> int | None:
    for stem in _NUM_ORDER:
        if word.startswith(stem):
            return _NUM_STEMS[stem]
    return None


_MARKUP = re.compile(r"<[^>]*>")


def numbers(text: str) -> list[int]:
    """Числа, которые прозвучат в тексте: и словами, и цифрами.

    Числительное опознаёт `_NUMERAL`, а не голая основа: иначе «стоят» ловится
    на «сто» и цена 299 превращается в 399. Знаки препинания разрывают число —
    без этого «десяти, пятнадцати процентов» складывалось в 25. Разряды,
    разбитые пробелом, расшифровка пишет отдельными кусками, поэтому группа
    ровно из трёх цифр приклеивается к предыдущей — но только если та тоже
    была цифрами («81 600» → 81600, а «23 … стоит 299» → 23 и 299).
    """
    # Разметка — не речь. `bto_specialist` однажды вставлял в текст
    # `<break time="1.0s" />`, и отсюда в ожидаемые числа попадали 1 и 0:
    # сверка чисел не сходилась ни на одном дубле (полный прогон 29.09).
    # Сами теги из перебора убраны, но вычитывать числа из угловых скобок
    # нельзя в принципе — что бы туда ни попало.
    text = _MARKUP.sub(" ", text)
    text = text.lower().replace("\u0301", "").replace("ё", "е")
    # Разделитель разрядов, который расшифровка ставит не пробелом: «81,600»,
    # «81.600». Группы, разбитые пробелом, склеиваются ниже по `prev_digit`, а
    # запятая и точка обрывали число — на кадре 4 (прогон 30.09) из 81600
    # выходило [81, 600] и сверка объявляла подмену. Склеиваем только вплотную
    # («81,600») и только ровно три цифры после: «2,5 грамма» остаётся двумя
    # числами, а «Цена 299. 244 заведения» — точка там с пробелом — двумя.
    text = re.sub(r"(?<=\d)[.,](?=\d{3}\b)", "", text)
    out: list[int] = []
    current = 0
    started = False
    prev_digit = False
    # Разряд словом уже применён к числу цифрами и ждёт младшую часть:
    # «81 тыс. 600» → 81000, потом +600. Пунктуацию этот признак переживает,
    # слово — нет.
    scale_open = False

    def flush() -> None:
        nonlocal current, started
        if started:
            out.append(current)
        current, started = 0, False

    for token in re.findall(r"[а-я]+|\d+|[^\sа-я\d]+", text):
        if token.isdigit():
            n = int(token)
            if scale_open and out and n < 1000:
                # Младшая часть после разряда: «81 тыс. 600» → 81600.
                out[-1] += n
            elif prev_digit and out and len(token) == 3:
                # Разряды, разбитые пробелом: «81 600» → 81600.
                out[-1] = out[-1] * 1000 + n
            else:
                flush()
                out.append(n)
            prev_digit, scale_open = True, False
            continue
        if not token.isalnum():
            # Знак препинания число обрывает («десяти, пятнадцати процентов» —
            # это 10 и 15, а не 25), но разряд, который ждёт младшую часть, он
            # не отменяет: расшифровка пишет «81 тыс. 600» с точкой.
            flush()
            prev_digit = False
            continue
        was_digit = prev_digit
        prev_digit = False
        value = _stem_value(token) if _NUMERAL.match(token) else None
        if value is None:
            flush()
            scale_open = False
            continue
        # Разряд словом сразу после числа цифрами. Расшифровка пишет «244
        # тысячи» — цифры и слово, — и без умножения из одного числа выходило
        # два: 244 и 1000. Кадр 4 сценария v13 из-за этого не проходил ворота
        # ни одним дублем из пяти (полный прогон 30.09): текст обещал 244000,
        # проверка слышала [244, 1000] и объявляла подмену числа.
        if value >= 1000 and not started and was_digit and out:
            # Множителем бывает число меньше тысячи («244 тысячи» → 244000).
            # Если разряд уже внутри числа («81 600 тыс.» — так расшифровка
            # сократила «восемьдесят одну тысячу шестьсот»), слово ничего не
            # добавляет: пропускаем его, а не заводим отдельную 1000.
            if out[-1] < 1000:
                out[-1] *= value
                scale_open = True
            continue
        started = True
        scale_open = False
        if value >= 1000:
            current = (current or 1) * value
        else:
            current += value
    flush()
    return out


def off_script_words(expected: str, heard: list[tuple[float, float, str]]) -> list[str]:
    """Слова, которых в сценарии не было, — даже если они настоящие.

    Последняя дыра, которую не закрывает ничто другое. «с килогра́мма втро́е»
    синтез склеивает в «с килограммов трое», «сто́ят» читает как «стоит» —
    и все прежние проверки молчат: слова настоящие, грамматика правдоподобная,
    похожесть строк высокая, числа сходятся, а оба движка расшифровки СОГЛАСНЫ
    между собой. Замер 26.09: кадр 2 отдавал «стоит» на каждом дубле каждого
    прогона, кадр 5 — «килограммов трое», и ворота считали их чистыми.

    Правило простое: каждое знаменательное слово, которое слышно, должно
    стоять в сценарии. Оно строгое и ловит расхождения, безобидные для смысла
    тоже, — но в этом и суть: решать, переписать фразу или принять как есть,
    должен человек, а не пропускать молча.

    Короткие слова не судим — на них расшифровка шумит сама. Числа, «процент»
    и бренд уже отброшены `_tokens`.
    """
    want = set(_tokens(expected))
    flaws: list[str] = []
    for word in _tokens(" ".join(w for _, _, w in heard)):
        if len(word) < 4 or not _CYRILLIC.fullmatch(word):
            continue
        if word not in want and word not in flaws:
            flaws.append(word)
    return flaws


def asr_disagreement(first: list[tuple[float, float, str]],
                     second: list[tuple[float, float, str]]) -> list[str]:
    """Слова, о которых две расшифровки спорят.

    У каждого ASR своя языковая модель, и она достраивает правдоподобный текст
    из смазанного звука — то есть прячет ровно тот брак, который мы ищем.
    Замер 26.09 на кадре 2 (seed 42): WhisperX услышал «ВТО 8 грамм» и все
    текстовые проверки промолчали, а whisper-1 на том же файле — «ВТО во 7
    грамм»; на слух там действительно «во семь». Там, где два движка
    расходятся, звук смазан — и это признак дефекта, а не разницы моделей.

    Сигнал мягкий: движки штатно расходятся в окончаниях и мелочах, поэтому
    он годится, чтобы предпочесть один дубль другому, но не чтобы объявить
    брак сам по себе.
    """
    left = _tokens(" ".join(w for _, _, w in first))
    right = _tokens(" ".join(w for _, _, w in second))
    if not left or not right:
        return []
    out: list[str] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(
            None, left, right, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        out.append(f"{' '.join(left[i1:i2]) or '—'} / {' '.join(right[j1:j2]) or '—'}")
    return out


def wrong_numbers(expected: str, heard: list[tuple[float, float, str]]) -> list[str]:
    """Числа, которые прозвучали не так, как написано. Пустой список — сошлось."""
    want = numbers(expected)
    got = numbers(" ".join(w for _, _, w in heard))
    if not want or want == got:
        return []
    return [f"{want} → {got}"]


# Словарь языка для проверки «а это вообще слово?». Ключи лексикона держат
# «ё», а расшифровка пишет «е» — нормализуем один раз при первом обращении.
_RU_WORDS: frozenset[str] | None = None


def _ru_words() -> frozenset[str]:
    global _RU_WORDS
    if _RU_WORDS is None:
        from app.voice_lexicon import LEXICON
        _RU_WORDS = frozenset(k.replace("\u0451", "\u0435") for k in LEXICON)
    return _RU_WORDS


_CYRILLIC = re.compile(r"[а-я]+")


def garbled_words(expected: str, heard: list[tuple[float, float, str]]) -> list[str]:
    """Слова, которых в русском языке нет: синтез съел или подменил букву.

    Отличить «обчный» от «стоит» одной только похожестью строк нельзя — оба
    отличаются от ожидаемого на одну букву. Но «обчный» не слово, а «стоит»
    слово, и лексикон на 985 тысяч форм это знает. Поэтому брак здесь — только
    то, чего нет ни в тексте, ни в языке: замеры 24–25.09 дали «обчный»
    (вместо «обычный»), «воручки» (вместо «выручки»), «обочного» (вместо
    «обычного») — все три ElevenLabs съел на ровном месте.

    Слова из текста не проверяем: сценарий знает жаргон, которого нет в
    словаре. Короткие пропускаем — на них расшифровка сама шумит.
    """
    want = set(_tokens(expected))
    known = _ru_words()
    flaws: list[str] = []
    for word in _tokens(" ".join(w for _, _, w in heard)):
        if word in want or len(word) < 4 or not _CYRILLIC.fullmatch(word):
            continue
        if word not in known:
            flaws.append(word)
    return flaws


def extra_words(expected: str, heard: list[tuple[float, float, str]]) -> list[str]:
    """Слова, которых в тексте не было, но они прозвучали (и длинные пропуски).

    Похожая замена (окончание, ударение, «килограмма» вместо «килограмм») —
    не брак: так работает распознавание. Чужое слово посреди фразы — брак.
    """
    want = _tokens(expected)
    got = _tokens(" ".join(w for _, _, w in heard))
    if not want or not got:
        return []
    flaws: list[str] = []
    sm = difflib.SequenceMatcher(None, want, got, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "insert":
            flaws += [w for w in got[j1:j2] if len(w) >= 2]
        elif tag == "replace":
            for w in got[j1:j2]:
                close = any(difflib.SequenceMatcher(None, w, x).ratio() >= 0.6 for x in want[i1:i2])
                if not close and len(w) >= 2:
                    flaws.append(w)
        elif tag == "delete":
            flaws += [f"-{w}" for w in want[i1:i2] if len(w) >= 5]
    return flaws
