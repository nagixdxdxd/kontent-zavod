"""Команда /balance — остатки на всех счетах одним сообщением.

Заказчик просил прямо: на сервер сотрудники не заходят, поэтому деньги должен
показывать бот. Раньше остаток жил в трёх разных кабинетах, и сборка вставала
посреди работы без объяснений.
"""
from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from app.integrations.balances import all_balances

router = Router()


@router.message(Command("balance"))
async def cmd_balance(message: Message) -> None:
    note = await message.answer("💳 Смотрю остатки…")
    lines = ["💳 <b>Остатки на счетах</b>", ""]
    for b in await all_balances():
        mark = "✅" if b.ok else "⚠️"
        lines.append(f"{mark} <b>{b.name}</b>")
        lines.append(f"    {b.value} · {b.detail}")
        if not b.ok:
            lines.append(f"    <a href=\"{b.link}\">пополнить</a>")
        lines.append("")
    lines.append("Бот предупредит, если денег не хватит на весь ролик, "
                 "и не начнёт то, что не сможет доделать.")
    await note.edit_text("\n".join(lines), parse_mode="HTML",
                         disable_web_page_preview=True)
