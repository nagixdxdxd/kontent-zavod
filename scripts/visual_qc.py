"""Прогон visual_qc по одному кадру БЕЗ генерации видео.

Чтобы дёшево проверять правила 6–9 промпта illustrator на реальных кадрах,
не сжигая кредиты на полный pipeline.

Запуск:
    python3 -m scripts.visual_qc путь/к/кадру.jpg [--numbers 626,2200]
                                                       [--reference путь/к/банке.jpg]
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    from app.visual_qc import (
        VisualReport, numbers_visible, face_ok, matches_reference,
    )

    parser = argparse.ArgumentParser(description="Визуальная проверка кадра.")
    parser.add_argument("image", type=Path, help="путь к кадру (jpg/png)")
    parser.add_argument("--numbers", type=str, default="",
                        help="через запятую: ожидаемые числа, которые должны быть в кадре")
    parser.add_argument("--reference", type=Path, default=None,
                        help="путь к референсу банки/чаши для сравнения")
    parser.add_argument("--quiet", action="store_true",
                        help="только итог, без подробностей")
    args = parser.parse_args(argv)

    if not args.image.exists():
        print(f"кадр не найден: {args.image}", file=sys.stderr)
        return 2

    still = args.image.read_bytes()
    expected = [n.strip() for n in args.numbers.split(",") if n.strip()] if args.numbers else []

    async def run() -> VisualReport:
        report = VisualReport()
        if expected:
            report.numbers = await numbers_visible(still, expected)
        face = await face_ok(still)
        # `face_ok` отдаёт CheckResult: у сбоя проверки и у найденного лица
        # разные причины, и в отчёте их не смешиваем.
        report.face_close_up = not face.passed
        if face.errored:
            print(f"ВНИМАНИЕ: {face.comment}", file=sys.stderr)
        if args.reference:
            report.matches_reference = await matches_reference(still, str(args.reference))
        return report

    report = asyncio.run(run())

    if not args.quiet:
        print(f"=== {args.image.name} ===")
        if report.numbers:
            print(f"числа в кадре: visible={report.numbers.visible}, "
                  f"missing={report.numbers.missing}")
            if report.numbers.notes:
                print(f"  пометка: {report.numbers.notes}")
        print(f"крупный план лица: {'ДА (нарушение)' if report.face_close_up else 'нет'}")
        if args.reference:
            print(f"совпадение с референсом: "
                  f"{'нет (нарушение)' if not report.matches_reference else 'да'}")

    issues = report.issues()
    if issues:
        print()
        print("ISSUES:")
        for i in issues:
            print(f"  - {i}")
        return 1
    print("✓ кадр чистый")
    return 0


if __name__ == "__main__":
    sys.exit(main())
