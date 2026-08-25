"""Авторизация сервера в Higgsfield по device flow — один раз, дальше сам.

Запускать НА СЕРВЕРЕ, чтобы токен сразу лёг в защищённый файл и нигде не
светился в аргументах команд:

    docker compose -p kontent-zavod exec app python -m scripts.hf_auth

Скрипт печатает ссылку, ждёт подтверждения в браузере и сохраняет пару токенов.
Токен обновления живёт неделю и прокручивается при каждом обновлении, поэтому
пока конвейер работает хотя бы раз в неделю, повторное подтверждение не нужно.

    python -m scripts.hf_auth --check   # проверить, что связь жива
"""
from __future__ import annotations

import asyncio
import sys

import httpx

from app.integrations.higgsfield_mcp import (
    AUTH,
    HiggsfieldMCPError,
    credits,
    read_tokens,
    refresh,
    write_tokens,
)


async def login() -> None:
    async with httpx.AsyncClient(timeout=30) as c:
        start = (await c.post(f"{AUTH}/authorize", json={})).json()
        print("\n  Откройте ссылку и подтвердите вход:\n")
        print(f"    {start['verification_uri']}\n")
        print(f"  Ссылка живёт {start.get('expires_in', 900) // 60} минут. Жду…\n")

        interval = float(start.get("interval") or 3)
        deadline = asyncio.get_event_loop().time() + float(start.get("expires_in") or 900)
        while asyncio.get_event_loop().time() < deadline:
            r = await c.post(f"{AUTH}/token", json={"device_code": start["device_code"]})
            if r.status_code < 400 and r.json().get("access_token"):
                write_tokens(r.json())
                print("  ✓ подтверждено, токен сохранён")
                return
            await asyncio.sleep(interval)
    raise SystemExit("  ✗ подтверждения не дождались")


async def check() -> None:
    try:
        read_tokens()
    except HiggsfieldMCPError as exc:
        raise SystemExit(f"  ✗ {exc}") from exc
    await refresh()
    print(f"  ✓ связь жива, кредитов на счету: {await credits():.0f}")


if __name__ == "__main__":
    sys.stdout.reconfigure(line_buffering=True)
    asyncio.run(check() if "--check" in sys.argv else login())
