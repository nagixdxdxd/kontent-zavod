from __future__ import annotations

from app.archive import _score, stems


def test_stems_drop_short_and_service_words():
    assert stems("Как продать кальян") == {"продат", "кальян"}


def test_endings_do_not_break_the_match():
    q = stems("работа с возражениями")
    assert _score(q, "Возражение «дорого»", "разбор возражения по цене") > 0.3


def test_unrelated_query_scores_zero():
    assert _score(stems("логистика склад"), "Возражение «дорого»", "разбор по цене") == 0.0


def test_title_hit_weighs_more_than_brief_hit():
    q = stems("ферментация")
    in_title = _score(q, "Ферментация листа", "текст без темы")
    in_brief = _score(q, "Совсем другое", "тут про ферментацию подробно")
    assert in_title > in_brief > 0


def test_empty_query_is_not_a_match():
    assert _score(set(), "что угодно", "и тут тоже") == 0.0
