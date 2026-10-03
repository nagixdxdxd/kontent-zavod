"""Разведка HeyGen через живую сессию браузера.

Шаг перед интеграцией: снять контракт. Пока ты собираешь ролик руками, скрипт
пишет, на какие внутренние эндпоинты ходит фронт HeyGen и с какими телами
запросов. Дальше автоматизируем именно их, а не кнопки: вёрстка переживает
редизайн, имена эндпоинтов — нет (тот же подход, что в app/integrations/doitong.py).

    .venv/bin/python scripts/heygen_probe.py login   # один раз: войти руками через Google
    .venv/bin/python scripts/heygen_probe.py watch   # писать лог, пока щёлкаешь UI

Логин держится в постоянном профиле Chrome, пароли скрипт не видит и не хранит.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path

from playwright.async_api import async_playwright

_BASE = "https://app.heygen.com"
_PROFILE = Path(os.environ.get("HEYGEN_PROFILE_DIR", ".browser-profile/heygen"))
_OUT = Path(os.environ.get("HEYGEN_PROBE_DIR", "heygen_probe"))

# Шум, который не несёт контракта: телеметрия, аналитика, CDN.
_SKIP = (
    "google-analytics", "googletagmanager", "doubleclick", "sentry", "segment",
    "intercom", "hotjar", "amplitude", "mixpanel", "posthog", "datadog",
    "clarity.ms", "fullstory", "launchdarkly", "stripe.com/v",
    "/favicon", "fonts.gstatic", "fonts.googleapis",
)
_ASSET_EXT = (".js", ".css", ".png", ".jpg", ".jpeg", ".svg", ".webp", ".woff", ".woff2", ".ico")


def _interesting(url: str, method: str) -> bool:
    low = url.lower()
    if any(s in low for s in _SKIP):
        return False
    path = low.split("?", 1)[0]
    if path.endswith(_ASSET_EXT):
        return False
    if method != "GET":
        return True
    return any(m in low for m in ("heygen", "/api/", "/graphql", "/v1/", "/v2/"))


async def _open(headless: bool):
    _PROFILE.mkdir(parents=True, exist_ok=True)
    pw = await async_playwright().start()
    ctx = await pw.chromium.launch_persistent_context(
        str(_PROFILE.resolve()),
        headless=headless,
        channel="chrome",
        viewport={"width": 1500, "height": 950},
        args=["--disable-blink-features=AutomationControlled"],
    )
    page = ctx.pages[0] if ctx.pages else await ctx.new_page()
    return pw, ctx, page


async def _logged_in(page) -> bool:
    low = page.url.lower()
    if "login" in low or "signin" in low or "sign-in" in low:
        return False
    return low.startswith(_BASE)


async def login() -> None:
    pw, ctx, page = await _open(headless=False)
    try:
        await page.goto(f"{_BASE}/home", wait_until="domcontentloaded", timeout=60_000)
        print("Войди в аккаунт в открывшемся окне (Google). Жду до 5 минут…")
        for _ in range(100):
            if await _logged_in(page):
                await asyncio.sleep(3)  # дать фронту догрузить сессию в профиль
                print(f"✓ вход выполнен, текущий URL: {page.url}")
                print(f"  профиль сохранён: {_PROFILE}")
                return
            await asyncio.sleep(3)
        print(f"✗ так и не дождался входа, остались на {page.url}")
    finally:
        await ctx.close()
        await pw.stop()


async def watch() -> None:
    """Пишет сетевой лог, пока ты руками собираешь ролик. Ctrl+C — закончить."""
    _OUT.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    log_path = _OUT / f"netlog-{stamp}.jsonl"

    pw, ctx, page = await _open(headless=False)
    seen = 0
    log = log_path.open("w")

    async def on_response(resp) -> None:
        nonlocal seen
        req = resp.request
        if req.resource_type in ("image", "font", "stylesheet", "media"):
            return
        if not _interesting(req.url, req.method):
            return
        entry: dict = {
            "method": req.method,
            "url": req.url,
            "status": resp.status,
            "resource_type": req.resource_type,
        }
        if req.method != "GET":
            body = req.post_data
            if body:
                entry["request_body"] = body[:4000]
        # Тело ответа берём только у JSON — там id задач и статусы рендера.
        ctype = (resp.headers or {}).get("content-type", "")
        if "json" in ctype:
            try:
                entry["response_body"] = (await resp.text())[:4000]
            except Exception:
                pass
        log.write(json.dumps(entry, ensure_ascii=False) + "\n")
        log.flush()
        seen += 1
        print(f"  [{seen:3}] {req.method} {req.url.split('?')[0][:110]} → {resp.status}")

    page.on("response", lambda r: asyncio.create_task(on_response(r)))
    ctx.on("page", lambda p: p.on("response", lambda r: asyncio.create_task(on_response(r))))

    try:
        await page.goto(f"{_BASE}/home", wait_until="domcontentloaded", timeout=60_000)
        if not await _logged_in(page):
            print("✗ сессия не жива — сначала `login`")
            return
        print(f"Пишу в {log_path}")
        print("Собирай ролик руками: аватар → субтитры → монтаж → рендер.")
        print("Когда ролик уйдёт в рендер и дорендерится — Ctrl+C.\n")
        while True:
            await asyncio.sleep(3600)
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        log.close()
        print(f"\n✓ записано {seen} запросов → {log_path}")
        with __import__("contextlib").suppress(Exception):
            await ctx.close()
            await pw.stop()


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "login":
        asyncio.run(login())
    elif cmd == "watch":
        try:
            asyncio.run(watch())
        except KeyboardInterrupt:
            pass
    else:
        print(__doc__)
        sys.exit(2)


if __name__ == "__main__":
    main()
