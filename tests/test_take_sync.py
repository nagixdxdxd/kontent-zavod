"""Внутри длинного плана дорожка кладётся по РТАМ, а не по общей длине.

Модель получает нашу озвучку, но раскладывает реплики своим темпом. На
LESSON05 (два плана по 25 с, восемь реплик) наша дорожка начинала четвёртую
реплику на 13.98 с, а модель открывала под неё рот только на 16.67 с — звук
опережал картинку на 2.7 секунды, что заказчик и услышал как «озвучка идёт
быстрее». Подгонка одной общей длины этого не видит: суммы-то сходятся.
"""
from __future__ import annotations

import numpy as np

from app.pipelines.dialog import MOUTH, _MOUTH_ANTICIPATION, _mouth_windows


class _Fake:
    """Подменяет замер рта заранее заданными кривыми активности."""

    def __init__(self, left: np.ndarray, right: np.ndarray) -> None:
        self.tracks = {"manager": left, "owner": right}

    async def __call__(self, seg, box):
        for who, want in MOUTH.items():
            if box == want:
                return self.tracks[who]
        return None


def _talk(spans: list[tuple[int, int]], length: int) -> np.ndarray:
    """Активность рта: единицы там, где герой говорит."""
    out = np.zeros(length)
    for a, b in spans:
        out[a:b] = 1.0
    return out


async def _windows(monkeypatch, left, right, expected):
    monkeypatch.setattr("app.pipelines.dialog._mouth_activity", _Fake(left, right))
    return await _mouth_windows(None, expected)


async def test_windows_follow_the_mouths(monkeypatch) -> None:
    """Границы берутся с картинки, а не из длительностей реплик.

    И сдвигаются на поправку: рамка ловит смену говорящего раньше, чем тот
    открывает рот, — сперва он поворачивается к собеседнику. Замер покадровый
    по LESSON05: левый открыл рот на 6.2 с при границе 5.8 с.
    """
    n = 12 * 25                                   # 25 секунд при 12 замерах в секунду
    left = _talk([(59, 133)], n)                  # представитель: 4.9–11.1 с
    right = _talk([(0, 59), (133, n)], n)         # владелец: 0–4.9 и 11.1–25 с
    got = await _windows(monkeypatch, left, right, ["owner", "manager", "owner"])
    assert got is not None
    starts = [round(a, 1) for a, _ in got]
    assert starts == [0.0, 4.9 + _MOUTH_ANTICIPATION, 11.1 + _MOUTH_ANTICIPATION]
    # Начало первой реплики НЕ двигаем: план и дорожка стартуют вместе, и
    # именно там заказчик слышал попадание.
    assert starts[0] == 0.0
    assert round(got[-1][1], 1) == 25.0


async def test_short_flicker_is_not_a_new_speaker(monkeypatch) -> None:
    """Дрожание замера на пол-секунды — не смена говорящего.

    Без слияния коротких обрывков разметка на LESSON05 давала семь кусков
    вместо четырёх, и дорожка порвалась бы по выдуманным границам.
    """
    n = 12 * 20
    left = _talk([(120, n), (60, 64)], n)         # 4 кадра шума в чужом окне
    right = _talk([(0, 120)], n)
    right[60:64] = 0.0
    got = await _windows(monkeypatch, left, right, ["owner", "manager"])
    assert got is not None
    assert [round(a, 1) for a, _ in got] == [0.0, 10.0 + _MOUTH_ANTICIPATION]


async def test_mismatch_falls_back_to_whole_take(monkeypatch) -> None:
    """Не сошлось с очередью реплик — дорожку НЕ трогаем.

    Рвать озвучку по ошибочным границам хуже, чем оставить прежний общий
    подгон: там расхождение плавное, здесь были бы рубленые стыки.
    """
    n = 12 * 20
    left = _talk([(0, n)], n)                     # говорит один, а ждём двоих
    right = _talk([], n)
    assert await _windows(monkeypatch, left, right, ["owner", "manager"]) is None
