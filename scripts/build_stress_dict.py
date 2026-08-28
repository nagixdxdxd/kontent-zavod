"""Сборка компактного словаря ударений из дампа OpenRussian.

Зачем: озвучка (ElevenLabs) понимает метку ударения U+0301 после гласной —
так лечили «ма́ржу» 18.08. Руками словарь не пополнить на весь язык, поэтому
метки ставит код: `app/stress.py` читает собранный здесь словарь.

Источник: github.com/Badestrand/russian-dictionary (данные OpenRussian.org,
лицензия CC BY-SA 4.0 — атрибуция в `app/data/README.md`). Сырой дамп (23 МБ)
в репозиторий не кладём: качаем четыре CSV в отдельный каталог и скармливаем
сюда:

    curl -O https://cdn.jsdelivr.net/gh/Badestrand/russian-dictionary@master/{nouns,verbs,adjectives,others}.csv
    python scripts/build_stress_dict.py --src /tmp/rusdict

В дампе ударение стоит апострофом после гласной («челове'к»), варианты формы
перечислены через запятую («то'т, того'»). Собираем ВСЕ словоформы из всех
колонок, а не только начальные: в реплике встретится «договорами», а не
«договор».

Что НЕ попадает в словарь (и это сознательно):
  · слова с «ё» — ударение в них всегда на «ё», метка не нужна;
  · односложные (одна гласная) — ударение очевидно;
  · омографы («замок» → за'мок/замо'к): формы с разными ударениями уходят в
    `omographs_ru.tsv` на ручную разметку контекстных правил — гадать по
    словарю нельзя, неверная метка хуже отсутствия.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import sys
from collections import defaultdict
from pathlib import Path

ACCENT = "́"  # U+0301, combining acute accent
VOWELS = "аеёиоуыэюя"
FILES = ("nouns.csv", "verbs.csv", "adjectives.csv", "others.csv")
CYRILLIC = set("абвгдеёжзийклмнопрстуфхцчшщъыьэюя")

OUT_DIR = Path(__file__).resolve().parents[1] / "app" / "data"


def _forms_from_cell(cell: str) -> list[str]:
    """Варианты формы из ячейки: «то'т, того'» → [«то'т», «того'»]."""
    out = []
    for variant in cell.split(","):
        variant = variant.strip()
        # Пропускаем пометы («(разг.)»), многословные и дефисные конструкции —
        # дефисные режет на части сам расстановщик в app/stress.py.
        if not variant or " " in variant or "-" in variant or "(" in variant:
            continue
        yield_variant = variant.lower()
        if set(yield_variant) <= CYRILLIC | {"'"}:
            out.append(yield_variant)
    return out


def _to_accented(variant: str) -> tuple[str, str] | None:
    """«челове'к» → («человек», «челове́к»). None — форма не нуждается в метке."""
    bare = variant.replace("'", "")
    if "ё" in bare:
        return None
    if sum(1 for ch in bare if ch in VOWELS) < 2:
        return None
    if "'" not in variant:
        return None
    # Второстепенные ударения (редко, у длинных слов) выбрасываем: синтезу
    # нужна одна главная метка, две сбивают просодию.
    first = variant.index("'")
    variant = variant[: first + 1] + variant[first + 1 :].replace("'", "")
    stressed = variant.replace("'", ACCENT, 1)
    return bare, stressed


def build(src: Path) -> tuple[dict[str, str], dict[str, list[str]]]:
    variants: dict[str, set[str]] = defaultdict(set)
    for name in FILES:
        path = src / name
        if not path.exists():
            sys.exit(f"нет файла {path} — скачайте дамп, см. докстринг модуля")
        with path.open(encoding="utf-8") as f:
            for row in csv.reader(f, delimiter="\t"):
                for cell in row:
                    if not any(ch in CYRILLIC for ch in cell):
                        continue
                    for variant in _forms_from_cell(cell):
                        got = _to_accented(variant)
                        if got:
                            bare, stressed = got
                            variants[bare].add(stressed)

    single: dict[str, str] = {}
    omographs: dict[str, list[str]] = {}
    for bare, options in variants.items():
        if len(options) == 1:
            single[bare] = next(iter(options))
        else:
            omographs[bare] = sorted(options)
    return single, omographs


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--src", type=Path, required=True, help="каталог с CSV дампа")
    args = ap.parse_args()

    single, omographs = build(args.src)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    main_out = OUT_DIR / "stress_ru.tsv.gz"
    with gzip.open(main_out, "wt", encoding="utf-8") as f:
        for bare in sorted(single):
            f.write(f"{bare}\t{single[bare]}\n")
    omo_out = OUT_DIR / "omographs_ru.tsv"
    with omo_out.open("w", encoding="utf-8") as f:
        for bare in sorted(omographs):
            f.write(f"{bare}\t{'|'.join(omographs[bare])}\n")

    print(f"однозначных форм: {len(single):>8} → {main_out} ({main_out.stat().st_size // 1024} КБ)")
    print(f"омографов:        {len(omographs):>8} → {omo_out}")


if __name__ == "__main__":
    main()
