"""Урок «Работа с возражениями» (задача 54, 09.09): что заказчик увидел плохого.

Рез шёл ровно каждые десять секунд, несколько раз посреди слова; на столе
лежали доллары при рублях в тексте; бармен на второй секунде и на сто
пятидесятой — разные люди; копия для Telegram ушла при 2087 кбит/с и «поплыла».
"""
from __future__ import annotations

import pytest

from app.agents.story import Shot
from app.config import settings
from app.pipelines.story import (
    _MONEY, _PERSON, _fit_to_shots, _shot_starts,
)
from app.publish.deliver import FLOOR_KBPS, _bitrate_kbps, part_count


def _shots(texts: list[str]) -> list[Shot]:
    return [Shot(idx=i, text=t, image="img", motion="motion") for i, t in enumerate(texts)]


def _words(phrases: list[tuple[float, str]]) -> list[tuple[float, float, str]]:
    """Слова подряд по 0.4 с, каждая фраза начинается со своей секунды."""
    out = []
    for start, phrase in phrases:
        t = start
        for w in phrase.split():
            out.append((t, t + 0.4, w))
            t += 0.5
    return out


def test_cut_lands_in_the_pause_before_the_next_shot() -> None:
    shots = _shots(["Первый вопрос клиенту простой.",
                    "Обычный табак двадцать три грамма.",
                    "Теперь считаем чистую прибыль."])
    words = _words([(0.0, "Первый вопрос клиенту простой"),
                    (3.0, "Обычный табак 23 грамма"),
                    (6.0, "Теперь считаем чистую прибыль")])
    starts = _shot_starts(shots, words)
    assert starts is not None
    assert starts[0] == 0.0
    # Слово «простой» кончается на 1.9, «Обычный» начинается на 3.0 — рез между.
    assert 1.9 < starts[1] < 3.0
    assert 4.9 < starts[2] < 6.0


def test_transcription_with_slips_still_matches() -> None:
    """Расшифровка слышит «килограммы» вместо «килограмма» — план находится."""
    shots = _shots(["Из килограмма выходит сто чаш.", "Именно так и говорите."])
    words = _words([(0.0, "Из килограммы выходит 100 чаш"), (4.0, "Именно так и говорите")])
    assert _shot_starts(shots, words) is not None


def test_unknown_text_falls_back() -> None:
    shots = _shots(["Совсем другой текст."])
    words = _words([(0.0, "ничего похожего тут нет")])
    assert _shot_starts(shots, words) is None


def test_long_shot_is_split_into_copies_of_the_same_frame() -> None:
    shots = _shots(["длинный", "короткий"])
    out, durs = _fit_to_shots(shots, [0.0, 24.0], 30.0)
    hi = settings.story_shot_max_sec
    assert all(d <= hi + 0.01 for d in durs)
    assert sum(durs) == pytest.approx(30.0)
    assert [s.text for s in out] == ["длинный", "", "", "короткий"]
    assert all(s.image == "img" for s in out)


def test_tiny_shot_borrows_from_the_next() -> None:
    lo = settings.story_shot_min_sec
    out, durs = _fit_to_shots(_shots(["а", "б"]), [0.0, 1.0], 9.0)
    assert len(out) == 2
    assert durs[0] == pytest.approx(lo)
    assert sum(durs) == pytest.approx(9.0)


def test_money_words_are_caught() -> None:
    assert _MONEY.search("A stack of crisp banknotes sits under warm light")
    assert _MONEY.search("holds a single crisp bill by the corner")
    assert not _MONEY.search("a brass balance scale with gold weights")


def test_person_is_a_noun_not_a_pronoun() -> None:
    assert _PERSON.search("The master's hand tilts the pouch")
    assert _PERSON.search("A bartender in a black shirt")
    assert not _PERSON.search("fingers level the tobacco with his thumbs")


def test_long_lesson_goes_in_parts_above_the_floor() -> None:
    """159 секунд одним файлом — 2087 кбит/с, мыло. Частями — не ниже порога."""
    parts = part_count(159.0)
    assert parts >= 2
    assert _bitrate_kbps(159.0 / parts) >= FLOOR_KBPS


def test_short_clip_stays_a_single_file() -> None:
    assert part_count(45.0) == 1
