"""Подготовка ролика к отправке в личку.

По задаче #37 заказчица получила «✅ Ролик готов — 108 секунд, лежит в архиве» и
спросила, где ролик. Файл лежал в хранилище: отправка была только в группу
(выключена) и по команде `/archive`. Теперь бот шлёт сам файл, а для этого его
надо сжать — Bot API не примет больше 50 МБ.
"""
from __future__ import annotations

from app.publish.deliver import _MAX_KBPS, _MIN_KBPS, _TARGET_BYTES, _bitrate_kbps


def _weight_mb(seconds: float) -> float:
    return (_bitrate_kbps(seconds) + 128) * seconds / 8 / 1024 / 1024 * 1000 / 1000


def test_two_minute_lesson_fits_the_limit() -> None:
    """Наши ролики — 100–140 секунд, они обязаны влезать одним файлом."""
    for seconds in (108.0, 122.0, 137.5):
        weight = (_bitrate_kbps(seconds) + 128) * 1000 * seconds / 8
        assert weight <= _TARGET_BYTES * 1.05


def test_short_clip_keeps_quality() -> None:
    """Короткому ролику незачем занижать битрейт: упрёмся в потолок, а не в предел."""
    assert _bitrate_kbps(20.0) == _MAX_KBPS


def test_long_video_does_not_go_below_watchable() -> None:
    """Десятиминутный ролик в предел не влезет — но и в кашу его не превращаем."""
    assert _bitrate_kbps(600.0) == _MIN_KBPS


def test_group_post_fits_one_piece() -> None:
    """Заказчица 20.08: «почему видео разделилось на 2 части?»

    Для группы ролик пережимался «по качеству» (CRF), вес выходил непредсказуемым:
    урок на две минуты весил 52 МБ при пределе в 50, и его резали надвое. Считаем
    битрейт от длительности — и наши уроки уходят одним куском.
    """
    from app.publish.telegram_channel import _MAX_PART_BYTES, _bitrate_kbps

    for seconds in (91.0, 112.0, 137.5):
        weight = (_bitrate_kbps(seconds) + 160) * 1000 * seconds / 8
        assert weight < _MAX_PART_BYTES, f"{seconds} с не влезает одним файлом"
