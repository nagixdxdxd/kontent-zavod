"""Диалог снимается длинными планами, а не сценой на реплику.

Стык в этом формате — не склейка, а ПЕРЕСЪЁМ фона со стоп-кадра: модель заново
перерисовывает комнату, и потери копятся. Замер по DIALOG16 (по фону, где людей
нет): уход от исходного 7 уровней после первого стыка и 16 после второго,
фактура стены расплывается. Пока говорящая модель держала 15 секунд, стык на
каждую реплику был неизбежен; на 30 секундах короткий диалог влезает целиком.
"""
from __future__ import annotations

from app.agents.dialog import Turn
from app.integrations.higgsfield_mcp import SPEECH_MODELS, speech_limit
from app.pipelines.dialog import _group_turns, _take_prompt

TURNS = [
    Turn(idx=0, who="owner", text="Ваш табак дороже привычного.", mood="speaks calmly"),
    Turn(idx=1, who="manager", text="Чаша выходит двести двадцать.", mood="explains confidently"),
    Turn(idx=2, who="owner", text="Ладно, давайте пробную партию.", mood="nods, satisfied"),
]


def test_short_dialog_fits_one_take() -> None:
    """Три реплики на 12 секунд — один план, ни одного стыка."""
    assert _group_turns(TURNS, [3.5, 4.3, 4.3], 30) == [[0, 1, 2]]


def test_long_dialog_is_split_by_ceiling() -> None:
    """Кусок не перерастает потолок модели — иначе она обрежет речь."""
    secs = [9.0, 9.0, 9.0, 9.0]
    groups = _group_turns(TURNS + TURNS[:1], secs, 30)
    assert groups == [[0, 1, 2], [3]]
    for group in groups:
        assert sum(secs[i] for i in group) <= 30


def test_single_turn_over_ceiling_gets_its_own_take() -> None:
    """Реплика длиннее потолка не должна утащить с собой соседнюю."""
    assert _group_turns(TURNS, [31.0, 4.0, 4.0], 30) == [[0], [1, 2]]


def test_prompt_spells_out_the_speaking_order() -> None:
    """В одном клипе дорожка общая — без явной очереди модель ведёт чужой рот."""
    prompt = _take_prompt(TURNS)
    order = [prompt.index(w) for w in ("First", "Then", "Finally")]
    assert order == sorted(order)
    # Первым говорит владелец — он справа, и в задании это должно стоять первым.
    assert prompt.index("older man on the right") < prompt.index("younger man on the left")
    assert "ONLY ONE man speaks" in prompt


def test_models_that_earn_the_long_take() -> None:
    """Длинный план включается только там, где потолок реально выше прежних 15."""
    assert speech_limit("seedance_2_0") == 15
    assert speech_limit("seedance_2_5") == 30
    assert speech_limit("wan3_0") == 30
    # У неизвестной модели берём осторожный старый потолок, а не чужой большой.
    assert speech_limit("невиданная_модель") == 15


def test_model_specs_carry_only_supported_switches() -> None:
    """Лишнее поле модель не принимает — набор ручек у каждой свой.

    У Seedance 2.5 режим называется `omni_reference` (это и значит «по
    референсам»), никакого `std` там нет; у Wan ручки режима нет вовсе.
    """
    assert SPEECH_MODELS["seedance_2_0"]["mode"] == "std"
    assert SPEECH_MODELS["seedance_2_5"]["mode"] == "omni_reference"
    assert SPEECH_MODELS["wan3_0"]["mode"] is None
    assert SPEECH_MODELS["wan3_0"]["bitrate"] is False
