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
    return [h for h in holes
            if not any(h[0] - 1.2 <= e and s <= h[1] + 1.2 for s, e in numeric)]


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
    r"тысяч\w*|целых|десятых|сотых|миллион\w*)$"
)
_BRAND = re.compile(r"в[эе]\W?т[эе]\W?о\b|\bвто\b|\b[vw]\.?t\.?o\b", re.IGNORECASE)


def _tokens(text: str) -> list[str]:
    # «ё» расшифровка пишет как «е»: без этого «закроешь её» против «ее» давало
    # похожесть 0.5, и три чистых дубля подряд шли в брак (задача 57, 10.09).
    text = _BRAND.sub(" вто ", text.lower().replace("\u0301", "").replace("ё", "е"))
    words = re.findall(r"[а-яa-z0-9]+", text)
    # Числа расшифровка пишет цифрами, а текст — словами; сравнивать их нельзя,
    # поэтому и те и другие выбрасываем.
    return [w for w in words if not w.isdigit() and not _NUMERAL.match(w)]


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
