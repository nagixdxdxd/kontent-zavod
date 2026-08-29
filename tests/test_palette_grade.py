"""Выравнивание света обязано быть и ТОЧНЫМ, и ОСТОРОЖНЫМ.

Трижды подряд «улучшение» палитры делало заказчику хуже:
  · правка по времени ОКНАМИ давала «тень, которая появилась и исчезла»;
  · погоня за контрастом темнила поздние сцены на шесть единиц;
  · замер по СРЕДНЕМУ кадра держал среднее неподвижным, а комната за ролик
    темнела на 10% — герои двигались и подменяли статистику собой.

Отсюда нынешний вид правки: величина замера — во сколько раз изменилась подача
света относительно первого кадра (её движение героев не сбивает), а ведётся
правка непрерывной прямой, у которой нет ни окон, ни ступеней, и которая
слишком груба, чтобы погнаться за поднятой рукой.
"""
from __future__ import annotations

import re

import numpy as np

from app.pipelines.dialog import _flatten, _light_change

DUR = 4.0


def _lines(gain: float, gain_per_sec: float = 0.0,
           off: float = 0.0, off_per_sec: float = 0.0):
    """Сцена, где поправка одинакова по всем каналам."""
    return [(gain, gain_per_sec), (off, off_per_sec)] * 3, DUR


def _terms(grade: str, channel: str) -> tuple[float, float, float, float]:
    """(усиление в начале, его прирост, сдвиг в начале, его прирост)."""
    m = re.search(rf"{channel}='clip\({channel}\(X,Y\)\*\((-?[\d.]+)([+-][\d.]+)\*T\)"
                  rf"\+\((-?[\d.]+)([+-][\d.]+)\*T\),0,255\)'", grade)
    assert m, grade
    return tuple(float(g) for g in m.groups())


def test_light_change_ignores_moving_people() -> None:
    """Замер обязан видеть свет, а не содержимое кадра.

    Комнату затемняем на 12% и поверх этого закрашиваем четверть кадра — как
    если бы герой сменил позу. Замер должен вернуть именно 0.88.
    """
    rng = np.random.default_rng(7)
    ref = rng.uniform(10, 240, size=(180, 320, 3)).astype("float32")
    cur = ref * 0.88
    cur[:, :80] = 5.0                     # четверть кадра «занял» герой
    gains = [g for g, _ in _light_change(ref, cur)]
    assert all(abs(g - 0.88) < 0.02 for g in gains), gains


def test_still_scene_is_left_alone() -> None:
    """Свет стоит на месте — не трогаем вовсе."""
    assert _flatten(_lines(1.002)) == ""


def test_drift_is_flattened() -> None:
    """Уход внутри сцены гасится: поправка на концах разная и смотрит против него.

    Это то, чего константа на сцену не умеет в принципе, а заказчик видит как
    «цветокор меняется».
    """
    grade = _flatten(_lines(1.0, 0.03))
    assert "geq=" in grade
    gain, per_sec, _, _ = _terms(grade, "r")
    assert abs(gain - 1.0) < 0.01
    assert per_sec > 0.02                 # сцена темнеет — поправка растёт


def test_channels_are_held_apart() -> None:
    """Каналы уезжают неодинаково, и правка обязана развести их.

    Именно неравный уход и читается как «картинка теплеет»: на DIALOG16 свет
    падал 0.897 по красному против 0.916 по зелёному.
    """
    lines = [(1.0, 0.04), (0.0, 0.0), (1.0, 0.01), (0.0, 0.0), (1.0, 0.0), (0.0, 0.0)]
    grade = _flatten((lines, DUR))
    assert _terms(grade, "r")[1] > _terms(grade, "g")[1] > _terms(grade, "b")[1]


def test_correction_never_swings_hard() -> None:
    """Даже на сцене, уехавшей вдвое, поправка ограничена.

    Без потолка правка гонится за случайным кадром и уводит сцену дальше, чем
    та отклонилась: так размах по началам сцен вырос 4.9 → 13.0.
    """
    grade = _flatten(_lines(2.5, 1.0, 90.0, 10.0))
    for channel in "rgb":
        gain, gain_k, off, off_k = _terms(grade, channel)
        assert 0.80 <= gain <= 1.40
        assert 0.80 <= gain + gain_k * DUR <= 1.40
        assert abs(off) <= 25.0
        assert abs(off + off_k * DUR) <= 25.0


def test_dead_scene_is_skipped() -> None:
    assert _flatten(([(1.0, 0.0), (0.0, 0.0)] * 3, 0.0)) == ""
    assert _flatten(([(1.0, 0.0)], DUR)) == ""
