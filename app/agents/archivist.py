from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Literal

from loguru import logger
from pydantic import BaseModel, Field

from app.agents._utils import load_prompt, parse_llm_json
from app.agents.llm import complete

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CASES_DIR = _REPO_ROOT / "notes" / "sales-knowledge-base" / "cases"
_PROMPT_TEMPLATE = load_prompt("archivist")

_SLUG_RE = re.compile(r"[^a-z0-9-]+")


class CaseCard(BaseModel):
    slug: str
    client_category: Literal["A", "B", "C", "unknown"] = "unknown"
    links_to: list[str] = Field(default_factory=list)
    title: str
    situation: str
    objection: str
    what_worked: str
    result: str = "не зафиксирован"
    scriptwriter_note: str = ""


def _sanitize_slug(slug: str) -> str:
    slug = slug.lower().strip()
    slug = _SLUG_RE.sub("-", slug)
    slug = re.sub(r"-+", "-", slug).strip("-")
    return slug or "case"


def _render_markdown(
    card: CaseCard,
    *,
    case_date: date,
    task_id: int,
    source: str,
    video_id: int | None,
) -> str:
    links_block = "\n".join(f"  - {link}" for link in card.links_to) or "  - []"
    return (
        f"---\n"
        f"date: {case_date.isoformat()}\n"
        f"source: {source}\n"
        f"task_id: {task_id}\n"
        f"client_category: {card.client_category}\n"
        f"links_to:\n{links_block}\n"
        f"video_id: {video_id if video_id is not None else 'null'}\n"
        f"status: in_lesson\n"
        f"---\n\n"
        f"# {card.title}\n\n"
        f"## Ситуация\n\n{card.situation}\n\n"
        f"## Возражение / вопрос / запрос клиента\n\n{card.objection}\n\n"
        f"## Что сработало\n\n{card.what_worked}\n\n"
        f"## Результат\n\n{card.result}\n\n"
        f"## Заметка для сценариста\n\n{card.scriptwriter_note}\n"
    )


async def archive_case(
    *,
    brief: str,
    script: str,
    task_id: int,
    source: str,
    case_date: date | None = None,
    video_id: int | None = None,
) -> Path:
    """Generate a case card from an approved task and write it to cases/.

    Returns the path of the written file.
    """
    case_date = case_date or date.today()
    prompt = (
        _PROMPT_TEMPLATE
        .replace("{brief}", brief)
        .replace("{script}", script)
        .replace("{date}", case_date.isoformat())
        .replace("{task_id}", str(task_id))
        .replace("{source}", source)
    )
    logger.info("archivist: building card for task_id={}", task_id)
    raw = await complete(prompt, max_tokens=1024)
    data = parse_llm_json(raw)
    card = CaseCard(**data)
    card.slug = _sanitize_slug(card.slug)

    _CASES_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{case_date.isoformat()}-{card.slug}.md"
    path = _CASES_DIR / filename

    if path.exists():
        path = _CASES_DIR / f"{case_date.isoformat()}-{card.slug}-{task_id}.md"

    path.write_text(
        _render_markdown(card, case_date=case_date, task_id=task_id, source=source, video_id=video_id),
        encoding="utf-8",
    )
    try:
        display = path.relative_to(_REPO_ROOT)
    except ValueError:
        display = path
    logger.info("archivist: wrote case {}", display)
    return path
