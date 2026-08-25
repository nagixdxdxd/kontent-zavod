"""Markdown → PDF без внешних библиотек: свой разбор + печать через Chrome.

Нужен для документов к созвону. Поддерживает ровно то, чем мы пользуемся:
заголовки, абзацы, списки, таблицы, жирный, `код`, разделители.

    python scripts/md_to_pdf.py notes/файл.md
"""
from __future__ import annotations

import html
import re
import subprocess
import sys
from pathlib import Path

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

CSS = """
@page { size: A4; margin: 18mm 16mm 16mm; }
* { box-sizing: border-box; }
body { font-family: -apple-system, "Helvetica Neue", Arial, sans-serif; color: #16202b;
       font-size: 10.5pt; line-height: 1.55; margin: 0; }
h1 { font-size: 21pt; letter-spacing: -.4px; margin: 0 0 4px; }
h1 + p { color: #5b6875; margin-top: 0; }
h2 { font-size: 13.5pt; margin: 22px 0 8px; padding-top: 10px; border-top: 2px solid #e6ebf1;
     page-break-after: avoid; }
h3 { font-size: 11.5pt; margin: 16px 0 6px; page-break-after: avoid; }
p { margin: 7px 0; }
ul, ol { margin: 7px 0 7px 20px; padding: 0; }
li { margin: 3px 0; }
strong { color: #0b1520; }
code { font-family: "SF Mono", Menlo, monospace; font-size: 9pt; background: #f2f5f8;
       padding: 1px 4px; border-radius: 3px; color: #1d3550; }
hr { border: 0; border-top: 1px solid #e6ebf1; margin: 18px 0; }
table { border-collapse: collapse; width: 100%; margin: 10px 0 14px; font-size: 9.5pt; }
tr { page-break-inside: avoid; }
thead { display: table-header-group; }
th { text-align: left; background: #f2f5f8; color: #3d4b5a; font-weight: 600;
     border-bottom: 1.5px solid #d8e0e8; padding: 6px 8px; }
td { border-bottom: 1px solid #eef2f6; padding: 6px 8px; vertical-align: top; }
tr:nth-child(even) td { background: #fafbfd; }
"""


def inline(text: str) -> str:
    text = html.escape(text)
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", text)
    return text


def convert(md: str) -> str:
    out: list[str] = []
    lines = md.split("\n")
    i = 0
    list_tag = ""

    def close_list() -> None:
        nonlocal list_tag
        if list_tag:
            out.append(f"</{list_tag}>")
            list_tag = ""

    while i < len(lines):
        line = lines[i].rstrip()

        if line.startswith("|") and i + 1 < len(lines) and set(lines[i + 1]) <= set("|-: "):
            close_list()
            head = [c.strip() for c in line.strip("|").split("|")]
            out.append("<table><tr>" + "".join(f"<th>{inline(c)}</th>" for c in head) + "</tr>")
            i += 2
            while i < len(lines) and lines[i].startswith("|"):
                cells = [c.strip() for c in lines[i].strip("|").split("|")]
                out.append("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in cells) + "</tr>")
                i += 1
            out.append("</table>")
            continue

        if not line.strip():
            close_list()
        elif line.startswith("### "):
            close_list()
            out.append(f"<h3>{inline(line[4:])}</h3>")
        elif line.startswith("## "):
            close_list()
            out.append(f"<h2>{inline(line[3:])}</h2>")
        elif line.startswith("# "):
            close_list()
            out.append(f"<h1>{inline(line[2:])}</h1>")
        elif line.startswith("---"):
            close_list()
            out.append("<hr>")
        elif re.match(r"^\s*[-*] ", line):
            if list_tag != "ul":
                close_list()
                out.append("<ul>")
                list_tag = "ul"
            item = re.sub(r"^\s*[-*] ", "", line)
            out.append(f"<li>{inline(item)}</li>")
        elif re.match(r"^\s*\d+\. ", line):
            if list_tag != "ol":
                close_list()
                out.append("<ol>")
                list_tag = "ol"
            item = re.sub(r"^\s*\d+\. ", "", line)
            out.append(f"<li>{inline(item)}</li>")
        elif list_tag:                        # перенос строки внутри пункта списка
            out[-1] = out[-1][:-5] + " " + inline(line.strip()) + "</li>"
        else:
            # Абзац собираем целиком: в исходнике он разбит по ширине строки, и
            # печатать каждую строку отдельным абзацем — рваный текст в PDF.
            para = [line.strip()]
            while (i + 1 < len(lines) and lines[i + 1].strip()
                   and not re.match(r"^(#|\||---|\s*[-*] |\s*\d+\. )", lines[i + 1])):
                i += 1
                para.append(lines[i].strip())
            out.append(f"<p>{inline(' '.join(para))}</p>")
        i += 1

    close_list()
    return "\n".join(out)


def main(src: Path) -> None:
    body = convert(src.read_text(encoding="utf-8"))
    page = (f"<!doctype html><html lang=ru><head><meta charset=utf-8>"
            f"<title>{html.escape(src.stem)}</title><style>{CSS}</style></head>"
            f"<body>{body}</body></html>")
    tmp = src.with_suffix(".html")
    tmp.write_text(page, encoding="utf-8")
    pdf = src.with_suffix(".pdf")
    subprocess.run([CHROME, "--headless", "--disable-gpu", "--no-pdf-header-footer",
                    f"--print-to-pdf={pdf}", tmp.as_uri()], check=True,
                   capture_output=True)
    tmp.unlink()
    print(f"готово: {pdf} ({pdf.stat().st_size // 1024} КБ)")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
