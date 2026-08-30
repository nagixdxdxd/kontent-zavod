"""Генерация прямо на сервере — те же примитивы, что я гоняю у себя вручную.

Зачем: конвейер бота ходит от задачи и от LLM, а для проб, переделок и срочных
роликов нужен прямой доступ к звеньям. Здесь он есть, и всё складывается в
`test_output/gen/<имя>` — папка проброшена на диск сервера, файлы переживают
пересборку образа и забираются оттуда обычным rsync.

    python -m scripts.gen image  "англ. промт кадра" --name cellar
    python -m scripts.gen animate cellar/still.png "англ. промт движения" --sec 10
    python -m scripts.gen voice  "русский текст" --name intro
    python -m scripts.gen story  shots.json  --name wto_story
    python -m scripts.gen dialog turns.json  --name wto_dialog
    python -m scripts.gen ls

Формат `shots.json` — список планов: [{"text": "закадр", "image": "...", "motion": "..."}]
Формат `turns.json` — список реплик: [{"who": "owner|manager", "text": "...", "mood": "..."}]
И то и другое совпадает с тем, что отдают агенты, поэтому LLM можно обойти —
это же спасает, когда у OpenRouter кончились деньги.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

import httpx
from loguru import logger

from app.agents.dialog import Turn
from app.agents.story import Shot
from app.config import settings
from app.integrations import elevenlabs, replicate
from app.montage.ffmpeg import probe
from app.pipelines.dialog import build_dialog
from app.pipelines.story import build_story

# Внутри контейнера это примонтированный каталог с диска сервера.
ROOT = Path(__file__).resolve().parent.parent / "test_output" / "gen"


def _work(name: str) -> Path:
    work = ROOT / name
    work.mkdir(parents=True, exist_ok=True)
    return work


async def _report(path: Path) -> None:
    size = path.stat().st_size
    line = f"✓ {path.relative_to(ROOT.parent)}  {size / 1e6:.1f} МБ"
    if path.suffix in (".mp4", ".wav", ".mp3"):
        info = await probe(path)
        line += f"  {info.duration_sec:.2f}с"
        if info.width:
            line += f"  {info.width}×{info.height}"
    print(line)


async def cmd_image(args: argparse.Namespace) -> None:
    work = _work(args.name)
    dest = work / args.out
    dest.write_bytes(await replicate.image(args.prompt, aspect=args.aspect))
    await _report(dest)


async def cmd_animate(args: argparse.Namespace) -> None:
    still = Path(args.still)
    if not still.is_absolute():
        still = ROOT / still
    if not still.exists():
        sys.exit(f"нет кадра: {still}")
    work = _work(args.name or still.parent.name)
    dest = work / args.out
    async with httpx.AsyncClient(timeout=180.0) as client:
        url = await replicate.upload(client, still.read_bytes(), still.name)
    dest.write_bytes(await replicate.animate(url, args.prompt, duration=args.sec))
    await _report(dest)


async def cmd_voice(args: argparse.Namespace) -> None:
    work = _work(args.name)
    text = Path(args.text).read_text(encoding="utf-8") if args.text.endswith(".txt") else args.text
    dest = work / args.out
    dest.write_bytes(await elevenlabs.synthesize(
        text, args.voice or settings.story_voice_id, speaker="narrator",
    ))
    await _report(dest)


async def cmd_story(args: argparse.Namespace) -> None:
    data = json.loads(Path(args.script).read_text(encoding="utf-8"))
    shots = [
        Shot(idx=i, text=str(d["text"]), image=str(d["image"]),
             motion=str(d.get("motion") or "Small natural movement, slow push-in, one continuous take."))
        for i, d in enumerate(data)
    ]
    work = _work(args.name)
    logger.info("gen story: {} планов → {}", len(shots), work)
    mp4, total = await build_story(shots, work)
    dest = work / args.out
    dest.write_bytes(mp4)
    print(f"озвучка {total:.2f}с, планов {len(shots)}")
    await _report(dest)


async def cmd_dialog(args: argparse.Namespace) -> None:
    data = json.loads(Path(args.script).read_text(encoding="utf-8"))
    turns = [
        Turn(idx=i, who=str(d.get("who") or ("owner", "manager")[i % 2]),
             text=str(d["text"]), mood=str(d.get("mood") or "speaks calmly, steady gaze"))
        for i, d in enumerate(data)
    ]
    work = _work(args.name)
    if args.model:
        # Сравнить модели можно только на одном и том же материале, поэтому
        # модель подменяется здесь, а не в .env.
        settings.higgsfield_speech_model = args.model
    logger.info("gen dialog: {} реплик → {} на {}", len(turns), work,
                settings.higgsfield_speech_model)
    dest = work / args.out
    dest.write_bytes(await build_dialog(turns, work))
    await _report(dest)


async def cmd_ls(args: argparse.Namespace) -> None:
    if not ROOT.exists():
        print("пусто")
        return
    for item in sorted(ROOT.rglob("*.mp4")) + sorted(ROOT.rglob("*.png")):
        await _report(item)


def main() -> None:
    sys.stdout.reconfigure(line_buffering=True)
    parser = argparse.ArgumentParser(prog="gen", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("image", help="кадр с нуля")
    p.add_argument("prompt")
    p.add_argument("--name", default="scratch")
    p.add_argument("--out", default="still.png")
    p.add_argument("--aspect", default="16:9")
    p.set_defaults(fn=cmd_image)

    p = sub.add_parser("animate", help="оживить кадр")
    p.add_argument("still")
    p.add_argument("prompt")
    p.add_argument("--sec", type=int, default=10, choices=(5, 10))
    p.add_argument("--name", default="")
    p.add_argument("--out", default="clip.mp4")
    p.set_defaults(fn=cmd_animate)

    p = sub.add_parser("voice", help="озвучка ElevenLabs")
    p.add_argument("text", help="текст или путь к .txt")
    p.add_argument("--name", default="scratch")
    p.add_argument("--out", default="voice.mp3")
    p.add_argument("--voice", default="")
    p.set_defaults(fn=cmd_voice)

    p = sub.add_parser("story", help="ролик формата «история» по готовым планам")
    p.add_argument("script")
    p.add_argument("--name", default="story")
    p.add_argument("--out", default="STORY.mp4")
    p.set_defaults(fn=cmd_story)

    p = sub.add_parser("dialog", help="ролик формата «диалог» по готовым репликам")
    p.add_argument("script")
    p.add_argument("--name", default="dialog")
    p.add_argument("--out", default="DIALOG.mp4")
    p.add_argument("--model", default="", help="говорящая модель (seedance_2_5, wan3_0)")
    p.set_defaults(fn=cmd_dialog)

    p = sub.add_parser("ls", help="что уже нагенерено")
    p.set_defaults(fn=cmd_ls)

    args = parser.parse_args()
    asyncio.run(args.fn(args))


if __name__ == "__main__":
    main()
