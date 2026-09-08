"""Раскадровка диалога: планы расставляются по правилам, а не по долям реплики.

Первую версию монтажа заказчик назвал ужасной, и по делу: планы были кропами
одного кадра, резы стояли на долях реплики, реакции слушателя не было вовсе.
Здесь проверяется то, что из этого выучено.
"""
from __future__ import annotations

from app.agents.dialog import Turn
from app.pipelines.dialog_shots import (
    MIN_REST,
    MAX_SAY,
    REACT,
    SPEAK_ANGLE,
    WIDE_ANGLE,
    plan,
)

MOOD = "speaks calmly"


def _turns(*who: str) -> list[Turn]:
    return [Turn(idx=i, who=w, text="реплика", mood=MOOD) for i, w in enumerate(who)]


def test_opens_on_the_speaker_not_on_the_wide() -> None:
    """Ролик начинается ВНУТРИ разговора.

    Учебник советует открывать общим планом, «чтобы задать географию».
    Заказчик отверг такое начало и выбрал план через плечо; образец тоже
    открывается крупным, а общий даёт только на девятой секунде.
    """
    shots = plan(_turns("owner", "manager"), [4.0, 4.0])
    assert shots[0].kind == "say"
    assert shots[0].source == SPEAK_ANGLE["owner"]
    assert shots[0].source != WIDE_ANGLE


def test_turn_goes_over_to_the_listener() -> None:
    """Вторая половина длинной реплики уходит на лицо СЛУШАЮЩЕГО.

    Голос при этом продолжается — в диалоге реакция важнее говорящего.
    """
    shots = plan(_turns("owner", "manager", "owner"), [11.0, 4.0, 4.0])
    kinds = [s.kind for s in shots if s.turn == 0]
    assert kinds[0] == "say"
    assert "react" in kinds
    react = next(s for s in shots if s.kind == "react")
    assert react.source == REACT["manager"], "показывать надо собеседника, а не говорящего"


def test_long_turn_gets_an_insert_over_the_speech() -> None:
    """На длинной реплике появляется перебивка-деталь поверх речи."""
    shots = [s for s in plan(_turns("manager", "owner", "manager"), [13.05, 4.0, 4.0])
             if s.turn == 0]
    assert [s.kind for s in shots] == ["say", "insert", "react"]
    assert abs(sum(s.seconds for s in shots) - 13.05) < 0.02


def test_short_turn_is_not_chopped() -> None:
    """Короткую реплику не режем: хвост меньше секунды — это не план."""
    shots = plan(_turns("owner"), [4.2])
    assert len(shots) == 1
    assert shots[0].seconds == 4.2


def test_speaker_is_never_held_too_long() -> None:
    """Одно лицо не держим дольше положенного — глаз устаёт.

    Исключение — хвост короче `MIN_REST`: его говорящий дорассказывает сам,
    потому что перебивка в полсекунды читается как случайно вылезший клип.
    """
    for total in (9.0, 11.0, 15.0):
        shots = plan(_turns("owner", "manager", "owner"), [total, 4.0, 4.0])
        say = next(s for s in shots if s.kind == "say" and s.turn == 0)
        assert say.seconds <= MAX_SAY + MIN_REST


def test_ending_is_watched_in_the_face() -> None:
    """Развязка без перебивок и без общего плана.

    Заказчик 08.09: «слишком много всего, в конце каша» — на последних
    репликах шли деталь и реакция по полторы секунды. Теперь финальные две
    реплики — по одному плану на говорящего.
    """
    secs = [3.4, 2.3, 5.7, 6.8, 3.7, 7.3, 4.0, 9.0]
    shots = plan(_turns(*(["owner", "manager"] * 4)), secs)
    tail = [s for s in shots if s.turn >= 6]
    assert [s.kind for s in tail] == ["say", "say"]
    assert all(s.source != WIDE_ANGLE for s in tail)
    assert abs(tail[-1].seconds - 9.0) < 0.01


def test_short_tail_is_not_a_flash_cut() -> None:
    """Реплика 6.6 с — один план, а не 6 с + реакция на 0.6 с."""
    shots = plan(_turns("owner"), [6.63])
    assert [s.kind for s in shots] == ["say"]
    assert abs(shots[0].seconds - 6.63) < 0.01


def test_shots_cover_the_whole_dialogue() -> None:
    """Сумма планов равна длине озвучки — иначе звук уедет от картинки."""
    secs = [4.04, 4.74, 5.20, 11.05, 5.15, 8.96, 5.90, 5.53]
    shots = plan(_turns("owner", "manager", "owner", "manager",
                        "owner", "manager", "owner", "manager"), secs)
    assert abs(sum(s.seconds for s in shots) - sum(secs)) < 0.05
    for i, total in enumerate(secs):
        mine = [s for s in shots if s.turn == i]
        assert abs(sum(s.seconds for s in mine) - total) < 0.02


def test_wide_is_rare_and_never_first() -> None:
    """Общий план — передышка, а не основа: он редок и не открывает ролик."""
    secs = [5.0] * 9
    shots = plan(_turns(*(["owner", "manager"] * 5)[:9]), secs)
    says = [s for s in shots if s.kind == "say"]
    wides = [s for s in says if s.source == WIDE_ANGLE]
    assert says[0].source != WIDE_ANGLE
    assert 0 < len(wides) <= len(says) / 2
