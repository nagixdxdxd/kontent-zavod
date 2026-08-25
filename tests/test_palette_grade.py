"""Выравнивание палитры обязано быть ОСТОРОЖНЫМ.

Дважды подряд «улучшение» палитры делало заказчику хуже: правка, ведомая по
времени, давала «тень, которая появилась и исчезла», а погоня за контрастом
темнила поздние сцены на шесть единиц и разводила их сильнее, чем они
расходились в исходнике. Материал у модели ровный сам по себе, поэтому здесь
проверяется не сила правки, а её сдержанность.
"""
from __future__ import annotations

from app.pipelines.dialog import _grade

REF = (57.0, 25.0)        # яркость и насыщенность первой сцены


def test_close_enough_is_left_alone() -> None:
    """Сцена почти как опорная — не трогаем вовсе."""
    assert _grade((57.4, 25.1), REF) == ""


def test_darkened_scene_is_lifted() -> None:
    grade = _grade((48.0, 25.0), REF)
    assert "brightness=" in grade
    assert float(grade.split("brightness=")[1].split(":")[0]) > 0


def test_saturation_creep_is_pulled_back() -> None:
    """Насыщенность и есть то, что уходит по цепочке: она наливается на 10%.

    Правка идёт матрицей смешивания каналов, поэтому проверяем её действие, а
    не текст: серое остаётся серым, а цветное слабеет.
    """
    grade = _grade((57.0, 27.8), REF)
    assert "colorchannelmixer" in grade
    cells = {p.split("=")[0]: float(p.split("=")[1])
             for p in grade.split("colorchannelmixer=")[1].split(":")}
    assert 0.85 <= cells["rr"] < 1.0
    assert abs(sum(cells[k] for k in ("rr", "rg", "rb")) - 1) < 1e-6


def test_correction_never_swings_hard() -> None:
    """Даже на сцене, уехавшей вдвое, поправка ограничена.

    Без потолка правка гонится за случайным кадром и уводит сцену дальше, чем
    та отклонилась: так размах по началам сцен вырос 4.9 → 13.0.
    """
    grade = _grade((140.0, 60.0), REF)
    assert abs(float(grade.split("brightness=")[1].split(",")[0])) <= 25 / 255
    cells = {p.split("=")[0]: float(p.split("=")[1])
             for p in grade.split("colorchannelmixer=")[1].split(":")}
    assert cells["rr"] >= 0.85 * 0.701 + 0.299


def test_dead_scene_is_skipped() -> None:
    assert _grade((0.0, 0.0), REF) == ""
