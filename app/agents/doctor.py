"""Дежурный инженер панели: чат, куда кидают текст ошибки или её скрин.

Идея (созвон 25.08): ошибка в проде раньше означала часы ожидания, пока кто-то
зайдёт на сервер и разберётся. Теперь скрин или текст ошибки уходит агенту с
моделью через OpenRouter; агент смотрит упавшие задачи в базе, хронологию в
редисе и код — и при включённом ``doctor_allow_write`` чинит прямо на сервере:
правка файла → прогон тестов → перезапуск сервиса.

Защита от неудачной правки — git: перед первой правкой сессии делается снапшот
(на сервере репозиторий инициализируется сам, rsync-деплой ``.git`` не таскает),
откат — один вызов ``rollback_fix``. Правка зависимостей, миграций и деплой-
файлов через агента запрещена: они требуют пересборки образа руками.

Картинки уходят в vision-модель как base64-блоки — та же схема, что и в
``app.agents.llm.complete_with_images``.
"""
from __future__ import annotations

import asyncio
import base64
import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import aiohttp
from loguru import logger
from openai import AsyncOpenAI

from app.agents.llm import build_extra_body
from app.config import settings

# Корень проекта внутри контейнера (/app). Вынесено в константу, чтобы тесты
# могли подменить каталог и не таскать весь репозиторий.
PROJECT_ROOT = Path(__file__).resolve().parents[2]

_MAX_ANSWER_TOKENS = 4096
_READ_MAX_LINES = 400      # больше не отдаём за раз — бережём контекст и деньги
_SEARCH_MAX_HITS = 40
_LIST_MAX_ENTRIES = 200
_FILE_MAX_BYTES = 2 * 1024 * 1024
_HISTORY_MAX = 12          # хвост диалога, который пересылаем модели

# Каталоги, где искать бесполезно и долго: артефакты, кэши, медиа, секретные
# профили браузера.
_SKIP_DIRS = {
    ".git", ".venv", "venv", "__pycache__", "node_modules", ".pytest_cache",
    ".ruff_cache", ".mypy_cache", "test_output", "assets", "Референсы",
    ".browser-profile", ".playwright-mcp", ".obsidian-context", ".omc",
    "kontent_zavod.egg-info", "alembic",
}

# По коду ищем только в текстовых файлах — медиа и прочие бинарники пропускаем.
_TEXT_SUFFIXES = {
    ".py", ".md", ".txt", ".html", ".css", ".js", ".ts", ".json", ".toml",
    ".yaml", ".yml", ".sh", ".ini", ".cfg", ".env.example",
}

# Файлы, которые модели не показываем ни при каком пути: ключи и токены.
_SENSITIVE_NAMES = {".env", ".hf_tokens.json"}
_SENSITIVE_SUFFIXES = (".pem", ".key", ".p12", ".pfx")

# Что агенту править нельзя даже с write-доступом: смена зависимостей, миграций
# или самого способа деплоя требует пересборки образа и рук человека — изнутри
# контейнера это не поднять, а половинчатая правка роняет прод.
_WRITE_BLOCKED_NAMES = {
    "docker-compose.yml", "docker-compose.prod.yml", "dockerfile", "pyproject.toml",
    "push.sh", "bootstrap.sh",
}
_WRITE_BLOCKED_DIRS = {"alembic", "deploy", ".git"}

_DOCKER_SOCK = Path("/var/run/docker.sock")
# Панель живёт в сервисе app: его перезапуск рвёт текущий запрос. Задержка даёт
# ответу уйти в чат до того, как контейнер ляжет.
_APP_RESTART_DELAY_SEC = 15
_RESTART_TASKS: set[asyncio.Task] = set()
_TEST_TIMEOUT_SEC = 300

# Точка отката (sha снапшота перед первой правкой процесса). Живёт в памяти:
# перезапуск app её обнуляет, но откат неудачной правки нужен сразу, а не на
# следующий день.
_BASELINE: str | None = None

_SYSTEM_PROMPT = """\
Ты — дежурный инженер проекта «Контент-завод» (WTO). Тебе в чат панели пишут \
про ошибки на проде: текстом или скриншотом. Твоя работа — найти причину и \
предложить конкретную правку.

Что это за система:
- Telegram-бот (app/bot) + воркер очереди arq (app/queue) + эта панель на aiohttp.
- Пайплайны генерации роликов: app/pipelines (story, dialog, steps), агенты \
app/agents, монтаж app/montage, публикация app/publish.
- Провайдеры медиа: app/integrations (higgsfield_mcp, replicate, elevenlabs, \
fal). Типовые болезни: перегрузка провайдера («Service unavailable»), нехватка \
кредитов, таймауты опроса (poll_timeout), падение одной сцены роняет сборку.
- PostgreSQL (задачи, assets, scenes), Redis (ход работы задачи), MinIO (файлы).
- Стек крутится в docker compose: сервисы app, worker, postgres, redis, minio, \
remotion.

Твои инструменты только читают. Логи docker тебе недоступны — смотри ошибку \
задачи в базе и её хронологию в редисе; если без серверных логов не обойтись, \
прямо скажи, какую команду выполнить (например, docker compose logs worker \
--tail=200).

Бюджет и дисциплина расследования (это важнее всего остального):
- На один вопрос у тебя до {max_rounds} шагов с инструментами. Это много — \
не экономь их, но и не трать впустую.
- Ошибка конвейера расследуется строго по цепочке: recent_errors → task_log \
по номеру упавшей задачи → search_code по точной строке ошибки → read_file \
найденных файлов. Пока цепочка не пройдена, диагноза нет.
- НИКОГДА не проси у человека то, что можешь взять сам инструментами: текст \
ошибки задачи, её хронологию, код. Ответ «пришлите мне лог» после первого же \
инструмента — это провал работы. Просить человека можно, только когда \
инструменты исчерпаны или данных физически нет (например, нужны docker-логи).
- Часть данных недоступна — давай диагноз по найденному и честно помечай, \
что это гипотеза, а не молчи и не отмахивайся.

Как отвечать (по-русски, коротко и по делу):
1. ПРИЧИНА — одной-двумя фразами, что сломалось.
2. ГДЕ — файл и место в коде (покажи, что ты туда смотрел).
3. ЧТО СДЕЛАЛ — если есть инструмент apply_fix, чини сам: точечная правка → \
run_tests → restart_service. Если правки выключены или не уверен в диагнозе — \
дай патч текстом («было → стало»), применит человек.
4. ПРОВЕРКА — как убедиться, что починилось (тест, команда, повторный прогон).

Правила безопасной правки на живом сервере:
- Перед правкой обязательно прочитай файл через read_file: фрагмент old в \
apply_fix должен совпадать с файлом побуквенно, включая отступы.
- Меньше — лучше: одна правка лечит одну причину. Не рефактори попутно.
- После правки ВСЕГДА прогоняй run_tests. Красные тесты — чини ещё раз или \
откатывай (rollback_fix), недожатые правки на проде не оставляем.
- restart_service: «worker» перезапускается сразу, «app» — с задержкой 15 с, \
потому что чат живёт в нём и страница ляжет на полминуты.
- Миграции БД (alembic), зависимости (pyproject), docker-compose и Dockerfile \
не трогай никогда — скажи человеку, что править там.
- Перед финальным ответом покажи, что поменял, через show_diff.

Не выдумывай: если данных мало, сначала посмотри инструментами (ошибки задач, \
код), а если и этого мало — честно скажи, чего не хватает, и попроси прислать \
это следующим сообщением.
"""

# Модель иногда «сдаётся» после первого инструмента: отвечает просьбой прислать
# лог, хотя сама до него не дошла. Ловим такие ответы и пинаем продолжить —
# человеку пишем только когда инструменты реально исчерпаны.
_MAX_NUDGES = 2
_BAILOUT_RE = re.compile(
    r"(пришли\b|пришлите|пришлёте|скинь\b|скиньте|покажите|уточните|уточни\b|"
    r"не успел|не удалось докопаться|не хватает данных|недостаточно данных|обрезан)",
    re.IGNORECASE)
_NUDGE = (
    "Стоп. Ты просишь у человека данные, до которых можешь дойти сам. "
    "Продолжи расследование инструментами: task_log по номеру упавшей задачи, "
    "search_code по точной строке ошибки, read_file найденных файлов. "
    "Осталось шагов: {left}. Просить человека — только когда инструменты исчерпаны."
)

_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "recent_errors",
            "description": (
                "Последние задачи из базы, у которых есть текст ошибки или статус "
                "failed: id, название, статус, текст ошибки, время обновления. "
                "Начинай с него, если пользователь не назвал задачу."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "Сколько задач, по умолчанию 5, максимум 15"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "task_log",
            "description": (
                "Хронология работы по конкретной задаче из Redis: что и когда "
                "делал конвейер, включая шаг, на котором всё упало."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "integer", "description": "Номер задачи (#123)"},
                },
                "required": ["task_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": (
                "Прочитать файл проекта (путь относительно корня, например "
                "'app/pipelines/dialog.py'). Возвращает пронумерованные строки. "
                "Файлы с секретами (.env, ключи, токены) недоступны."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "offset": {"type": "integer", "description": "С какой строки (по умолчанию 1)"},
                    "limit": {"type": "integer", "description": f"Сколько строк (по умолчанию {_READ_MAX_LINES})"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_code",
            "description": (
                "Поиск регулярного выражения по исходникам проекта. Возвращает "
                "совпадения 'файл:строка: текст'. Каталоги с артефактами и медиа "
                "пропускаются."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Регулярное выражение, например 'poll_timeout'"},
                    "ignore_case": {"type": "boolean", "description": "По умолчанию true"},
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_dir",
            "description": "Список файлов каталога проекта (не рекурсивно). Путь относительно корня.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "По умолчанию '.' — корень проекта"},
                },
            },
        },
    },
]

# Инструменты починки на сервере. Отдаются модели только при включённом
# doctor_allow_write; в _run_tool та же проверка — вглубь, а не только в списке.
_WRITE_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "apply_fix",
            "description": (
                "Точечная правка файла: заменить фрагмент old на new. old должен "
                "встречаться в файле РОВНО один раз — бери его с окружающим "
                "контекстом из read_file. Перед первой правкой автоматически "
                "делается git-снапшот для отката. Новые файлы не создаются."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "old": {"type": "string", "description": "Точный фрагмент из файла, с отступами"},
                    "new": {"type": "string", "description": "На что заменить"},
                },
                "required": ["path", "old", "new"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_tests",
            "description": (
                "Прогнать pytest по tests/ после правки. Таймаут 5 минут. "
                "Красный прогон — повод чинить ещё или откатиться."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "restart_service",
            "description": (
                "Перезапустить сервис docker compose: 'worker' — сразу, 'app' — "
                "с задержкой 15 секунд (чат живёт в нём и на полминуты ляжет)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "service": {"type": "string", "enum": ["app", "worker"]},
                },
                "required": ["service"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "rollback_fix",
            "description": (
                "Откатить ВСЕ правки сессии к git-снапшоту и перезапустить "
                "сервисы. Используй, когда тесты красные и быстро не чинится."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "show_diff",
            "description": "Показать git diff накопленных правок сессии относительно снапшота.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


def _active_tools() -> list[dict[str, Any]]:
    if settings.doctor_allow_write:
        return _TOOLS + _WRITE_TOOLS
    return _TOOLS


def _client() -> AsyncOpenAI:
    return AsyncOpenAI(
        api_key=settings.openrouter_api_key,
        base_url=settings.openrouter_base_url,
        default_headers={
            "HTTP-Referer": settings.openrouter_referer,
            "X-Title": settings.openrouter_title,
        },
    )


def _doctor_model() -> str:
    return settings.doctor_model or settings.openrouter_model


_LLM_RETRIES = 3


async def _chat(ai: Any, **kwargs: Any) -> Any:
    """Один вызов модели с повторами. OpenRouter иногда отвечает транзиентным
    404 («No endpoints found matching your data policy») — через минуту тот же
    запрос проходит. Без повтора вся диагностика умирала от одного такого чиха.
    """
    last: Exception | None = None
    for attempt in range(1, _LLM_RETRIES + 1):
        try:
            resp = await ai.chat.completions.create(**kwargs)
        except Exception as exc:
            last = exc
        else:
            if resp.choices:
                return resp
            # Отказ OpenRouter приходит в поле error при пустых choices — без
            # проверки снаружи это выглядело бы как мусорный AttributeError.
            error = getattr(resp, "error", None) or {}
            msg_err = error.get("message") if isinstance(error, dict) else str(error)
            last = RuntimeError(f"модель не ответила: {msg_err or resp}")
        if attempt < _LLM_RETRIES:
            logger.warning("doctor: вызов модели не удался (попытка {}/{}): {}",
                           attempt, _LLM_RETRIES, last)
            await asyncio.sleep(1.0 * attempt)
    raise last or RuntimeError("модель не ответила")


# ---------- инструменты ----------

async def _tool_recent_errors(limit: int = 5) -> str:
    from sqlalchemy import select

    from app.db.models import Task
    from app.db.session import get_session

    limit = max(1, min(int(limit or 5), 15))
    async with get_session() as session:
        rows = (await session.execute(
            select(Task)
            .where(Task.error.isnot(None))
            .order_by(Task.updated_at.desc())
            .limit(limit)
        )).scalars().all()
    if not rows:
        return "задач с ошибками нет"
    out = []
    for t in rows:
        when = t.updated_at.strftime("%d.%m %H:%M") if t.updated_at else "?"
        error = (t.error or "")[:500]
        out.append(f"#{t.id} [{t.status.value}] «{t.title[:60]}» ({when})\n  ошибка: {error}")
    return "\n".join(out)


async def _tool_task_log(task_id: int) -> str:
    from datetime import datetime

    from app.publish.progress import task_log

    entries = await task_log(int(task_id))
    if not entries:
        return f"по задаче #{task_id} хронология пуста (старше недели не живёт)"
    lines = []
    for e in entries[-30:]:
        try:
            when = datetime.fromtimestamp(int(e.get("t", 0))).strftime("%d.%m %H:%M:%S")
        except (TypeError, ValueError, OSError):
            when = "?"
        lines.append(f"{when}  {e.get('text', '')}")
    return "\n".join(lines)


def _safe_path(raw: str) -> Path:
    """Путь от модели → файл внутри проекта. Секреты и выход за корень запрещены."""
    rel = str(raw or "").strip().lstrip("/")
    if not rel:
        raise ValueError("пустой путь")
    path = (PROJECT_ROOT / rel).resolve()
    if not path.is_relative_to(PROJECT_ROOT):
        raise ValueError("путь выходит за пределы проекта")
    name = path.name.lower()
    if name in _SENSITIVE_NAMES or name.endswith(_SENSITIVE_SUFFIXES):
        raise ValueError("файл с секретами модели не показываем")
    return path


def _tool_read_file(path: str, offset: int = 1, limit: int = _READ_MAX_LINES) -> str:
    file = _safe_path(path)
    if not file.is_file():
        return f"нет такого файла: {path}"
    if file.stat().st_size > _FILE_MAX_BYTES:
        return f"файл {path} больше {_FILE_MAX_BYTES // 1024**2} МБ — читай кусками через поиск"
    try:
        lines = file.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        return f"не прочиталось: {exc}"
    offset = max(1, int(offset or 1))
    limit = max(1, min(int(limit or _READ_MAX_LINES), _READ_MAX_LINES))
    chunk = lines[offset - 1: offset - 1 + limit]
    body = "\n".join(f"{offset + i:>5}|{line}" for i, line in enumerate(chunk))
    tail = "" if offset - 1 + len(chunk) >= len(lines) else f"\n… ещё {len(lines) - offset + 1 - len(chunk)} строк"
    return f"{file.relative_to(PROJECT_ROOT)} ({len(lines)} строк)\n{body}{tail}"


def _tool_search_code(pattern: str, ignore_case: bool = True) -> str:
    try:
        rx = re.compile(pattern, re.IGNORECASE if ignore_case else 0)
    except re.error as exc:
        return f"плохое регулярное выражение: {exc}"
    hits: list[str] = []
    truncated = False
    for file in sorted(PROJECT_ROOT.rglob("*")):
        if len(hits) >= _SEARCH_MAX_HITS:
            truncated = True
            break
        if not file.is_file() or file.suffix not in _TEXT_SUFFIXES:
            continue
        rel_parts = file.relative_to(PROJECT_ROOT).parts
        if any(part in _SKIP_DIRS for part in rel_parts):
            continue
        if file.name in _SENSITIVE_NAMES or file.name.lower().endswith(_SENSITIVE_SUFFIXES):
            continue
        try:
            with file.open(encoding="utf-8", errors="replace") as fh:
                for lineno, line in enumerate(fh, 1):
                    if rx.search(line):
                        hits.append(f"{file.relative_to(PROJECT_ROOT)}:{lineno}: {line.strip()[:160]}")
                        if len(hits) >= _SEARCH_MAX_HITS:
                            truncated = True
                            break
        except OSError:
            continue
    if not hits:
        return "совпадений нет"
    tail = f"\n… показаны первые {_SEARCH_MAX_HITS} совпадений, уточни запрос" if truncated else ""
    return "\n".join(hits) + tail


def _tool_list_dir(path: str = ".") -> str:
    folder = _safe_path(path or ".")
    if not folder.is_dir():
        return f"нет такого каталога: {path}"
    entries = []
    for item in sorted(folder.iterdir(), key=lambda p: (p.is_file(), p.name)):
        if len(entries) >= _LIST_MAX_ENTRIES:
            entries.append("…")
            break
        mark = "/" if item.is_dir() else ""
        entries.append(f"{item.name}{mark}")
    return "\n".join(entries) or "(пусто)"


# ---------- git: снапшот и откат ----------

async def _git(*args: str) -> tuple[int, str]:
    """git в корне проекта. safe.directory: каталог на сервере принадлежит
    deploy-пользователю, а контейнер ходит рутом — без этого git молчит."""
    proc = await asyncio.create_subprocess_exec(
        "git", "-c", f"safe.directory={PROJECT_ROOT}",
        "-c", "user.email=doctor@kontent-zavod.local", "-c", "user.name=Doctor",
        *args,
        cwd=PROJECT_ROOT,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    out, _ = await proc.communicate()
    return proc.returncode or 0, out.decode("utf-8", "replace")


async def _git_fix_ownership() -> None:
    """Вернуть .git владельцу каталога после рутовых операций.

    Деплой теперь git-based: push на сервер идёт от имени deploy-пользователя,
    а коммиты Доктора пишет рут контейнера. Если не вернуть права, после первой
    же починки push упадёт на невозможности записать объекты.
    """
    import os

    git_dir = PROJECT_ROOT / ".git"
    if os.geteuid() != 0 or not git_dir.is_dir():
        return
    try:
        st = PROJECT_ROOT.stat()
        proc = await asyncio.create_subprocess_exec(
            "chown", "-R", f"{st.st_uid}:{st.st_gid}", str(git_dir))
        await proc.wait()
    except OSError as exc:
        logger.warning("doctor: не смог вернуть права на .git: {}", exc)


async def _git_snapshot() -> str:
    """Точка отката перед первой правкой процесса.

    Деплой у нас — rsync без .git, поэтому на сервере репозитория нет: при
    первом вызове инициализируем его сами. Откат без снапшота невозможен, поэтому
    сбой здесь — стоп-сигнал для apply_fix.
    """
    global _BASELINE
    if _BASELINE:
        return _BASELINE
    code, _ = await _git("rev-parse", "--is-inside-work-tree")
    if code != 0:
        code, out = await _git("init", "-b", "main")
        if code != 0:
            raise RuntimeError(f"git init не удался: {out[:200]}")
    await _git("add", "-A")
    await _git("commit", "-m", "doctor: снапшот перед правками", "--allow-empty")
    code, out = await _git("rev-parse", "HEAD")
    if code != 0:
        raise RuntimeError(f"git-снапшот не удался: {out[:200]}")
    await _git_fix_ownership()
    _BASELINE = out.strip()
    logger.info("doctor: git-снапшот {}", _BASELINE[:8])
    return _BASELINE


# ---------- перезапуск сервисов через сокет Docker (без CLI в образе) ----------

async def _docker_restart(service: str) -> str:
    if not _DOCKER_SOCK.exists():
        return ("docker-сокет не примонтирован в контейнер — перезапуск из чата "
                "недоступен. Руками на сервере: docker compose restart " + service)
    try:
        conn = aiohttp.UnixConnector(path=str(_DOCKER_SOCK))
        async with aiohttp.ClientSession(connector=conn) as s:
            async with s.get("http://localhost/containers/json") as resp:
                if resp.status != 200:
                    return f"docker API ответил {resp.status}"
                containers = await resp.json()
            target = None
            for c in containers:
                labels = c.get("Labels") or {}
                if labels.get("com.docker.compose.service") == service:
                    target = c["Id"]
                    break
            if target is None:  # старые контейнеры без лейблов — по имени
                for c in containers:
                    if any(f"-{service}-" in n for n in (c.get("Names") or [])):
                        target = c["Id"]
                        break
            if target is None:
                return f"контейнер сервиса {service} не найден среди запущенных"
            async with s.post(f"http://localhost/v1.43/containers/{target}/restart") as resp:
                if resp.status != 204:
                    body = await resp.text()
                    return f"docker restart вернул {resp.status}: {body[:200]}"
    except Exception as exc:  # noqa: BLE001 — сеть до сокета не должна ронять чат
        return f"docker недоступен: {str(exc)[:200]}"
    logger.info("doctor: сервис {} перезапущен", service)
    return f"сервис {service} перезапущен"


async def _delayed_app_restart() -> None:
    await asyncio.sleep(_APP_RESTART_DELAY_SEC)
    await _docker_restart("app")


def _schedule_app_restart() -> str:
    task = asyncio.create_task(_delayed_app_restart())
    _RESTART_TASKS.add(task)
    task.add_done_callback(_RESTART_TASKS.discard)
    return (f"app перезапустится через {_APP_RESTART_DELAY_SEC} с — страница "
            "ляжет на полминуты, потом её надо обновить")


# ---------- инструменты починки ----------

async def _tool_apply_fix(path: str, old: str, new: str) -> str:
    if not old:
        return "пустой фрагмент old — нечего заменять"
    try:
        file = _safe_path(path)
    except ValueError as exc:
        return str(exc)
    rel = file.relative_to(PROJECT_ROOT)
    if file.name.lower() in _WRITE_BLOCKED_NAMES or rel.parts[0] in _WRITE_BLOCKED_DIRS:
        return (f"{rel} через доктора не правим: зависимости, миграции и деплой "
                "требуют пересборки образа руками. Опиши правку текстом.")
    if not file.is_file():
        return f"нет такого файла: {path} (новые файлы доктор не создаёт — только правит)"
    if file.suffix not in _TEXT_SUFFIXES:
        return "правим только текстовые файлы с кодом"
    if file.stat().st_size > _FILE_MAX_BYTES:
        return f"файл больше {_FILE_MAX_BYTES // 1024**2} МБ — такие не правим"
    text = file.read_text(encoding="utf-8", errors="replace")
    count = text.count(old)
    if count == 0:
        return ("фрагмент не найден. Перечитай файл через read_file — отступы "
                "и кавычки должны совпадать побуквенно")
    if count > 1:
        return f"фрагмент встречается {count} раза — добавь строк контекста, чтобы совпадение было одно"
    await _git_snapshot()
    file.write_text(text.replace(old, new, 1), encoding="utf-8")
    # Правка сразу коммитится: деплой (git push на сервер) отказывается трогать
    # «грязный» worktree, а с коммитом сервер всегда чистый. Откат —
    # reset --hard до снапшота, коммиты тоже сбрасываются.
    await _git("add", "--", str(rel))
    code, out = await _git("commit", "-m", f"doctor: правка {rel}")
    if code != 0:
        return f"файл поправил, но коммит не удался: {out[:200]} — скажи человеку"
    await _git_fix_ownership()
    logger.info("doctor: правка {} ({} → {} символов), закоммичено", rel, len(old), len(new))
    return f"{rel} обновлён и закоммичен на сервере. Дальше: run_tests, потом restart_service. Откат — rollback_fix."


async def _tool_run_tests() -> str:
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "pytest", "tests/", "-x", "-q",
            cwd=PROJECT_ROOT,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    except OSError as exc:
        return f"pytest не запустился: {exc}"
    try:
        async with asyncio.timeout(_TEST_TIMEOUT_SEC):
            out, _ = await proc.communicate()
    except TimeoutError:
        proc.kill()
        return f"тесты не уложились в {_TEST_TIMEOUT_SEC} с — процесс убит, разбирайся узким тестом"
    text = out.decode("utf-8", "replace")
    status = "ЗЕЛЁНЫЕ" if proc.returncode == 0 else f"КРАСНЫЕ (код {proc.returncode})"
    return f"pytest: {status}\n{text[-3500:]}"


async def _tool_restart_service(service: str) -> str:
    service = (service or "").strip()
    if service not in ("app", "worker"):
        return "перезапускать можно только app или worker"
    if service == "app":
        return _schedule_app_restart()
    return await _docker_restart("worker")


async def _tool_rollback() -> str:
    if not _BASELINE:
        return "снапшота нет — в этой сессии правок ещё не было"
    code, out = await _git("reset", "--hard", _BASELINE)
    if code != 0:
        return f"git reset не удался: {out[:300]}"
    await _git_fix_ownership()
    logger.warning("doctor: откат к снапшоту {}", _BASELINE[:8])
    await _docker_restart("worker")
    app_note = _schedule_app_restart()
    return f"Откатил все правки к снапшоту {_BASELINE[:8]}. worker перезапущен; {app_note}."


async def _tool_show_diff() -> str:
    if not _BASELINE:
        return "правок не было — diff пуст"
    _, stat = await _git("diff", _BASELINE, "--stat")
    _, full = await _git("diff", _BASELINE)
    return (stat.strip() + "\n" + full[:3000]).strip() or "diff пуст"


_WRITE_DISABLED = "правки выключены (DOCTOR_ALLOW_WRITE=false) — дай патч текстом"


async def _run_tool(name: str, args: dict[str, Any]) -> str:
    """Выполнить инструмент, не роняя диалог: ошибка уходит модели как результат."""
    try:
        if name == "recent_errors":
            return await _tool_recent_errors(int(args.get("limit") or 5))
        if name == "task_log":
            return await _tool_task_log(int(args["task_id"]))
        if name == "read_file":
            return await asyncio.to_thread(
                _tool_read_file, str(args.get("path", "")),
                int(args.get("offset") or 1), int(args.get("limit") or _READ_MAX_LINES))
        if name == "search_code":
            return await asyncio.to_thread(
                _tool_search_code, str(args.get("pattern", "")),
                bool(args.get("ignore_case", True)))
        if name == "list_dir":
            return await asyncio.to_thread(_tool_list_dir, str(args.get("path", ".")))
        # Дальше — инструменты починки. Проверка здесь, а не только в списке
        # инструментов: модель может позвать их и по памяти.
        if not settings.doctor_allow_write:
            return _WRITE_DISABLED
        if name == "apply_fix":
            return await _tool_apply_fix(
                str(args.get("path", "")), str(args.get("old", "")), str(args.get("new", "")))
        if name == "run_tests":
            return await _tool_run_tests()
        if name == "restart_service":
            return await _tool_restart_service(str(args.get("service", "")))
        if name == "rollback_fix":
            return await _tool_rollback()
        if name == "show_diff":
            return await _tool_show_diff()
        return f"неизвестный инструмент: {name}"
    except (ValueError, KeyError) as exc:
        return f"инструмент отклонил аргументы: {exc}"
    except Exception as exc:  # noqa: BLE001 — сбой базы/редиса не должен ронять чат
        logger.warning("doctor: инструмент {} упал: {}", name, exc)
        return f"инструмент {name} недоступен: {str(exc)[:200]}"


# ---------- главный цикл ----------

def _sanitize_history(history: Sequence[dict[str, Any]] | None) -> list[dict[str, str]]:
    """Хвост диалога от страницы: только текст, только user/assistant.

    Картинки из истории выкидываем — таскать старые скрины в каждый запрос
    дорого и бессмысленно; свежий скрин едет в последнем сообщении.
    """
    out: list[dict[str, str]] = []
    for item in (history or [])[-_HISTORY_MAX:]:
        role = item.get("role")
        content = item.get("content")
        if role in ("user", "assistant") and isinstance(content, str) and content.strip():
            out.append({"role": role, "content": content[:4000]})
    return out


def _image_block(data: bytes, mime: str = "image/jpeg") -> dict[str, Any]:
    b64 = base64.b64encode(data).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}


async def diagnose(
    message: str,
    images: Sequence[tuple[bytes, str]] = (),
    history: Sequence[dict[str, Any]] | None = None,
    *,
    client: AsyncOpenAI | None = None,
) -> dict[str, Any]:
    """Вопрос (+ скрины) → диагноз. Возвращает answer, список использованных
    инструментов и имя модели — страница показывает это под ответом.

    ``images`` — пары (байты, mime). Клиент подменяется в тестах.
    """
    if not settings.openrouter_api_key:
        raise RuntimeError("OPENROUTER_API_KEY не задан — диагносту не к кому обратиться")

    model = _doctor_model()
    max_rounds = max(1, settings.doctor_max_rounds)
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": _SYSTEM_PROMPT.format(max_rounds=max_rounds)}]
    messages.extend(_sanitize_history(history))

    if images:
        content: list[dict[str, Any]] = [{"type": "text", "text": message}]
        content.extend(_image_block(data, mime) for data, mime in images)
        messages.append({"role": "user", "content": content})
    else:
        messages.append({"role": "user", "content": message})

    ai = client or _client()
    used: list[str] = []
    tools = _active_tools()
    nudges_left = _MAX_NUDGES

    for _round in range(max_rounds):
        resp = await _chat(ai, model=model, messages=messages, tools=tools,
                           max_tokens=_MAX_ANSWER_TOKENS,
                           extra_body=build_extra_body())
        msg = resp.choices[0].message
        if not msg.tool_calls:
            answer = (msg.content or "").strip()
            # Ранняя сдача: просит прислать то, что может взять сам, а шаги ещё
            # есть. Пинаем продолжить, но не больше пары раз за вопрос.
            if (nudges_left and answer and len(used) < 3
                    and _round + 1 < max_rounds and _BAILOUT_RE.search(answer)):
                nudges_left -= 1
                logger.info(
                    "doctor: ранняя сдача после {} инструментов — пинаю копать дальше",
                    len(used))
                messages.append({"role": "assistant", "content": answer})
                messages.append({
                    "role": "user",
                    "content": _NUDGE.format(left=max_rounds - _round - 1),
                })
                continue
            return {"answer": answer, "tools": used, "model": model}

        messages.append({
            "role": "assistant",
            "content": msg.content or "",
            "tool_calls": [tc.model_dump() for tc in msg.tool_calls],
        })
        for call in msg.tool_calls:
            try:
                args = json.loads(call.function.arguments or "{}")
            except ValueError:
                args = {}
            used.append(call.function.name)
            logger.info("doctor: инструмент {}({})", call.function.name,
                        json.dumps(args, ensure_ascii=False)[:120])
            result = await _run_tool(call.function.name, args)
            messages.append({"role": "tool", "tool_call_id": call.id, "content": result})

    # Круги закончились, а модель всё ещё зовёт инструменты — просим итог без них.
    resp = await _chat(ai, model=model, messages=messages,
                       max_tokens=_MAX_ANSWER_TOKENS,
                       extra_body=build_extra_body())
    answer = (resp.choices[0].message.content or "").strip()
    if not answer:
        seen = ", ".join(used) if used else "инструменты не вызывались"
        answer = (f"Не успел докопаться за {max_rounds} шагов ({seen}). "
                  "Уточни вопрос или пришли лог — продолжу.")
    return {"answer": answer, "tools": used, "model": model}
