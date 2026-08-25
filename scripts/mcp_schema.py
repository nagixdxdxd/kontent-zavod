"""Схема инструмента MCP — чем ответить на подсказку про пресет.

Higgsfield иногда возвращает не задание, а совет: «промпт похож на пресет
такой-то, уточните». Нужно знать поле, которым говорят «снимай буквально».
"""
from __future__ import annotations

import asyncio
import json
import sys

import httpx

from app.integrations.higgsfield_mcp import MCP, _rpc, _token


async def main(tool: str) -> None:
    token = await _token()
    async with httpx.AsyncClient(timeout=120) as client:
        await _rpc(client, token, "initialize", {
            "protocolVersion": "2024-11-05", "capabilities": {},
            "clientInfo": {"name": "kz", "version": "1"},
        })
        got = await _rpc(client, token, "tools/list", {}, rpc_id=2)

    tools = got.get("tools") or got.get("result", {}).get("tools") or []
    for item in tools:
        if item.get("name") != tool:
            continue
        schema = json.dumps(item.get("inputSchema", {}), ensure_ascii=False)
        print("описание:", (item.get("description") or "")[:400])
        for word in ("preset", "literal", "ignore", "force", "confirm"):
            at = 0
            while (at := schema.find(word, at)) != -1:
                print(f"  …{schema[max(0, at - 90):at + 110]}…")
                at += len(word)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "generate_video"))
