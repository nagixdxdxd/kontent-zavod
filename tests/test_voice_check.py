"""Тесты для voice_check: парсинг JSON, severity, fail-open поведение.

Зачем отдельные тесты для парсера: GPT через OpenRouter любит оборачивать
JSON в ```json … ``` или добавлять пояснения. Парсер должен это переварить,
иначе весь аудит молча отвалится.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from app.voice_check.auditor import _extract_json, _parse_report
from app.voice_check.issues import Issue, IssueKind, Report


# ---------------------------------------------------------------------------
# Report / Issue
# ---------------------------------------------------------------------------

def test_report_ok_when_no_issues():
    r = Report()
    assert r.ok
    assert r.fatal_count == 0
    assert r.human() == "аудит чистый"


def test_pace_is_not_fatal():
    """pace — предупреждение, не блокирует сборку."""
    r = Report(issues=[Issue(kind="pace", word="быстро", detail="слишком быстро")])
    assert not r.ok is False  # Report.ok = True если нет фатальных
    assert r.ok  # pace не фатальная
    assert r.fatal_count == 0


def test_stress_is_fatal():
    r = Report(issues=[Issue(kind="stress", word="маржиналЬность", start=1.0, end=2.0)])
    assert not r.ok
    assert r.fatal_count == 1


def test_break_and_missing_are_fatal():
    r = Report(issues=[
        Issue(kind="break", word="премиального"),
        Issue(kind="missing", word="ВТО"),
    ])
    assert r.fatal_count == 2


def test_human_truncates_long_lists():
    issues = [Issue(kind="stress", word=f"word{i}", start=float(i)) for i in range(20)]
    r = Report(issues=issues)
    h = r.human()
    # 8 — лимит в human(), остальное отбрасывается.
    assert h.count("[stress]") == 8


def test_to_dict_roundtrip():
    r = Report(
        issues=[Issue(kind="number", word="1640", heard="одна шесть четыре ноль",
                       start=10.0, end=11.5, fix="1640 → одна тысяча шестьсот сорок")],
        transcript="одна шесть четыре ноль",
        model="openai/gpt-audio",
        audio_seconds=12.5,
    )
    d = r.to_dict()
    assert d["model"] == "openai/gpt-audio"
    assert d["audio_seconds"] == 12.5
    assert d["fatal_count"] == 1
    assert d["issues"][0]["kind"] == "number"
    assert d["issues"][0]["fix"]


# ---------------------------------------------------------------------------
# Парсер JSON
# ---------------------------------------------------------------------------

def test_extract_json_pure():
    payload = _extract_json('{"ok": true, "issues": []}')
    assert payload == {"ok": True, "issues": []}


def test_extract_json_markdown_wrapper():
    text = "Вот отчёт:\n```json\n{\"ok\": false, \"issues\": [{\"kind\": \"stress\", \"word\": \"x\"}]}\n```"
    payload = _extract_json(text)
    assert payload is not None
    assert payload["ok"] is False
    assert len(payload["issues"]) == 1


def test_extract_json_with_prose_around():
    text = 'Слушаю... {"ok": true, "transcript": "привет", "issues": []} — готово.'
    payload = _extract_json(text)
    assert payload is not None
    assert payload["ok"] is True
    assert payload["transcript"] == "привет"


def test_extract_json_unbalanced_returns_none():
    """Несбалансированные скобки → None, не exception."""
    payload = _extract_json('{"ok": true, "issues": [}')
    assert payload is None


def test_extract_json_empty():
    assert _extract_json("") is None
    assert _extract_json("ничего нет") is None


# ---------------------------------------------------------------------------
# _parse_report — что попадает в Report и что отбрасывается
# ---------------------------------------------------------------------------

def test_parse_report_validates_kind():
    payload = {
        "ok": False,
        "transcript": "премиального табака",
        "issues": [
            {"kind": "stress", "word": "премиального", "start": 0.5, "end": 1.2,
             "detail": "неправильное ударение", "fix": "премиАльного"},
            {"kind": "unknown_kind", "word": "x"},  # должно отбросить
            {"kind": "extra", "word": "М", "heard": "м", "start": 2.0, "end": 2.3},
        ],
    }
    r = _parse_report(payload, model="openai/gpt-audio", audio_seconds=3.5)
    assert r.model == "openai/gpt-audio"
    assert r.audio_seconds == 3.5
    assert r.transcript == "премиального табака"
    # Только валидные kind попадают в отчёт.
    assert len(r.issues) == 2
    assert {i.kind for i in r.issues} == {"stress", "extra"}


def test_parse_report_normalizes_gemini_aliases():
    """Gemini пишет Removed/Added/Replaced — нормализуем в наш enum."""
    payload = {
        "ok": False,
        "transcript": "привет как дела",
        "issues": [
            {"kind": "Removed", "word": "привет", "detail": "пропущено"},
            {"kind": "Added", "word": "э", "heard": "э", "detail": "лишнее"},
            {"kind": "Replaced", "word": "дела", "heard": "тела", "detail": "другое"},
            {"kind": "WrongStress", "word": "шестьсот", "detail": "ударение"},
        ],
    }
    r = _parse_report(payload, model="google/gemini-2.5-flash", audio_seconds=2.0)
    kinds = {i.kind for i in r.issues}
    assert kinds == {"missing", "extra", "wrong_word", "stress"}
    # Все 4 нормализованы, ничего не отброшено.


def test_parse_report_handles_invalid_numbers():
    """start/end могут прийти строками или None — не должны крашить."""
    payload = {
        "ok": False,
        "issues": [
            {"kind": "stress", "word": "x", "start": "1.2", "end": None},
            {"kind": "extra", "word": "y", "start": None, "end": "bad"},
        ],
    }
    r = _parse_report(payload, model="m", audio_seconds=1.0)
    assert len(r.issues) == 2
    assert r.issues[0].start == 1.2
    assert r.issues[0].end == 0.0  # None → 0.0


def test_parse_report_empty_issues():
    payload = {"ok": True, "issues": [], "transcript": ""}
    r = _parse_report(payload, model="m", audio_seconds=0.0)
    assert r.ok
    assert r.issues == []


# ---------------------------------------------------------------------------
# gigaam_helper — fail-open когда библиотека не установлена
# ---------------------------------------------------------------------------

def test_gigaam_unavailable_returns_none():
    """Без gigaam-пакета transcribe возвращает None, не exception."""
    from app.voice_check import gigaam_helper
    # В тестовой среде библиотека не установлена — должна быть silent fallback.
    result = asyncio.run(gigaam_helper.transcribe(b"fake mp3 bytes"))
    assert result is None


def test_audit_failopen_when_provider_403(monkeypatch):
    """Если OpenRouter возвращает 403 (гео-блок, пустой ключ), audit не падает,
    а возвращает пустой Report — пайплайн не должен ломаться.
    """
    import httpx
    from app.voice_check import audit as audit_fn

    class FakeResp:
        status_code = 403
        text = '{"error":"Access denied"}'

        def json(self):
            return {"error": "Access denied"}

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, *args, **kwargs):
            return FakeResp()

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: FakeClient())

    async def go():
        return await audit_fn(b"fake mp3", "тест")

    r = asyncio.run(go())
    # fail-open: пустой отчёт, не исключение.
    assert r.ok
    assert r.fatal_count == 0
    assert r.issues == []


def test_audit_disabled_when_no_api_key(monkeypatch):
    """Без openrouter_api_key audit() возвращает Report с model='(disabled)'."""
    from app import config as cfg
    from app.voice_check import audit as audit_fn

    saved = cfg.settings.openrouter_api_key
    cfg.settings.openrouter_api_key = ""
    try:
        async def go():
            return await audit_fn(b"mp3", "текст")
        r = asyncio.run(go())
    finally:
        cfg.settings.openrouter_api_key = saved

    assert r.model == "(disabled)"
    assert r.ok
