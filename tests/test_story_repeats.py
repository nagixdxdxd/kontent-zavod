"""Ролик не должен повторять один и тот же кадр подряд.

Заказчик на «Презентации» (задача 51) увидел пять почти одинаковых рукопожатий
за минуту в самом финале. Причина: сценарий дал 11 планов на 147 секунд текста,
их не хватило, и конвейер добрал недостающее КОПИЯМИ последних планов, сложив
их подряд в хвост.

Копия стоит ровно столько же, сколько новый план, — за 15 генераций мы получали
11 идей. Поэтому чинится это в два хода: просить у сценариста столько планов,
сколько реально нужно, а неизбежный добор расставлять по всему ролику.
"""
from __future__ import annotations

import math

from app.config import settings


def _requested(brief_chars: int) -> int:
    """Сколько планов конвейер закажет сценаристу под такой текст."""
    from app.pipelines.story import CHARS_PER_SEC

    est = brief_chars / CHARS_PER_SEC
    return max(6, min(settings.story_max_shots,
                      math.ceil(est / settings.story_shot_max_sec) + 1))


def test_long_brief_gets_enough_shots() -> None:
    """На текст «Презентации» планов должно хватать без добора.

    147 секунд при потолке плана в 10 секунд — это пятнадцать планов. Пока
    потолок стоял на двенадцати, четыре недостающих закрывались копиями.
    """
    from app.pipelines.story import CHARS_PER_SEC

    chars = int(147 * CHARS_PER_SEC)
    want = _requested(chars)
    assert want * settings.story_shot_max_sec >= 147, "снова придётся добирать копиями"


def test_short_brief_is_not_over_ordered() -> None:
    """Короткому тексту лишние планы не нужны — это чистые деньги на ветер."""
    from app.pipelines.story import CHARS_PER_SEC

    want = _requested(int(30 * CHARS_PER_SEC))
    assert want <= 6, "на полминуты хватает нижней границы"


def test_ceiling_covers_the_longest_lesson() -> None:
    """Потолок числа планов не должен упираться раньше самого длинного урока."""
    assert settings.story_max_shots * settings.story_shot_max_sec >= 180, (
        "трёхминутный текст снова упрётся в потолок и поедет на копиях"
    )
