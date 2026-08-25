"""Read-only live dashboard for the content factory.

Serves a single auto-refreshing HTML page plus a JSON endpoint that reports
the real state of recent tasks. Fine-grained pipeline stages are *inferred*
from which assets already exist for a task (no schema change needed):

    script    -> Сценарий (Scriptwriter)
    scene_plan-> Раскадровка (Storyboard + Editor)
    broll     -> Фоны (Illustrator)
    voice     -> Озвучка (ElevenLabs)
    avatar    -> Видео (Higgsfield)
    render    -> Сборка (ffmpeg)
    qc_report -> QC

Runs in the bot process alongside polling. Bound to an internal port that is
published by docker-compose. If ``DASHBOARD_TOKEN`` is set, every request must
carry ``?token=<token>``.
"""
from __future__ import annotations

import asyncio
import mimetypes
import os
import re
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from aiohttp import web
from loguru import logger
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.config import settings
from app.db.models import Asset, AssetKind, RefItem, SceneStatus, Task, TaskStatus
from app.db.session import get_session
from app.publish.progress import last_notes, task_log
from app.storage.s3 import storage

# (label, asset kind that marks the stage complete) — pipeline order.
STAGES: list[tuple[str, AssetKind]] = [
    ("Сценарий", AssetKind.script),
    ("Раскадровка", AssetKind.scene_plan),
    ("Фоны", AssetKind.broll),
    ("Озвучка", AssetKind.voice),
    ("Видео", AssetKind.avatar),
    ("Сборка", AssetKind.render),
    ("QC", AssetKind.qc_report),
]

_TERMINAL = {
    TaskStatus.review,
    TaskStatus.approved,
    TaskStatus.rejected,
    TaskStatus.published,
}


_FORMAT_LABEL = {"story": "Закадровый голос", "dialog": "Диалог двух героев"}


def _task_to_dict(task: Task, note: str = "") -> dict:
    kinds = {a.kind for a in task.assets}
    scenes_total = len(task.scenes)
    scenes_done = sum(1 for s in task.scenes if s.status == SceneStatus.done)

    # Этап, который конвейер вообще не использует, помечаем пропущенным, а не
    # активным: у talking-head нет фонов, у монтажа — сценария. Признак —
    # какой-то из последующих этапов уже готов.
    done_flags = [kind in kinds for _, kind in STAGES]
    skipped = [
        not done and any(done_flags[j] for j in range(i + 1, len(STAGES)))
        for i, done in enumerate(done_flags)
    ]

    stages: list[dict] = []
    active_assigned = False
    running = task.status == TaskStatus.in_progress
    for i, (label, _kind) in enumerate(STAGES):
        done = done_flags[i]
        active = False
        if (
            not done
            and not skipped[i]
            and not active_assigned
            and (running or task.status == TaskStatus.failed)
        ):
            active = True
            active_assigned = True
        stages.append({"name": label, "done": done, "active": active, "skipped": skipped[i]})

    # Настоящий прогресс — снятые сцены, а не пройденные типы этапов. Заказчик
    # поймал ровно это: ролик на восьмой сцене из восьми, а панель показывала
    # «3 из 7», потому что три этапа этому формату вообще не нужны.
    plan_total = 0
    for a in task.assets:
        if a.kind == AssetKind.script:
            meta = a.meta_json or {}
            plan_total = int(meta.get("turns") or meta.get("shots") or 0)
    plan_done = sum(1 for a in task.assets if a.kind in (AssetKind.avatar, AssetKind.broll))
    plan_done = min(plan_done, plan_total) if plan_total else plan_done

    active = next((s for s in stages if s["active"]), None)
    # Задача, замершая на согласовании сценария, ничего не «делает» — но на
    # панели должно быть видно, что ждут именно человека, а не сборку.
    waiting = "Ждёт «Снимаем»" if task.status == TaskStatus.script_review else ""
    author = getattr(task.creator, "username", None) or f"id{getattr(task.creator, 'tg_id', '')}"
    fmt = task.video_format.value if task.video_format else ""

    return {
        "id": task.id,
        "title": task.title,
        "kind": task.kind.value,
        "status": task.status.value,
        "author": author,
        "format": fmt,
        "format_label": _FORMAT_LABEL.get(fmt, "—"),
        "stage_current": active["name"] if active else waiting,
        # Этапы, которые формату не нужны, из знаменателя убираем: иначе «3 из 7»
        # у диалога выглядит как треть пути, хотя пройдено уже всё, что нужно.
        "stage_done": sum(1 for s in stages if s["done"]),
        "stage_total": sum(1 for s in stages if not s["skipped"]),
        "plan_done": plan_done,
        "plan_total": plan_total,
        "note": note,
        "script_approved": task.script_approved,
        "error": task.error,
        "qc_passed": task.qc_passed,
        "qc_score": task.qc_score,
        "scenes_total": scenes_total,
        "scenes_done": scenes_done,
        "created_at": task.created_at.isoformat() if task.created_at else None,
        "updated_at": task.updated_at.isoformat() if task.updated_at else None,
        "stages": stages,
    }


_BAL_CACHE: dict[str, object] = {"at": 0.0, "items": []}
_BAL_TTL = 60.0        # счета живут медленно, дёргать их каждые две секунды незачем


async def _balances_cached() -> list[dict]:
    import time

    from app.integrations.balances import all_balances

    if time.time() - float(_BAL_CACHE["at"]) < _BAL_TTL:
        return list(_BAL_CACHE["items"])          # type: ignore[arg-type]
    try:
        items = [{"name": b.name, "value": b.value, "detail": b.detail,
                  "ok": b.ok, "link": b.link, "extra": getattr(b, "extra", "")}
                 for b in await all_balances()]
    except Exception as exc:  # noqa: BLE001 — панель не должна падать из-за счетов
        logger.warning("dashboard: остатки не получены: {}", exc)
        return list(_BAL_CACHE["items"])          # type: ignore[arg-type]
    _BAL_CACHE.update({"at": time.time(), "items": items})
    return items


async def _status_payload() -> dict:
    async with get_session() as session:
        stmt = (
            select(Task)
            .options(selectinload(Task.assets), selectinload(Task.scenes),
                     selectinload(Task.creator))
            .order_by(Task.updated_at.desc())
            .limit(15)
        )
        tasks = (await session.execute(stmt)).scalars().all()

    notes = await last_notes([t.id for t in tasks])
    items = [_task_to_dict(t, notes.get(t.id, "")) for t in tasks]
    summary: dict[str, int] = {}
    for it in items:
        summary[it["status"]] = summary.get(it["status"], 0) + 1
    return {"tasks": items, "summary": summary, "stage_names": [s[0] for s in STAGES],
            "balances": await _balances_cached(), "stats": await _stats()}


async def _stats() -> dict:
    """Сколько сделано: за сегодня, за неделю и всего готовых роликов."""
    day = datetime.now(UTC) - timedelta(days=1)
    week = datetime.now(UTC) - timedelta(days=7)
    async with get_session() as session:
        total = (await session.execute(
            select(func.count(Task.id)))).scalar_one()
        today = (await session.execute(
            select(func.count(Task.id)).where(Task.created_at >= day))).scalar_one()
        in_week = (await session.execute(
            select(func.count(Task.id)).where(Task.created_at >= week))).scalar_one()
        ready = (await session.execute(
            select(func.count(func.distinct(Asset.task_id)))
            .where(Asset.kind == AssetKind.render))).scalar_one()
        failed = (await session.execute(
            select(func.count(Task.id)).where(Task.status == TaskStatus.failed))).scalar_one()
        cancelled = (await session.execute(
            select(func.count(Task.id)).where(Task.status == TaskStatus.rejected))).scalar_one()
        # То же за 7 дней — для процента успеха, чтобы ранние опыты не тянули
        # цифру вниз годами.
        week_task_ids = select(Task.id).where(Task.created_at >= week)
        ready_week = (await session.execute(
            select(func.count(func.distinct(Asset.task_id)))
            .where(Asset.kind == AssetKind.render)
            .where(Asset.task_id.in_(week_task_ids)))).scalar_one()
        failed_week = (await session.execute(
            select(func.count(Task.id))
            .where(Task.status == TaskStatus.failed)
            .where(Task.created_at >= week))).scalar_one()

    # «Успех» — доля доведённых до ролика среди тех, где сборка вообще шла до
    # конца. Отменённые человеком в счёт не идут: это решение автора, а не сбой
    # завода (заказчик увидел 13% и справедливо не понял, что это значит).
    finished_week = int(ready_week) + int(failed_week)
    return {"tasks_total": int(total), "tasks_day": int(today),
            "tasks_week": int(in_week), "videos_ready": int(ready),
            "failed": int(failed), "cancelled": int(cancelled),
            "ready_week": int(ready_week), "finished_week": finished_week,
            "success_pct": round(int(ready_week) / finished_week * 100) if finished_week else None}


# Что означает каждый записанный актив — человеческим языком.
_ASSET_LABEL = {
    AssetKind.script: "Сценарий",
    AssetKind.scene_plan: "Раскадровка",
    AssetKind.broll: "Кадр снят",
    AssetKind.voice: "Озвучка",
    AssetKind.avatar: "Сцена снята",
    AssetKind.render: "Ролик собран",
    AssetKind.qc_report: "Проверка качества",
    AssetKind.source_text: "Задание",
    AssetKind.source_audio: "Голосовое от автора",
    AssetKind.source_video: "Видео от автора",
    AssetKind.cover: "Обложка",
}


def _asset_detail(asset: Asset) -> str:
    """Короткая расшифровка: что именно в этом шаге сделано."""
    meta = asset.meta_json or {}
    bits = []
    if meta.get("shots"):
        bits.append(f"{meta['shots']} планов")
    if meta.get("turns"):
        bits.append(f"{meta['turns']} реплик")
    if meta.get("turn") is not None:
        who = {"owner": "владелец", "manager": "представитель"}.get(str(meta.get("who")), "")
        bits.append(f"реплика {int(meta['turn']) + 1}{f' · {who}' if who else ''}")
    if meta.get("idx") is not None:
        bits.append(f"план {int(meta['idx']) + 1}")
    if meta.get("duration_sec"):
        bits.append(f"{float(meta['duration_sec']):.0f} сек")
    if meta.get("size_bytes"):
        bits.append(f"{int(meta['size_bytes']) / 1024 / 1024:.0f} МБ")
    return " · ".join(bits)


async def _task_detail(task_id: int) -> dict | None:
    """Подробности по одной задаче: задание, хронология шагов, история строк."""
    async with get_session() as session:
        task = (await session.execute(
            select(Task)
            .options(selectinload(Task.assets), selectinload(Task.scenes),
                     selectinload(Task.creator))
            .where(Task.id == task_id)
        )).scalar_one_or_none()
        if task is None:
            return None

        steps = [
            {"at": a.created_at.isoformat() if a.created_at else None,
             "name": _ASSET_LABEL.get(a.kind, a.kind.value),
             "detail": _asset_detail(a)}
            for a in sorted(task.assets, key=lambda a: (a.created_at, a.id))
        ]
        base = _task_to_dict(task, (await last_notes([task_id])).get(task_id, ""))

    # Сколько задача реально в работе. Строка задачи меняется только на смене
    # статуса, поэтому по ней время не посчитать: у идущей задачи берём «сейчас»,
    # у законченной — время последнего шага.
    started = task.created_at
    if task.status == TaskStatus.in_progress:
        finished = datetime.now(UTC)
    else:
        last_step = max((a.created_at for a in task.assets), default=None)
        finished = last_step or task.updated_at

    base.update({
        "brief": (task.brief_text or "")[:900],
        "steps": steps,
        "log": await task_log(task_id),
        "seconds": int((finished - started).total_seconds()) if started and finished else None,
    })
    return base


async def _handle_task(request: web.Request) -> web.Response:
    if not _check_token(request):
        return web.json_response({"error": "unauthorized"}, status=401)
    try:
        task_id = int(request.match_info["task_id"])
    except (KeyError, ValueError):
        return web.json_response({"error": "bad_id"}, status=400)
    try:
        payload = await _task_detail(task_id)
    except Exception as exc:  # noqa: BLE001 — панель не должна ронять бота
        logger.warning("dashboard: подробности #{} не собрались: {}", task_id, exc)
        return web.json_response({"error": "db_unavailable"}, status=503)
    if payload is None:
        return web.json_response({"error": "not_found"}, status=404)
    return web.json_response(payload)


def _check_token(request: web.Request) -> bool:
    token = settings.dashboard_token
    if not token:
        return True
    return request.query.get("token") == token


async def _handle_status(request: web.Request) -> web.Response:
    if not _check_token(request):
        return web.json_response({"error": "unauthorized"}, status=401)
    try:
        payload = await _status_payload()
    except Exception as exc:  # noqa: BLE001 — dashboard must never crash the bot
        logger.warning("dashboard: status query failed: {}", exc)
        return web.json_response({"error": "db_unavailable"}, status=503)
    return web.json_response(payload)


_PAGE_PATH = Path(__file__).with_name("dashboard_page.html")
# Схема оркестрации: та же страница, что лежит в docs/ для показа заказчику.
# Отдаём её с сервера, иначе её fetch('/api/status') уходит в file:// и живые
# данные молча не подхватываются — страница выглядит вечной демонстрацией.
_ORCH_PATH = Path(__file__).resolve().parents[2] / "docs" / "orchestration.html"


def _page_html() -> str:
    try:
        html = _PAGE_PATH.read_text(encoding="utf-8")
    except OSError:
        return _INDEX_HTML
    if settings.dashboard_token:
        # Ссылка на «Доктора» должна нести токен, иначе переход из панели
        # упирается в 401.
        html = html.replace('href="/doctor"', f'href="/doctor?token={settings.dashboard_token}"')
    return html


def _orch_html() -> str | None:
    try:
        html = _ORCH_PATH.read_text(encoding="utf-8")
    except OSError:
        return None
    if settings.dashboard_token:
        html = html.replace("fetch('/api/status')", f"fetch('/api/status?token={settings.dashboard_token}')")
        html = html.replace('href="/doctor"', f'href="/doctor?token={settings.dashboard_token}"')
    return html


async def _handle_index(request: web.Request) -> web.Response:
    if not _check_token(request):
        return web.Response(text="unauthorized", status=401)
    html = _orch_html()
    if html is None:
        logger.warning("dashboard: {} не найден, отдаю таблицу задач", _ORCH_PATH)
        html = _page_html()
    return web.Response(text=html, content_type="text/html")


async def _handle_tasks(request: web.Request) -> web.Response:
    """Прежний табличный дашборд — остался по отдельному адресу."""
    if not _check_token(request):
        return web.Response(text="unauthorized", status=401)
    return web.Response(text=_page_html(), content_type="text/html")


async def _handle_health(request: web.Request) -> web.Response:
    return web.json_response({"ok": True})


# ---------- Вкладка «Доктор»: чат с агентом-диагностом ----------
# Созвон 25.08: ошибка на проде больше не означает часы ожидания — сюда кидают
# текст или скрин, агент через OpenRouter смотрит ошибки задач и код (только
# чтение) и отвечает причиной с готовым патчем. Применяет правку человек.

_DOCTOR_PAGE_PATH = Path(__file__).with_name("doctor_page.html")
# Скрины с телефона бывают по 30+ МБ; vision-модели OpenRouter капают вложения
# около 10 МБ, поэтому сверх этого даже не начинаем.
_DOCTOR_IMG_MAX_BYTES = 20 * 1024 * 1024
# Один вопрос гоняет инструменты до doctor_max_rounds кругов, а run_tests
# внутри сам может идти до пяти минут — держим запас на полный цикл
# «диагноз → правка → тесты», но не вечность: страница показывает секундомер.
_DOCTOR_TIMEOUT_SEC = 600


def _check_doctor_token(request: web.Request) -> bool:
    """Отдельный токен диагноста; пустой — действует токен панели."""
    token = settings.doctor_token or settings.dashboard_token
    if not token:
        return True
    return request.query.get("token") == token


async def _handle_doctor_page(request: web.Request) -> web.Response:
    if not _check_doctor_token(request):
        return web.Response(text="unauthorized", status=401)
    try:
        html = _DOCTOR_PAGE_PATH.read_text(encoding="utf-8")
    except OSError:
        logger.warning("dashboard: {} не найден", _DOCTOR_PAGE_PATH)
        return web.Response(text="doctor_page.html missing in image", status=500)
    return web.Response(text=html, content_type="text/html")


async def _handle_doctor_ask(request: web.Request) -> web.Response:
    if not _check_doctor_token(request):
        return web.json_response({"error": "unauthorized"}, status=401)

    message = ""
    history: list[dict] = []
    images: list[tuple[bytes, str]] = []
    try:
        reader = await request.multipart()
        async for field in reader:
            if field.name == "message":
                message = (await field.read()).decode("utf-8", "replace").strip()
            elif field.name == "history":
                import json as _json

                raw = (await field.read()).decode("utf-8", "replace")
                try:
                    parsed = _json.loads(raw)
                    if isinstance(parsed, list):
                        history = parsed
                except ValueError:
                    pass
            elif field.name == "images" and field.filename:
                # Скрины читаем в память целиком: они маленькие, а лимит выше
                # отсекает пережатые телефоном «полотна».
                data = await field.read()
                if not data:
                    continue
                if len(data) > _DOCTOR_IMG_MAX_BYTES:
                    return web.json_response(
                        {"error": "картинка больше 20 МБ — сожми и пришли ещё раз"},
                        status=413)
                mime = field.headers.get("Content-Type", "image/jpeg")
                data, mime, _fn = await asyncio.to_thread(
                    _shrink_image, data, mime, field.filename)
                images.append((data, mime))
                if len(images) > 3:
                    return web.json_response(
                        {"error": "не больше трёх скринов за раз"}, status=413)
    except Exception as exc:  # noqa: BLE001
        logger.warning("dashboard: запрос диагносту не разобрался: {}", exc)
        return web.json_response({"error": "bad_multipart"}, status=400)

    if not message and not images:
        return web.json_response({"error": "пустой вопрос"}, status=400)
    if not message:
        message = "Разбери ошибку по приложенному скриншоту."

    from app.agents.doctor import diagnose

    try:
        async with asyncio.timeout(_DOCTOR_TIMEOUT_SEC):
            result = await diagnose(message, images, history)
    except TimeoutError:
        return web.json_response(
            {"error": f"диагност не уложился в {_DOCTOR_TIMEOUT_SEC} с — спроси уже конкретнее"},
            status=504)
    except RuntimeError as exc:
        logger.warning("dashboard: диагност отказал: {}", exc)
        return web.json_response({"error": str(exc)[:300]}, status=502)
    except Exception as exc:  # noqa: BLE001 — чат не должен ронять бота
        logger.exception("dashboard: диагност упал")
        return web.json_response({"error": f"внутренний сбой: {str(exc)[:200]}"}, status=500)
    return web.json_response(result)


# ---------- Исходники от заказчика (мини-чатик на панели) ----------
# Созвон 24.08: заказчик заливает фото/видео своей продукции и текстовые
# пометки, чтобы генерация повторяла его банки и чаши, а не случайные.
# Файлы — в S3 (bucket raw, префикс refs/), мета — в таблице ref_items.

_REF_MAX_BYTES = 2 * 1024**3  # 2 ГБ: ~5 минут 4K с телефона, с запасом на 50-секундные дубли
# Фото тяжелее 100 МБ в память не поднимаем даже ради сжатия — храним как есть.
_REF_IMG_SHRINK_MAX = 100 * 1024 * 1024


def _ref_to_dict(item: RefItem) -> dict:
    return {
        "id": item.id,
        "caption": item.caption,
        "category": item.category or "",
        "filename": item.filename or "",
        "mime": item.mime or "",
        "size": item.size_bytes,
        "has_file": bool(item.s3_key),
        "created_at": item.created_at.isoformat() if item.created_at else None,
    }


async def _handle_refs_list(request: web.Request) -> web.Response:
    if not _check_token(request):
        return web.json_response({"error": "unauthorized"}, status=401)
    try:
        async with get_session() as session:
            items = (await session.execute(
                select(RefItem).order_by(RefItem.created_at.desc()).limit(200)
            )).scalars().all()
    except Exception as exc:  # noqa: BLE001 — панель не должна ронять бота
        logger.warning("dashboard: список исходников не собрался: {}", exc)
        return web.json_response({"error": "db_unavailable"}, status=503)
    return web.json_response({"items": [_ref_to_dict(i) for i in items]})


_REF_IMG_MAX_EDGE = 2048   # длинная сторона; для кадров 1080p и превью хватает с запасом
_REF_IMG_KEEP_BYTES = 4 * 1024 * 1024  # меньше — не трогаем, пережимать незачем


def _shrink_image(data: bytes, mime: str, filename: str) -> tuple[bytes, str, str]:
    """Жмёт фото исходника до веса, пригодного для референсов генерации.

    Телефон заказчика отдаёт снимки по 30–40 МБ: такие и в S3 таскать долго, и
    провайдер картинок их жуёт медленнее самой генерации. Уменьшаем сторону до
    2048px и пережимаем — визуально для референса ничего не меняется, а лимит
    конвейера перестаёт срабатывать. Заодно разворачиваем EXIF-поворот: айфон
    кладёт его в метаданные, и без этого банка приезжает в генерацию набок.
    """
    from io import BytesIO

    from PIL import Image, ImageOps

    try:
        img = ImageOps.exif_transpose(Image.open(BytesIO(data)))
    except Exception:  # noqa: BLE001 — не картинка или битый файл: храним как есть
        return data, mime, filename
    if max(img.size) <= _REF_IMG_MAX_EDGE and len(data) <= _REF_IMG_KEEP_BYTES:
        return data, mime, filename

    img.thumbnail((_REF_IMG_MAX_EDGE, _REF_IMG_MAX_EDGE), Image.LANCZOS)
    has_alpha = img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info)
    out = BytesIO()
    if has_alpha:
        img.save(out, "PNG", optimize=True)
        new_mime, new_ext = "image/png", ".png"
    else:
        img.convert("RGB").save(out, "JPEG", quality=85, optimize=True)
        new_mime, new_ext = "image/jpeg", ".jpg"
    shrunk = out.getvalue()
    if len(shrunk) >= len(data):  # пережатие не помогло (уже жатый) — оставляем оригинал
        return data, mime, filename
    if new_mime != mime:
        filename = str(Path(filename).with_suffix(new_ext))
    logger.info("dashboard: фото исходника сжато {} → {} КБ", len(data) // 1024, len(shrunk) // 1024)
    return shrunk, new_mime, filename


async def _handle_refs_upload(request: web.Request) -> web.Response:
    if not _check_token(request):
        return web.json_response({"error": "unauthorized"}, status=401)

    caption = ""
    category = ""
    filename = ""
    mime = ""
    size = 0
    tmp_path: Path | None = None
    try:
        reader = await request.multipart()
        async for field in reader:
            if field.name == "file" and field.filename:
                filename = Path(field.filename).name[:200]
                mime = field.headers.get("Content-Type", "application/octet-stream")
                if mime == "application/octet-stream":
                    # Браузер шлёт настоящий тип, а вот curl — нет; без video/*
                    # превью в ленте превращается в мёртвую иконку.
                    mime = mimetypes.guess_type(filename)[0] or mime
                # Файл льём на диск кусками по 1 МБ: в память его поднимать
                # нельзя, лимит теперь два гигабайта.
                fd, tmp_name = tempfile.mkstemp(prefix="ref_upload_")
                tmp_path = Path(tmp_name)
                with os.fdopen(fd, "wb") as fh:
                    while chunk := await field.read_chunk(1 << 20):
                        size += len(chunk)
                        if size > _REF_MAX_BYTES:
                            return web.json_response({"error": "too_big"}, status=413)
                        fh.write(chunk)
            elif field.name == "caption":
                caption = (await field.read()).decode("utf-8", "replace").strip()
            elif field.name == "category":
                category = (await field.read()).decode("utf-8", "replace").strip()[:64]

        if not caption and filename:
            caption = filename
        if not caption and not size:
            return web.json_response({"error": "empty"}, status=400)

        s3_key = None
        if size and tmp_path is not None:
            data = b""
            if (mime.startswith("image/") and not mime.endswith(("gif", "svg+xml"))
                    and size <= _REF_IMG_SHRINK_MAX):
                data, mime, filename = await asyncio.to_thread(
                    _shrink_image, tmp_path.read_bytes(), mime, filename)
                size = len(data)
            safe = re.sub(r"[^\w.\-]+", "_", filename) or "file"
            s3_key = f"refs/{uuid4().hex[:12]}_{safe}"
            try:
                if data:
                    await asyncio.to_thread(storage.put, settings.s3_bucket_raw, s3_key,
                                            data, mime or "application/octet-stream")
                else:
                    await asyncio.to_thread(storage.put_file, settings.s3_bucket_raw,
                                            s3_key, tmp_path, mime or "application/octet-stream")
            except Exception as exc:  # noqa: BLE001
                logger.warning("dashboard: исходник не ушёл в S3: {}", exc)
                return web.json_response({"error": "s3_unavailable"}, status=503)

        item = RefItem(s3_key=s3_key, mime=mime or None, filename=filename or None,
                       caption=caption, category=category or None, size_bytes=size)
        async with get_session() as session:
            session.add(item)
            await session.commit()
            await session.refresh(item)
        logger.info("dashboard: исходник #{} добавлен ({} байт)", item.id, size)
        return web.json_response({"item": _ref_to_dict(item)})
    except Exception as exc:  # noqa: BLE001
        logger.warning("dashboard: загрузка исходника сломалась: {}", exc)
        return web.json_response({"error": "bad_multipart"}, status=400)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


# Отдача файлов исходников: MinIO живёт только внутри docker-сети, поэтому
# проксируем через приложение. Скачанное кэшируем на диск — превью в панели
# дёргает файл на каждое открытие вкладки, а тянуть гигабайты из MinIO и
# держать их в памяти на каждый показ нельзя. FileResponse умеет Range,
# так что <video preload="metadata"> читает только заголовки.
_REFS_CACHE_DIR = Path("/tmp/refs_cache")
_REFS_CACHE_MAX = 10 * 1024**3


def _refs_cache_name(item: RefItem) -> str:
    suffix = Path(item.filename or "").suffix[:10]
    return f"{item.id}_{item.size_bytes}{suffix}"


def _evict_refs_cache() -> None:
    try:
        files = sorted(_REFS_CACHE_DIR.iterdir(), key=lambda p: p.stat().st_mtime)
    except OSError:
        return
    total = sum(p.stat().st_size for p in files)
    for p in files:
        if total <= _REFS_CACHE_MAX:
            break
        try:
            total -= p.stat().st_size
            p.unlink()
        except OSError:
            pass


async def _handle_refs_file(request: web.Request) -> web.Response:
    if not _check_token(request):
        return web.Response(text="unauthorized", status=401)
    try:
        ref_id = int(request.match_info["ref_id"])
    except (KeyError, ValueError):
        return web.Response(text="bad_id", status=400)
    async with get_session() as session:
        item = await session.get(RefItem, ref_id)
    if item is None or not item.s3_key:
        return web.Response(text="not_found", status=404)
    try:
        _REFS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        # Ключ в S3 неизменяемый (uuid в имени), поэтому кэш не протухает.
        cached = _REFS_CACHE_DIR / _refs_cache_name(item)
        if not cached.exists():
            await asyncio.to_thread(storage.download_to_file,
                                    settings.s3_bucket_raw, item.s3_key, cached)
            await asyncio.to_thread(_evict_refs_cache)
    except Exception:  # noqa: BLE001
        return web.Response(text="file_gone", status=404)
    return web.FileResponse(cached, headers={
        "Content-Type": item.mime or "application/octet-stream",
        "Cache-Control": "private, max-age=3600",
    })


async def _handle_refs_delete(request: web.Request) -> web.Response:
    if not _check_token(request):
        return web.json_response({"error": "unauthorized"}, status=401)
    try:
        ref_id = int(request.match_info["ref_id"])
    except (KeyError, ValueError):
        return web.json_response({"error": "bad_id"}, status=400)
    async with get_session() as session:
        item = await session.get(RefItem, ref_id)
        if item is None:
            return web.json_response({"error": "not_found"}, status=404)
        s3_key = item.s3_key
        cache_name = _refs_cache_name(item) if s3_key else ""
        await session.delete(item)
        await session.commit()
    if s3_key:
        try:
            await asyncio.to_thread(storage.delete, settings.s3_bucket_raw, s3_key)
        except Exception as exc:  # noqa: BLE001 — файл-сирота в бакете не страшен
            logger.warning("dashboard: файл исходника {} не удалился: {}", s3_key, exc)
        try:
            (_REFS_CACHE_DIR / cache_name).unlink(missing_ok=True)
        except OSError:
            pass
    return web.json_response({"ok": True})


def build_app() -> web.Application:
    app = web.Application(client_max_size=_REF_MAX_BYTES + 1024**2)
    app.router.add_get("/", _handle_index)
    app.router.add_get("/tasks", _handle_tasks)
    app.router.add_get("/api/status", _handle_status)
    app.router.add_get("/api/task/{task_id}", _handle_task)
    app.router.add_get("/api/refs", _handle_refs_list)
    app.router.add_post("/api/refs", _handle_refs_upload)
    app.router.add_get("/api/refs/{ref_id}/file", _handle_refs_file)
    app.router.add_delete("/api/refs/{ref_id}", _handle_refs_delete)
    app.router.add_get("/doctor", _handle_doctor_page)
    app.router.add_post("/api/doctor", _handle_doctor_ask)
    app.router.add_get("/health", _handle_health)
    return app


async def start_dashboard() -> web.AppRunner:
    """Start the dashboard HTTP server; returns the runner for clean shutdown."""
    runner = web.AppRunner(build_app())
    await runner.setup()
    site = web.TCPSite(runner, host="0.0.0.0", port=settings.dashboard_port)
    await site.start()
    logger.info("dashboard: listening on :{}", settings.dashboard_port)
    return runner


_INDEX_HTML = r"""<!doctype html>
<html lang="ru"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Контент-завод WTO — live</title>
<style>
:root{--bg:#0d0f12;--panel:#15181d;--panel2:#1c2027;--line:#2a2f38;--txt:#e9edf2;--mut:#8b95a3;
--amber:#f5a623;--blue:#4a9eff;--green:#3ec97a;--red:#e0556b;--violet:#9b7bff;}
*{box-sizing:border-box}
body{margin:0;background:radial-gradient(1200px 600px at 70% -10%,#1a1f27 0%,var(--bg) 60%);
color:var(--txt);font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Arial,sans-serif;padding:32px 20px 70px}
.wrap{max-width:1080px;margin:0 auto}
header{display:flex;align-items:center;gap:14px;flex-wrap:wrap}
h1{font-size:26px;margin:0;letter-spacing:-.4px}
.brand{color:var(--amber);font-weight:700}
.live{display:inline-flex;align-items:center;gap:7px;font-size:12px;color:var(--green);
border:1px solid rgba(62,201,122,.35);background:rgba(62,201,122,.12);padding:4px 10px;border-radius:20px}
.live i{width:8px;height:8px;border-radius:50%;background:var(--green);animation:pulse 1.4s infinite}
@keyframes pulse{0%{opacity:1;box-shadow:0 0 0 0 rgba(62,201,122,.5)}70%{opacity:.5;box-shadow:0 0 0 7px rgba(62,201,122,0)}100%{opacity:1}}
.sub{color:var(--mut);font-size:13px;margin:6px 0 22px}
.summary{display:flex;gap:10px;flex-wrap:wrap;margin-bottom:22px}
.pill{font-size:12.5px;padding:6px 12px;border-radius:10px;background:var(--panel);border:1px solid var(--line)}
.pill b{font-size:14px}
.cards{display:flex;flex-direction:column;gap:12px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:16px 18px;transition:.18s}
.card.in_progress{border-color:rgba(74,158,255,.5);box-shadow:0 0 0 1px rgba(74,158,255,.15)}
.card.failed{border-color:rgba(224,85,107,.5)}
.crow{display:flex;align-items:baseline;gap:12px;flex-wrap:wrap;margin-bottom:12px}
.tid{font-family:ui-monospace,Menlo,monospace;color:var(--mut);font-size:13px}
.ttl{font-weight:600;font-size:16px;flex:1;min-width:160px}
.badge{font-size:11.5px;font-weight:700;padding:3px 10px;border-radius:7px;text-transform:uppercase;letter-spacing:.3px}
.b-queued{background:rgba(139,149,163,.18);color:var(--mut)}
.b-in_progress{background:rgba(74,158,255,.18);color:var(--blue)}
.b-review{background:rgba(245,166,35,.18);color:var(--amber)}
.b-approved,.b-published{background:rgba(62,201,122,.18);color:var(--green)}
.b-rejected,.b-failed{background:rgba(224,85,107,.18);color:var(--red)}
.stages{display:flex;gap:6px;flex-wrap:wrap}
.st{flex:1;min-width:92px;border:1px solid var(--line);border-radius:9px;padding:8px 9px;background:var(--panel2);position:relative;overflow:hidden}
.st .nm{font-size:12px;color:var(--mut)}
.st .ic{font-size:12px;margin-bottom:3px}
.st.done{border-color:rgba(62,201,122,.4)}
.st.done .ic{color:var(--green)}
.st.done .nm{color:var(--txt)}
.st.active{border-color:var(--blue)}
.st.active .ic{color:var(--blue)}
.st.active .nm{color:var(--txt)}
.st.active::after{content:"";position:absolute;left:0;bottom:0;height:2px;width:100%;background:var(--blue);
animation:slide 1.1s linear infinite;transform-origin:left}
@keyframes slide{0%{transform:scaleX(0)}50%{transform:scaleX(1)}100%{transform:scaleX(0)}}
.meta{display:flex;gap:16px;flex-wrap:wrap;margin-top:11px;font-size:12px;color:var(--mut)}
.meta b{color:var(--txt)}
.err{margin-top:9px;font-size:12px;color:var(--red);background:rgba(224,85,107,.08);
border:1px solid rgba(224,85,107,.25);border-radius:8px;padding:7px 10px;word-break:break-word}
.empty{color:var(--mut);text-align:center;padding:50px;border:1px dashed var(--line);border-radius:14px}
.foot{margin-top:24px;font-size:12px;color:var(--mut)}
.off{color:var(--red)}
</style></head><body><div class="wrap">
<header><h1>Контент-завод <span class="brand">WTO</span></h1>
<span class="live"><i></i> LIVE</span></header>
<div class="sub">Реальные задачи прода. Этапы выводятся из готовых артефактов. Обновление каждые 2 c.</div>
<div class="summary" id="summary"></div>
<div class="summary" id="balances"></div>
<div class="cards" id="cards"><div class="empty">Загрузка…</div></div>
<div class="foot" id="foot"></div>
</div>
<script>
var STAGE_NAMES=[];
var TOKEN=new URLSearchParams(location.search).get('token');
function q(p){return TOKEN?p+'?token='+encodeURIComponent(TOKEN):p;}
function esc(s){return (s||'').replace(/[&<>"]/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];});}
function ago(iso){if(!iso)return '—';var d=(Date.now()-new Date(iso).getTime())/1000;
if(d<60)return Math.floor(d)+'с назад';if(d<3600)return Math.floor(d/60)+'м назад';
if(d<86400)return Math.floor(d/3600)+'ч назад';return Math.floor(d/86400)+'д назад';}
function badge(s){return '<span class="badge b-'+s+'">'+s.replace('_',' ')+'</span>';}
function stageHtml(st){var cls='st'+(st.done?' done':'')+(st.active?' active':'');
var ic=st.done?'✓':(st.active?'◐':'·');
return '<div class="'+cls+'"><div class="ic">'+ic+'</div><div class="nm">'+esc(st.name)+'</div></div>';}
function card(t){
var stages=t.stages.map(stageHtml).join('');
var qc='';if(t.qc_score!=null){qc='<span>QC: <b>'+(t.qc_passed?'✓ ':'✗ ')+t.qc_score+'</b></span>';}
var sc='';if(t.scenes_total){sc='<span>Сцены: <b>'+t.scenes_done+'/'+t.scenes_total+'</b></span>';}
var err=t.error?'<div class="err">⚠ '+esc(t.error)+'</div>':'';
return '<div class="card '+t.status+'"><div class="crow"><span class="tid">#'+t.id+'</span>'+
'<span class="ttl">'+esc(t.title)+'</span>'+badge(t.status)+'</div>'+
'<div class="stages">'+stages+'</div>'+
'<div class="meta"><span>обновлено <b>'+ago(t.updated_at)+'</b></span>'+sc+qc+'</div>'+err+'</div>';
}
function render(d){
STAGE_NAMES=d.stage_names||[];
var s=d.summary||{};var order=['in_progress','queued','review','approved','published','rejected','failed'];
var sm=order.filter(function(k){return s[k];}).map(function(k){
return '<div class="pill">'+badge(k)+' <b>'+s[k]+'</b></div>';}).join('');
document.getElementById('summary').innerHTML=sm||'<div class="pill">нет задач</div>';
var bal=(d.balances||[]).map(function(b){
return '<div class="pill">'+(b.ok?'✅':'⚠️')+' <b>'+esc(b.name)+'</b> · '+esc(b.value)+
' <span class="mut">'+esc(b.detail)+'</span></div>';}).join('');
var bh=document.getElementById('balances'); if(bh){bh.innerHTML=bal;}
var cards=document.getElementById('cards');
if(!d.tasks||!d.tasks.length){cards.innerHTML='<div class="empty">Пока нет задач. Создай задачу боту — она появится здесь в реальном времени.</div>';return;}
cards.innerHTML=d.tasks.map(card).join('');
}
function tick(){
fetch(q('/api/status')).then(function(r){return r.json();}).then(function(d){
if(d.error){document.getElementById('foot').innerHTML='<span class="off">источник недоступен: '+d.error+'</span>';return;}
render(d);
document.getElementById('foot').textContent='Обновлено: '+new Date().toLocaleTimeString('ru-RU');
}).catch(function(e){document.getElementById('foot').innerHTML='<span class="off">нет связи с сервером</span>';});
}
tick();setInterval(tick,2000);
</script></body></html>"""
