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
    _EIGHT_GRAMS, _JAR_HERO, _JAR_WITH_MAN, _drop_clauses, _frame, _GESTURE,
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
    assert story._BUSY in frame.look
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
        "A tall glass hookah with a dark ceramic bowl emitting thin smoke stands on a "
        "low table.",
        "Smoke drifts across the frame, slow dolly-back, one continuous take."))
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
    # 29.09: второго человека больше не вычёркиваем — по решению заказчика.
    # Правило `_CROWD` убирало ровно то, чего `story.md` требует для живости, и
    # ролики выходили предметной съёмкой. Запрет крупного плана лица остаётся.
    assert "guest" in frame.look
    assert story._SAME_MAN in frame.look, "человек в кадре — продавец с фотографии"


def test_drop_clauses_keeps_the_rest_of_the_sentence() -> None:
    got = _drop_clauses("The master stands behind the counter, gesturing with one hand "
                        "as he speaks to someone off-camera. Around him: glass hookahs.",
                        _GESTURE)
    assert got == "The master stands behind the counter. Around him: glass hookahs."


def test_animation_never_names_what_must_not_appear() -> None:
    """У Kling на Higgsfield нет поля запретов, а вписанный в задание список сам
    называл модели дым и синий свет — урок 59, заказчик 12.09."""
    frame = _frame(_shot("A tall glass hookah stands on a low table."))
    assert frame.motion.endswith(story._STEADY)
    for word in ("smoke", "blue", "neon", "tube", "coal"):
        assert word not in frame.motion.lower()
        assert word not in story._BUSY.lower() + story._HOOKAH_RIGHT.lower()


def test_busy_hands_do_not_lead_the_man_to_the_hookah() -> None:
    """0:05 и 0:25 урока 59: мастер шёл по залу и писал в блокнот, а дописка
    «руки заняты кальянными вещами» давала ему в руки угли."""
    assert "hookah" not in story._BUSY.lower()
    assert "hookah" not in story._BUSY_MOTION.lower()


def test_no_coals_and_no_tongs() -> None:
    frame = _frame(_shot(
        "A close view of a tall hookah on a low table, a glowing coal on the bowl, slim "
        "brass tongs beside it, warm light.",
        "The tongs lift the coal slowly, one continuous take."))
    assert "tongs" not in frame.look and "coal" not in frame.look
    assert "tongs" not in frame.motion and "coal" not in frame.motion
    assert "nothing on top of it" in frame.look


def test_master_never_carries_the_hookah() -> None:
    """4:10 урока 59: мастер идёт с кальяном и растягивает шланг; 0:05 — уносит
    чашу, а она остаётся на кальяне. План 0 задачи 60 — дословно."""
    frame = _frame(_shot(
        "A premium dark hookah lounge at evening. The lounge's hookah master, a young man "
        "with dark hair and a short dark beard, in a plain black shirt, walks through the "
        "lounge carrying a fully assembled tall hookah: a clear glass base, a slim dark "
        "metal shaft, the dark ceramic bowl sitting on the very top of the shaft, a long "
        "hose at the side. Low leather tables, warm pools of light in deep shadow.",
        "The master walks forward through the lounge, the hookah moving steadily in his "
        "hands, slow tracking shot following him, one continuous take."))
    assert "carrying" not in frame.look
    assert "moving steadily" not in frame.motion
    assert "Low leather tables" in frame.look
    assert frame.motion.strip()


def test_man_dropped_with_the_hookah_leaves_the_motion_too() -> None:
    """План 19 урока 59: мастера с кальяном в руках вычеркнули, а «мастер идёт»
    в движении осталось — видео-модель дорисовала бы чужого человека."""
    frame = _frame(_shot(
        "A wide view of the lounge interior at evening. The master walks slowly across the "
        "space carrying a fully assembled tall hookah. Around him: brown leather couches.",
        "The master walks forward, camera follows slowly, one continuous take."))
    assert not frame.person
    assert "master" not in frame.motion.lower()
    assert frame.motion.startswith(story._DEFAULT_MOTION)
    assert "Around him" not in frame.look


def test_loose_hookah_shaft_is_removed_but_the_packing_stays() -> None:
    """План 4 задачи 60: мастер забивает чашу, а рядом лежит шахта кальяна."""
    frame = _frame(_shot(
        "A dark wood preparation table in the lounge at evening. The hookah master's hands "
        "hold a dark ceramic bowl with a gold stem, fingers gently levelling a small amount "
        "of dark moist tobacco in the bowl. Beside the bowl, a slim dark metal hookah shaft "
        "lies on the table, warm side light catching the metal texture."))
    assert "fingers gently levelling" in frame.look
    assert "shaft lies" not in frame.look


def test_camera_may_circle_a_standing_hookah() -> None:
    frame = _frame(_shot("A tall glass hookah stands on a low table.",
                         "Camera slowly circles the hookah from left to right, one "
                         "continuous take."))
    assert "circles the hookah" in frame.motion


def test_bowls_are_never_stacked_or_multiplied() -> None:
    """2:16 и 2:23 урока 59: «стопка из двенадцати чаш» росла на глазах."""
    frame = _frame(_shot(
        "A dark wood tabletop at dusk. On the left: a tall narrow stack of twelve dark "
        "ceramic bowls, each with a thin layer of dark tobacco levelled to the rim, rising "
        "high in frame. Three assembled hookahs sit in a short row, warm light.",
        "Slow tilt up to reveal the full height of the twelve-bowl stack, one continuous "
        "take."))
    assert "stack" not in frame.look and "twelve" not in frame.look
    assert "Three assembled hookahs" not in frame.look
    assert "stack" not in frame.motion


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


def test_screens_off_only_where_a_room_is_visible() -> None:
    """Требование «все экраны выключены» — только кадрам с комнатой.

    Замер 28.09: дописка шла в каждый кадр, и крупные планы калькулятора и
    диаграммы на бумаге получали в промпт телевизоры, которых сцена не
    предполагала. Генератор рисовал синий огонёк дежурного режима, а
    `matches_speech` и `logic` судят кадр против промпта — кадры 4 и 5 падали
    только на этом. Синее и зелёное из ролика всё равно убирает `_GRADE`.
    """
    room = _frame(_shot("Wide shot of an upscale hookah lounge interior with warm "
                        "pendant lamps over the counter.")).look
    assert story._SCREENS_OFF in room

    close_up = _frame(_shot("Tightly framed view of a calculator showing a large "
                            "number, warm desk lamp light, blurred background.")).look
    assert story._SCREENS_OFF not in close_up
    # Тишина в кадре и чистый воздух нужны и крупному плану.
    assert story._EMPTY_ROOM in close_up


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
    assert "warm amber lamps" in story._SCREENS_OFF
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


def test_motion_does_not_bring_back_extra_bowls() -> None:
    frame = _frame(_shot(
        "A dark wood table in the lounge at evening. In the foreground, a dark ceramic bowl "
        "with a gold stem. Behind it, three more identical dark ceramic bowls arranged in a "
        "loose triangle.",
        "Camera racks focus slowly from the front bowl to the back bowls, warm light "
        "glinting off the gold stems, one continuous take."))
    assert "bowls" not in frame.look.split(" Any hookah bowl")[0]
    assert "back bowls" not in frame.motion


def test_his_hands_leave_with_the_man() -> None:
    """План 0 задачи 62: мастера с кальяном вычеркнули, а «his hands carefully position
    the bowl» осталось — в пустом зале висели бы чьи-то руки."""
    frame = _frame(_shot(
        "A premium dark hookah lounge at evening. The lounge's hookah master, a young man "
        "in a plain black shirt, adjusts the dark ceramic bowl on top of a fully assembled "
        "tall hookah. His hands carefully position the bowl, checking its fit."))
    assert not frame.person
    assert "hands carefully position" not in frame.look


def test_lone_hand_without_the_man_stays() -> None:
    frame = _frame(_shot("A close view: a hand places a SMALL GLASS jar on the bar.",
                         product=True))
    assert "a hand places" in frame.look


def test_bowl_stands_upright_and_the_lid_is_closed() -> None:
    """Задача 62: чаша на боку с невысыпающимся табаком (план 5) и золотая печать,
    висящая над банкой отдельным диском (план 15)."""
    assert "opening facing up" in _EIGHT_GRAMS and "looks down into" in _EIGHT_GRAMS
    assert "glued FLAT" in story._JAR and "lid is CLOSED" in story._JAR


def test_shot_already_animated_draws_no_new_still(monkeypatch, tmp_path) -> None:
    """Задача 62: после правки описания банки перезапуск рисовал кадры заново для
    планов, у которых клип уже снят, — и упал на upload 500."""
    import asyncio

    async def no_image(*_a, **_k):
        raise AssertionError("кадр для уже снятого плана рисовать не нужно")

    async def fake_run(*_args):
        return None

    monkeypatch.setattr(story.media, "image", no_image)
    monkeypatch.setattr(story, "_readable_still", no_image)
    monkeypatch.setattr(story, "run_checked", fake_run)
    (tmp_path / "raw_00.mp4").write_bytes(b"clip")
    shot = _shot("A close view of a SMALL GLASS jar on a table.", product=True)
    asyncio.run(story._shot_clip(shot, 5.0, tmp_path))


def test_counting_shot_keeps_its_stacks() -> None:
    """В кадре-сравнении стопка чаш — довод ролика, её не вычёркиваем.

    Полный прогон 29.09: планы «из килограмма выходит сорок три чаши» и «сто
    двадцать пять чаш» сценарист написал по инструкции `story.md` — две стопки
    разной высоты. Правило `_MANY` вырезало обе, и в модель ушёл хвост фразы:
    «вокруг полки простые картонные коробки». Заказчик увидел на 26–33 секундах
    коробки под текст про чаши, а `matches_speech` смолчала — она сверяет кадр
    с промптом, где коробки к тому моменту и были заказаны.
    """
    shot = _shot("A dark shelf. A squat stack of ten dark ceramic bowls stands on "
                 "the left. Around the shelf: plain cardboard boxes.")
    shot.text = "Из килограмма обычного табака выходит сорок три чаши."
    frame = _frame(shot)
    assert "stack of ten dark ceramic bowls" in frame.look
    # Размножаться стопке запрещаем там, где она росла — в оживлении.
    assert story._NO_MULTIPLY in frame.motion


def test_ordinary_shot_still_loses_its_stacks() -> None:
    """Вне кадра-сравнения правило работает как прежде: одна чаша, один кальян."""
    shot = _shot("A squat stack of ten dark ceramic bowls stands on the bar. "
                 "Around it: a dark wood panel.")
    shot.text = "Мастер готовит чашу для гостя."
    frame = _frame(shot)
    assert "stack of ten dark ceramic bowls" not in frame.look
    assert story._NO_MULTIPLY not in frame.motion


def test_final_video_is_yuv420p() -> None:
    """Готовый ролик обязан быть в yuv420p, иначе его не открыть.

    `huesaturation` в цветокоррекции отдаёт yuv444p, и libx264 кодировал
    профиль «High 4:4:4 Predictive». У отдельных планов формат задавался явно,
    у финальной склейки — нет. 29.09: QuickTime отказался открывать готовый
    ролик, и так выходил КАЖДЫЙ ролик конвейера, а не только этот.
    """
    import inspect

    src = inspect.getsource(story._assemble)
    assert "format=yuv420p" in src
    # Именно в конце цепочки: после цветокоррекции и затемнений.
    chain = src[src.index("_GRADE"):]
    assert chain.index("format=yuv420p") > chain.index("fade=t=out")


def test_motion_allows_people_to_move() -> None:
    """Дописка про неизменность кадра не должна запрещать движение.

    Заказчик 29.09 о готовом ролике: «не видно людей вообще, кажется что ты
    просто фотки увеличиваешь». Причина — `_STEADY` уходил в каждое задание на
    оживление со словами «everything keeps its place from the first frame to
    the last», а дефолтное движение было «very slow push-in». Запреты
    (ничего не множится, дыма нет, свет ровный) остаются.
    """
    assert "Nothing multiplies" in story._STEADY
    assert "air stays clear" in story._STEADY
    assert "People, hands and the camera do move" in story._STEADY
    assert "keeps its place" not in story._STEADY
    # Дефолт движения — действие, а не зум по фотографии.
    assert "push-in" not in story._DEFAULT_MOTION
    assert "camera drifts" in story._DEFAULT_MOTION


def test_lint_fixes_what_it_can_and_blocks_the_rest() -> None:
    """Линтер сценария чинит то, для чего знает замену, и валит остальное.

    Прогон 29.09 по сценарию «выявление боли» встал на E002 «— это», хотя
    замена известна и однозначна: тире между словами синтез читает резкой
    отбивкой. Падать на том, что чинится само, — терять сценарий впустую.
    """
    fixed = story._lint_narration("Выявление боли — это не допрос.")
    assert "—" not in fixed
    assert "допрос" in fixed


def test_comparison_is_one_frame_not_a_collage() -> None:
    """«Слева одно, справа другое» модель рисует коллажем со швом.

    Ролик 29.09, план 5: пакет слева, кальян справа, между ними граница кадра —
    зритель видит монтаж, а не сцену. Дописка требует один снимок одной комнаты.
    """
    frame = _frame(_shot("Split composition. Left side: a plain tobacco pack. "
                         "Right side: the hookah on the same table."))
    assert story._ONE_SCENE in frame.look
    assert "no split screen" in frame.look
    # Обычный кадр дописку не получает.
    plain = _frame(_shot("A dark wooden table with a single hookah bowl on it."))
    assert story._ONE_SCENE not in plain.look


def test_medallion_never_says_extract() -> None:
    """На медальоне MEXICO. Генератор писал «ORIGINAL EXTRACT» (ролик 29.09)."""
    frame = _frame(_shot("A SMALL GLASS jar on the bar.", product=True))
    assert "never the word EXTRACT" in frame.look


def test_gestures_and_people_survive_outside_product_shots() -> None:
    """Вне товарного плана жесты и второй человек остаются в задании.

    Оба запрета писались по жалобам 10–12.09, и обе были про кадр с банкой.
    Вне таких кадров они вычёркивали то, чего `story.md` требует для живости, и
    ролик выходил предметной съёмкой (заказчик 29.09).
    """
    frame = _frame(_shot(
        "The hookah master stands behind the bar, gesturing with one hand while a "
        "guest waits across from him. On the bar: a notebook."))
    assert "gesturing" in frame.look
    assert "guest" in frame.look

    # В товарном плане оба по-прежнему вычёркиваются: «мужчина разговаривает с
    # банкой» и «за мастером сидит второй человек» — жалобы именно оттуда.
    product = _frame(_shot(
        "The master leans forward with one hand extended in a questioning gesture "
        "while a guest watches. On the table: a SMALL 20-gram GLASS jar.",
        product=True))
    assert "questioning" not in product.look
    assert "guest" not in product.look


def test_tobacco_rings_the_gold_centre_of_the_bowl() -> None:
    """Заказчик 30.09 по пробе: «он должен вокруг забивать, а не вовнутрь».

    На чаше ВТО в середине дна стоит золотая розетка с открытым отверстием
    (снято: cam1/C0389, C0388), табак лежит кольцом в жёлобе вокруг неё. Пока
    про сам центр в задании не говорилось ничего, модель насыпала кучу в
    середину — и это тот самый брак, на который жаловался заказчик.
    """
    frame = _frame(_shot(
        "Top-down view of a matte black ceramic hookah bowl, warm amber light.",
        "Fingers pack the tobacco into the bowl, one continuous take."))
    assert "raised gold rosette" in frame.look
    assert "from its gold edge outwards" in frame.look
    assert "stay clear of tobacco" in frame.look
    assert "nothing laid over the gold centre" in frame.motion


def test_background_bowl_is_not_held_to_the_top_down_rule() -> None:
    """Чаша фоном не обязана показывать вид сверху с золотой розеткой.

    30.09 прогон встал на кадре 0: диктор говорил про расчёт прибыли, чаша
    стояла фоном на столе, а рецензент требовал крупный план сверху с
    розеткой — того, что сцена и не должна показывать (score 0.30, задача
    упала). Полное описание применяется там, где чаша — предмет плана.
    """
    bg = _frame(_shot("A man writes in a notebook at a low table, a hookah bowl "
                      "stands on the table beside him."))
    assert "raised gold rosette" not in bg.look
    assert "never a heaped mound" in bg.look, "защита от горы табака остаётся везде"

    subject = _frame(_shot("Top-down view of a matte black ceramic hookah bowl."))
    assert "raised gold rosette" in subject.look

    packing = _frame(_shot("Hands packing tobacco into a black ceramic bowl."))
    assert "raised gold rosette" in packing.look

    # План-сравнение по количеству табака — тоже про чашу, хоть и общий.
    compare = _frame(_shot(
        "A wide view of a dark wood table: on the left a bowl with a small pinch, "
        "on the right a bowl with a heaped mound of ordinary tobacco."))
    assert "raised gold rosette" in compare.look


def test_jar_description_only_when_the_jar_is_in_frame() -> None:
    """План с одними чашами не должен получать описание БАНКИ.

    Флаг `product` отвечает за два разных вопроса: слать ли фотографии
    продукции (да, на любом товарном плане) и дописывать ли описание банки
    (только если она в кадре названа). 30.09 в план с тремя чашами
    дописывалось «The product is a SMALL 20-gram GLASS jar…» — промпт спорил
    сам с собой, модель рисовала мундштуки, а проверка не находила ни банки,
    ни чаши.
    """
    bowls = _frame(_shot(
        "Three identical empty matte black ceramic bowls standing in a row on a "
        "dark surface.", product=True))
    assert bowls.jar, "план товарный — фотографии продукции нужны"
    assert story._JAR not in bowls.look, "но описание банки здесь лишнее"

    with_jar = _frame(_shot(
        "A single glass jar of tobacco on a dark wooden table.", product=True))
    assert story._JAR in with_jar.look


def test_negated_hookah_does_not_summon_the_hookah() -> None:
    """«Кальяна не надо» не должно дописывать описание кальяна.

    Замер 01.10, кадр 8: в задании стояло «no assembled hookah, no hose, no
    glass base», правило видело слово «hookah» и дописывало полное описание
    собранного кальяна — модель его послушно рисовала. Тот же класс, что уже
    описан про «gesture»: слово цепляется независимо от отрицания.
    """
    forbidden = _frame(_shot(
        "A jar beside a bowl on a dark table. No assembled hookah, no hose, "
        "no glass base."))
    assert story._HOOKAH_RIGHT not in forbidden.look

    asked = _frame(_shot("A tall assembled hookah stands on the table."))
    assert story._HOOKAH_RIGHT in asked.look
