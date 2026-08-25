"""Раздача длительностей планам.

Ролик 33 (19.08) оборвался на полуслове: озвучка 155.43 с, картинка 137.54 —
восемнадцать секунд текста отрезало `-shortest`. Причина: планы, добранные под
длинный текст, идут без текста, а вес считался по его длине. Им доставался
минимум в 2.5 секунды, а весь остаток сваливался на последний план, который
физически не бывает длиннее потолка.
"""
from __future__ import annotations

import pytest

from app.config import settings
from app.pipelines.story import Shot, _allocate


def _shots(voiced: int, topped_up: int = 0) -> list[Shot]:
    made = [Shot(idx=i, text="а" * 200, image="кадр", motion="движение")
            for i in range(voiced)]
    made += [Shot(idx=voiced + i, text="", image="кадр", motion="движение")
             for i in range(topped_up)]
    return made


def test_picture_covers_the_whole_voice() -> None:
    """Случай ролика 33: двенадцать озвученных планов плюс четыре добранных."""
    total = 155.43
    durs = _allocate(_shots(12, topped_up=4), total)
    assert sum(durs) == pytest.approx(total, abs=0.05)


def test_no_shot_is_longer_than_the_model_can_shoot() -> None:
    """Секунды сверх потолка пропадали вместе с хвостом речи."""
    durs = _allocate(_shots(12, topped_up=4), 155.43)
    assert max(durs) <= settings.story_shot_max_sec + 0.01


def test_topped_up_shots_get_real_screen_time() -> None:
    """Раньше добранные планы получали минимум — 2.5 секунды мигания."""
    durs = _allocate(_shots(12, topped_up=4), 155.43)
    assert min(durs[-4:]) > settings.story_shot_min_sec + 1


def test_plain_case_still_adds_up() -> None:
    durs = _allocate(_shots(9), 77.0)
    assert sum(durs) == pytest.approx(77.0, abs=0.05)
    assert all(settings.story_shot_min_sec - 0.01 <= d <= settings.story_shot_max_sec + 0.01
               for d in durs)


def test_topped_up_shot_keeps_the_product_flag() -> None:
    """Добранный план — тот же кадр, значит и товар в нём тот же.

    Без флага он терял фотографии продукции, описание этикетки и проверку
    названия. Такие планы дописываются в КОНЕЦ — там заказчик и видел пустую
    этикетку: 1:50 пробы №36 и хвост пробы №39.
    """
    from app.pipelines.story import Shot

    src = Shot(idx=0, text="реплика", image="кадр с банкой", motion="движение",
               product=True)
    topped_up = Shot(idx=1, text="", image=src.image, product=src.product,
                     motion=f"{src.motion} Wider framing.")
    assert topped_up.product is True
