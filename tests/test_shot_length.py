"""План и картинка обязаны совпадать по длине — иначе звук уезжает.

На ролике задачи 53 (04.09) липсинк не сходился нигде. Причина не в модели:
она принимает только ЦЕЛЫЕ секунды и не меньше четырёх, а раскадровка просила
2.4 и 3.1. Вернувшийся четырёхсекундный клип клеился как есть, дорожка же
собиралась из точных длительностей реплик — картинка становилась длиннее звука
и расхождение копилось от плана к плану. Замер: связь раскрытия рта со звуком
0.13 при 0.42 у рабочего рецепта, а найденный сдвиг скакал от −0.46 до +0.50 с.
"""
from __future__ import annotations

from app.agents.dialog import Turn
from app.pipelines.dialog_shots import MIN_SHOT, ask_seconds, plan

MOOD = "speaks calmly"


def _turns(*who: str) -> list[Turn]:
    return [Turn(idx=i, who=w, text="реплика", mood=MOOD) for i, w in enumerate(who)]


def test_model_is_asked_for_whole_seconds() -> None:
    """У модели просим только то, что она умеет отдать."""
    for want in (0.4, 2.4, 3.1, 4.0, 4.4, 5.2, 6.0):
        got = ask_seconds(want)
        assert got == int(got), "модель принимает только целые секунды"
        assert got >= MIN_SHOT, "короче четырёх секунд она не снимает"
        assert got >= want, "просить меньше, чем нужно показать, нельзя"


def test_short_turn_does_not_stretch_the_picture() -> None:
    """Короткая реплика остаётся короткой В ПЛАНЕ.

    Просить у модели четыре секунды под неё придётся, но показать надо ровно
    столько, сколько звучит голос: лишнее режется при сборке.
    """
    shots = plan(_turns("owner"), [2.4])
    assert len(shots) == 1
    assert abs(shots[0].seconds - 2.4) < 0.01
    assert ask_seconds(shots[0].seconds) == 4


def test_plan_length_equals_voice_length() -> None:
    """Сумма планов равна длине озвучки — на длинном диалоге тоже."""
    secs = [4.4, 2.4, 4.2, 6.2, 3.1, 6.0, 4.5, 4.4, 4.1]
    shots = plan(_turns(*(["owner", "manager"] * 5)[:9]), secs)
    assert abs(sum(s.seconds for s in shots) - sum(secs)) < 0.05
