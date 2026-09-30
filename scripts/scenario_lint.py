"""Прогон линтера по сценарию БЕЗ генерации видео.

Зачем: чтобы гонять проверки по тексту в цикле правок, не сжигая кредиты на
озвучку. На выходе — список ошибок и предупреждений с возможной автозаменой.

Запуск:

    python3 -m scripts.scenario_lint "ВТО дороже за килограмм."
    python3 -m scripts.scenario_lint --file сценарий.txt
    python3 -m scripts.scenario_lint --file сценарий.txt --apply  # печатает исправленный

Коды выхода:
    0 — сценарий чист (только warnings или вообще ничего);
    1 — есть ошибки.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    from app.scenario_lint import lint

    parser = argparse.ArgumentParser(description="Линтер сценария озвучки.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("text", nargs="?", help="текст сценария")
    group.add_argument("--file", type=Path, help="файл с текстом сценария")
    parser.add_argument("--apply", action="store_true",
                        help="печатать текст с применёнными автозаменами")
    parser.add_argument("--quiet", action="store_true",
                        help="только коды ошибок и итог, без подробностей")
    args = parser.parse_args(argv)

    if args.file is not None:
        text = args.file.read_text("utf-8")
    else:
        text = args.text or ""

    report = lint(text)
    if not args.quiet:
        print(report.human())

    if args.apply and report.errors:
        # Печатаем исправленный текст в конце, чтобы можно было скопировать.
        fixed = report.fixed()
        if fixed != text:
            print()
            print("--- исправлено ---")
            print(fixed)

    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
