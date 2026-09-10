"""Разбор задачи 56 «Этапы продаж» (заказчик 10.09).

«Мужчина на видео разговаривает с банкой табака, в одном кадре у него дым идёт
из руки. Пропорции меняются каждый раз. У нас на чашу 7–8 грамм, он в видео
забивает 30–35». Плюс за мастером на диване сидел второй человек. Все эти
куски приходили из задания сценариста; фразы ниже взяты из его плана к 56.
"""
from __future__ import annotations

from app.agents.story import Shot
from app.pipelines import story
from app.pipelines.story import (
    _EIGHT_GRAMS, _JAR_HERO, _JAR_WITH_MAN, _NEGATIVE, _drop_clauses, _frame, _GESTURE,
)


def _shot(image: str, motion: str = "Slow push-in, one continuous take.",
          product: bool = False) -> Shot:
    return Shot(idx=0, text="текст", image=image, motion=motion, product=product)


def test_man_no_longer_talks_to_the_jar() -> None:
    """План 12: «одна рука вытянута в вопросительном жесте», а рядом банка."""
    frame = _frame(_shot(
        "A medium shot in the premium lounge at dusk. The hookah master, a young man "
        "with dark hair and a short dark beard, in a plain black shirt, sits on a brown "
        "tufted leather couch, leaning forward with one hand extended in a questioning "
        "gesture. On the table: a SMALL 20-gram GLASS jar.",
        "The master's hand moves slowly in the gesture, warm light shifts across his "
        "face, slow push-in on him, one continuous take.",
        product=True))
    assert "questioning" not in frame.look and "gesture." not in frame.look
    assert "in the gesture" not in frame.motion
    assert frame.person and frame.jar
    assert "busy with his hands" in frame.look
    assert "mouth stays closed" in frame.motion


def test_jar_next_to_the_man_stays_small() -> None:
    """Банка «у объектива на треть кадра» рядом с мастером выходила с его торс."""
    frame = _frame(_shot("The hookah master stands at the bar, a SMALL GLASS jar on "
                         "the counter.", product=True))
    assert _JAR_WITH_MAN in frame.look
    assert _JAR_HERO not in frame.look


def test_product_close_up_keeps_the_hero_jar() -> None:
    frame = _frame(_shot("A close view of a dark wood table at evening, a SMALL GLASS "
                         "jar in the centre.", product=True))
    assert _JAR_HERO in frame.look
    assert not frame.person


def test_smoke_is_gone_but_the_hookah_stays() -> None:
    """План 18: «кальян с чашей, из которой идёт тонкий дым» + дым в движении."""
    frame = _frame(_shot(
        "The hookah master walks through the room carrying a tall glass hookah with a "
        "dark ceramic bowl emitting thin smoke.",
        "The master walks slowly through the lounge, smoke drifts across the frame, "
        "slow dolly-back following him, one continuous take."))
    assert "smoke" not in frame.look.lower()
    assert "smoke" not in frame.motion.lower()
    assert "tall glass hookah" in frame.look
    assert "slow dolly-back" in frame.motion


def test_heaped_bowl_becomes_eight_grams() -> None:
    """План 9: чаша «обычного» табака горой — заказчик прочёл это как 30 грамм."""
    frame = _frame(_shot(
        "A wide view of a dark wood table at evening. On the left: a small glass jar "
        "beside a dark bowl with a small pinch, on the right: a bowl with a heaped mound "
        "of ordinary tobacco, a big plain foil pouch behind it."))
    assert "heaped" not in frame.look and "mound" not in frame.look
    assert _EIGHT_GRAMS in frame.look
    assert "foil pouch" in frame.look


def test_second_person_is_removed() -> None:
    """План 23: «напротив гостя в мягком фокусе» — и на экране второй человек."""
    frame = _frame(_shot(
        "The hookah master sits on a couch across from a guest in soft focus, "
        "one hand resting on the table."))
    assert "guest" not in frame.look


def test_drop_clauses_keeps_the_rest_of_the_sentence() -> None:
    got = _drop_clauses("The master stands behind the counter, gesturing with one hand "
                        "as he speaks to someone off-camera. Around him: glass hookahs.",
                        _GESTURE)
    assert got == "The master stands behind the counter. Around him: glass hookahs."


def test_animation_gets_the_forbidden_list() -> None:
    for word in ("smoke coming from hands", "addressing the jar", "second person",
                 "heaped mound"):
        assert word in _NEGATIVE


def test_hall_refs_have_no_people() -> None:
    """Мастер-кадр диалога с двумя героями больше не подкладывается в «историю»."""
    wide = (story.PRODUCT_DIR.parent / "angles" / "wide_jar.png").read_bytes()
    assert wide not in story.location_refs()
    assert wide not in story._hall()
    assert story._hall(), "пустой снимок зала должен быть на месте"


def test_other_line_is_removed_from_the_label() -> None:
    """Задача 57: у мастера в руках банка CARIBBEAN вместо MEXICO."""
    frame = _frame(_shot("The hookah master holds a SMALL GLASS jar, its label reading "
                         "CARIBBEAN BLEND, over a dark bowl.", product=True))
    assert "CARIBBEAN" not in frame.look.split(" The product is")[0]


def test_every_frame_asks_for_an_empty_room_and_clear_air() -> None:
    for image in ("A close view of a jar on a table.", "The hookah master carries a hookah."):
        assert story._EMPTY_ROOM in _frame(_shot(image)).look


def test_lone_hand_is_the_master_s() -> None:
    """Рука без лица выходила в белом рукаве, с маникюром и кольцами."""
    frame = _frame(_shot("A close view: a hand places a SMALL GLASS jar on the bar.",
                         product=True))
    assert story._HIS_HAND in frame.look
    assert "no rings" in story._SAME_MAN


def test_client_panel_photos_are_not_jar_references(monkeypatch) -> None:
    """Среди фото «Исходников» — банка CARIBBEAN в коробке; в образцы банки не идёт."""
    import asyncio
    import app.refs

    async def _client():
        return [b"CLIENT-CARIBBEAN"]

    monkeypatch.setattr(app.refs, "image_refs", _client)
    refs = asyncio.run(story.product_refs())
    assert b"CLIENT-CARIBBEAN" not in refs
    assert len(refs) <= 6
