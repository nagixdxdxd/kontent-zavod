"""Возврат на тот же ракурс обязан выглядеть иначе.

Заказчик по ролику задачи 53: «анимации монтажа зациклены, они всегда должны
быть разными». Замер подтвердил: средняя разница кадров между планами одного
ракурса 0.03–0.09 при шкале 0..1 — то есть кадр буквально повторялся. Причина
была в том, что каждый заход шёл с одного и того же исходника и с одним и тем
же заданием, и модель оживляла его одинаково.
"""
from __future__ import annotations

from app.agents.dialog import Turn
from app.pipelines.dialog_shots import SPEAK_ANGLE, _prompt, still_for

MOOD = "speaks calmly"
TURN = Turn(idx=0, who="owner", text="реплика", mood=MOOD)
ANGLE = SPEAK_ANGLE["owner"]


def test_each_take_gets_its_own_directions() -> None:
    """Задания на разные заходы не совпадают."""
    seen = {_prompt(TURN, ANGLE, take) for take in range(4)}
    assert len(seen) == 4, "заходы получают одно и то же задание"


def test_camera_move_changes_between_takes() -> None:
    """Меняется именно движение камеры, а не только слова вокруг."""
    first, second = _prompt(TURN, ANGLE, 0), _prompt(TURN, ANGLE, 1)
    assert "drifts slowly to the left" in first
    assert "drifts slowly to the left" not in second


def test_variants_are_used_when_they_exist(tmp_path, monkeypatch) -> None:
    """Если сняты варианты исходного кадра — заходы идут по ним по кругу."""
    import app.pipelines.dialog_shots as ds

    monkeypatch.setattr(ds, "ANGLES", tmp_path)
    for name in (f"{ANGLE}.png", f"{ANGLE}_v2.png", f"{ANGLE}_v3.png"):
        (tmp_path / name).write_bytes(b"png")
    picked = [still_for(ANGLE, take).name for take in range(4)]
    assert len(set(picked[:3])) == 3, "варианты не чередуются"
    assert picked[3] == picked[0], "после последнего варианта идём по кругу"


def test_falls_back_to_the_single_still(tmp_path, monkeypatch) -> None:
    """Вариантов нет — работаем как раньше, без падений."""
    import app.pipelines.dialog_shots as ds

    monkeypatch.setattr(ds, "ANGLES", tmp_path)
    (tmp_path / f"{ANGLE}.png").write_bytes(b"png")
    assert still_for(ANGLE, 7).name == f"{ANGLE}.png"
