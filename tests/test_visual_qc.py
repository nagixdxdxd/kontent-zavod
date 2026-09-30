"""Проверки visual_qc без выхода в сеть.

Vision-задачи (`numbers_visible`, `face_ok`, `matches_reference`)
требуют LLM и проверяются вручную на реальных кадрах. Здесь — то, что
можно проверить автономно: парсинг ответа LLM, _normalize_num, структура
отчёта.
"""
from __future__ import annotations

import pytest

from app.visual_qc import (
    NumbersResult,
    VisualReport,
    _normalize_num,
    _verdict,
)


# --- _normalize_num ---------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("626", "626"),
    ("626 рублей", "626"),
    ("шестьсот двадцать шесть", "шестьсот двадцать шесть"),
    ("13 тысяч", "13"),
    ("248", "248"),
    ("двести сорок четыре", "двести сорок четыре"),
])
def test_normalize_num(raw: str, expected: str) -> None:
    assert _normalize_num(raw) == expected


@pytest.mark.parametrize("answer,expected", [
    ("да", True),
    ("Да.", True),
    ("«да»", True),
    (" ДА ", True),
    ("yes", True),
    ("нет", False),
    ("Нет, банка чужая", False),
    ("ничего не видно", False),
])
def test_verdict(answer: str, expected: bool) -> None:
    assert _verdict(answer) is expected


# --- NumbersResult ----------------------------------------------------------

def test_numbers_result_ok_when_all_visible() -> None:
    r = NumbersResult(expected=["626", "2200"])
    r.visible = ["626", "2200"]
    assert r.ok
    assert r.missing == []


def test_numbers_result_missing_blocks_ok() -> None:
    r = NumbersResult(expected=["626", "2200"])
    r.visible = ["626"]
    r.missing = ["2200"]
    assert not r.ok


def test_numbers_result_issues_human() -> None:
    """Issues в VisualReport возвращает человекочитаемое описание."""
    report = VisualReport(
        numbers=NumbersResult(expected=["2200"], missing=["2200"]),
        face_close_up=False,
        matches_reference=True,
    )
    issues = report.issues()
    assert any("2200" in i for i in issues)


# --- VisualReport -----------------------------------------------------------

def test_report_ok_when_all_clean() -> None:
    report = VisualReport(
        numbers=NumbersResult(expected=["626"], visible=["626"]),
        face_close_up=False,
        matches_reference=True,
    )
    assert report.ok


def test_report_not_ok_on_face_close_up() -> None:
    report = VisualReport(face_close_up=True)
    assert not report.ok
    assert "крупный план лица" in " ".join(report.issues())


def test_report_not_ok_on_reference_mismatch() -> None:
    report = VisualReport(matches_reference=False)
    assert not report.ok


def test_report_no_numbers_means_no_check() -> None:
    """Если expected пустой, numbers=None не нужен — ok по числам."""
    report = VisualReport(numbers=None)
    assert report.ok


def test_report_issues_returns_list() -> None:
    report = VisualReport()
    assert isinstance(report.issues(), list)
