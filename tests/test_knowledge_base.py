"""Tests for the knowledge-base context loader and archivist (no LLM calls)."""
from __future__ import annotations

from datetime import date
from pathlib import Path
from unittest.mock import patch


def test_context_loader_picks_relevant_module() -> None:
    from app.agents.context import build_for_brief

    ctx = build_for_brief("Клиент возражает: дорого, у конкурентов дешевле")
    assert "Продуктовая база WTO" in ctx
    assert "05-rabota-s-vozrazheniyami.md" in ctx


def test_context_loader_handles_unknown_topic() -> None:
    from app.agents.context import build_for_brief

    ctx = build_for_brief("Какой-то текст без ключевых слов про qwerty.")
    assert "Продуктовая база WTO" in ctx


def test_archivist_writes_markdown(tmp_path: Path) -> None:
    from app.agents import archivist as archivist_mod

    fake_response = (
        '{"slug":"sertifikat-organik",'
        '"client_category":"A",'
        '"links_to":["05-rabota-s-vozrazheniyami.md","12-brand-wto.md"],'
        '"title":"Возражение про сертификат органик",'
        '"situation":"Премиум-лаундж Москва спрашивает про органик-сертификат",'
        '"objection":"А у вас же нет сертификата на органик?",'
        '"what_worked":"Ultimate Organic — натуральные экстракты, хмель 6500€/л",'
        '"result":"Прокур согласован",'
        '"scriptwriter_note":"90 сек, угол: технология как доверие"}'
    )

    with patch.object(archivist_mod, "_CASES_DIR", tmp_path), patch(
        "app.agents.archivist.complete", return_value=fake_response
    ):
        import asyncio

        path = asyncio.run(
            archivist_mod.archive_case(
                brief="Возражение про сертификат органик",
                script="Привет! Сегодня разберём ситуацию...",
                task_id=42,
                source="brief",
                case_date=date(2026, 5, 14),
            )
        )

    assert path.name == "2026-05-14-sertifikat-organik.md"
    content = path.read_text(encoding="utf-8")
    assert "task_id: 42" in content
    assert "client_category: A" in content
    assert "## Ситуация" in content
    assert "Возражение про сертификат органик" in content
