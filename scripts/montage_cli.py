#!/usr/bin/env python3
"""Локальный прогон AI-монтажёра.

    python scripts/montage_cli.py IMG_4480.MP4 -o out.mp4
    python scripts/montage_cli.py src.mp4 -o out.mp4 --kit wto --no-broll
    python scripts/montage_cli.py src.mp4 --kits wto,wto_fast   # масштаб на N китов

Промежуточные файлы остаются в --work, чтобы можно было посмотреть, что
поехало на конкретном этапе.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from dataclasses import asdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.montage import stylekit  # noqa: E402
from app.pipelines.montage import montage_file  # noqa: E402


async def main() -> int:
    parser = argparse.ArgumentParser(description="AI-монтажёр: исходник → готовый ролик")
    parser.add_argument("source", type=Path, help="отснятое видео")
    parser.add_argument("-o", "--out", type=Path, default=None, help="куда положить результат")
    parser.add_argument("--kit", default=None, help="стайл-кит (по умолчанию из MONTAGE_STYLEKIT)")
    parser.add_argument("--kits", default=None, help="список китов через запятую — по ролику на кит")
    parser.add_argument("--work", type=Path, default=None, help="папка для промежуточных файлов")
    parser.add_argument("--no-broll", action="store_true", help="без перебивок")
    parser.add_argument("--no-takes", action="store_true", help="без отбора дублей")
    parser.add_argument("--list-kits", action="store_true", help="показать доступные киты")
    args = parser.parse_args()

    if args.list_kits:
        print("\n".join(stylekit.available()) or "китов не найдено")
        return 0

    if not args.source.exists():
        print(f"нет файла: {args.source}", file=sys.stderr)
        return 1

    kits = [k.strip() for k in args.kits.split(",") if k.strip()] if args.kits else [args.kit]

    for kit_name in kits:
        suffix = f"_{kit_name}" if len(kits) > 1 and kit_name else ""
        out = args.out or args.source.with_name(f"{args.source.stem}_montage{suffix}.mp4")
        if len(kits) > 1 and args.out:
            out = args.out.with_name(f"{args.out.stem}{suffix}{args.out.suffix}")

        report = await montage_file(
            args.source,
            out_path=out,
            kit_name=kit_name,
            work_dir=args.work / kit_name if args.work and kit_name else args.work,
            use_broll=not args.no_broll,
            use_takes=not args.no_takes,
        )
        print(f"\n=== {out} ===")
        for key, value in asdict(report).items():
            if key in ("watch_notes", "takes_by_category"):
                continue
            print(f"{key:20} {value}")
        print(f"{'tightened_pct':20} {report.tightened_pct}")
        if report.takes_by_category:
            cats = ", ".join(f"{k}={v}" for k, v in sorted(report.takes_by_category.items()))
            print(f"{'takes_by_category':20} {cats}")
        if report.watch_notes:
            print(f"\n--- watch ---\n{report.watch_notes}")

    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
