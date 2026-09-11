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


def test_bowl_is_never_pushed_onto_the_hookah() -> None:
    """Заказчик 11.09: «забивочная чаша вставляется как трубка»."""
    frame = _frame(_shot(
        "A dark wooden table in the lounge: the master's hands in a black shirt placing a "
        "dark ceramic bowl with a gold stem onto the hookah shaft, warm light.",
        "The hands lower the bowl onto the hookah stem gently, slow push-in, one "
        "continuous take."))
    assert "onto the hookah" not in frame.look
    assert "onto the hookah stem" not in frame.motion
    assert story._HOOKAH_RIGHT in frame.look or "hookah" not in frame.look.split(" The only")[0]


def test_assembled_hookah_is_described() -> None:
    frame = _frame(_shot("A tall glass hookah stands on a low table in the lounge."))
    assert story._HOOKAH_RIGHT in frame.look


def test_lounge_word_alone_does_not_add_a_hookah() -> None:
    frame = _frame(_shot("A premium dark hookah lounge at dusk, a jar on the table.",
                         product=True))
    assert story._HOOKAH_RIGHT not in frame.look


def test_warm_light_only_and_no_green_on_the_face() -> None:
    """Зелёные блики на лице мастера в уроке 58 приходили со снимка бара."""
    assert "warm amber lamps" in story._EMPTY_ROOM
    assert "green" in _NEGATIVE
    names = [p.name for p in story.LOCATION_DIR.glob("*.jpg")]
    assert "lounge_2.jpg" not in names


def test_tobacco_into_the_bowl_is_kept() -> None:
    """План 8 урока 58: «кладёт щепотку табака в чашу с золотой ножкой» — это нужная
    забивка, а не чаша-трубка. Первая версия правила вычёркивала её."""
    frame = _frame(_shot(
        "A dark wooden table in the lounge: the master's hands in a black shirt laying a "
        "small pinch of dark moist tobacco loosely into a dark ceramic bowl with a gold stem, "
        "levelling the surface with fingertips."))
    assert "laying a small pinch" in frame.look


def test_bowl_close_up_gets_no_hookah() -> None:
    """Крупный план чаши на столе не должен обрастать целым кальяном."""
    frame = _frame(_shot("A low wooden table: a dark ceramic bowl with a gold stem resting "
                         "on the table surface, warm light."))
    assert story._HOOKAH_RIGHT not in frame.look


def test_master_shot_without_hookah_gets_no_hookah() -> None:
    frame = _frame(_shot("The hookah master wipes a glass on the bar."))
    assert story._HOOKAH_RIGHT not in frame.look


def test_bowl_already_on_the_hookah_is_kept() -> None:
    """План 10 урока 59: «кладёт щепотку в чашу, которая уже стоит на кальяне» — это
    верная забивка, а правило с «mounted» стирало и пальцы, и чашу."""
    frame = _frame(_shot(
        "A close view of a low dark wood table at dusk. The master's fingers in a plain black "
        "sleeve lay a small pinch of dark moist tobacco loosely into a dark ceramic bowl with "
        "a gold rim already mounted atop an assembled hookah, the thin metal stem visible "
        "below."))
    assert "lay a small pinch" in frame.look


def test_final_cut_mutes_green_and_blue_spill(monkeypatch, tmp_path) -> None:
    """Заказчик 11.09: «зелёный цвет вылезает на человека». Гасим при сборке."""
    import asyncio
    from types import SimpleNamespace

    calls = []

    async def fake_run(*args):
        calls.append(args)

    async def fake_probe(_path):
        return SimpleNamespace(duration_sec=10.0)

    monkeypatch.setattr(story, "run_checked", fake_run)
    monkeypatch.setattr(story, "probe", fake_probe)
    (tmp_path / "story.mp4").write_bytes(b"x")
    asyncio.run(story._assemble([tmp_path / "a.mp4"], tmp_path / "v.wav", 10.0, tmp_path))
    filters = [a[a.index("-vf") + 1] for a in calls if "-vf" in a]
    assert any("huesaturation=colors=g+c+b" in f for f in filters)
