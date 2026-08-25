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
    return holes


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
