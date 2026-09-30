"""Прогон storyboard_lint по JSON-раскадровке БЕЗ генерации видео.

Чтобы ловить структурные нарушения раскадровки (Alexey 16.09) на стадии
планирования, до того как pipeline сожжёт кредиты на кадры и анимацию.

Запуск:
    python3 -m scripts.storyboard_lint раскадровка.json
    echo '[{"idx":0,...}]' | python3 -m scripts.storyboard_lint -
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    from app.storyboard_lint import lint

    parser = argparse.ArgumentParser(description="Линтер раскадровки.")
    parser.add_argument("source",
                        help="путь к JSON-файлу или '-' для stdin")
    parser.add_argument("--quiet", action="store_true",
                        help="только итог, без подробностей")
    args = parser.parse_args(argv)

    if args.source == "-":
        scenes = json.loads(sys.stdin.read())
    else:
        path = Path(args.source)
        if not path.exists():
            print(f"файл не найден: {path}", file=sys.stderr)
            return 2
        scenes = json.loads(path.read_text("utf-8"))

    if not isinstance(scenes, list):
        print("ожидаю JSON-массив сцен", file=sys.stderr)
        return 2

    report = lint(scenes)
    if not args.quiet:
        print(f"=== {len(scenes)} сцен ===")
        print(report.human())
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
