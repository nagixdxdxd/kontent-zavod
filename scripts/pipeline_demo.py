#!/usr/bin/env python3
"""Говорящая голова: свой голос + липсинк.

ElevenLabs озвучивает текст (ударения и произношение бренда — под нашим
контролем), Higgsfield Speak подгоняет под него мимику портрета. В отличие от
сырого VEO голос здесь один на весь ролик и не меняется от реплики к реплике.

    python scripts/pipeline_demo.py --text-file script.txt --portrait face.jpg
    python scripts/pipeline_demo.py --text "Первая реплика.|Вторая реплика." -o out.mp4

Текст режется на реплики по пустой строке (в файле) или по `|` (в --text).
Одна реплика — не длиннее 15 секунд озвучки, это потолок talking-head.
Готовые куски кэшируются в --work: повторный запуск не переплачивает.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings  # noqa: E402
from app.integrations.higgsfield import (  # noqa: E402
    HiggsfieldError,
    _download_url,
    _round_duration,
    _speak_submit,
    _upload_bytes,
    _vheaders,
)

SPEAK_PROMPT = (
    "A confident bearded man in a black shirt sits at a table in a premium tobacco lounge and "
    "explains something to the camera. He gestures naturally with his hands while speaking, "
    "expressive eyebrows, lively facial expression, slight body movement, engaging delivery."
)
MAX_SEGMENT_SEC = 15.0

# Выразительность озвучки. stability ниже = больше перепадов интонации,
# style выше = ярче подача. Дефолт из app/integrations/elevenlabs.py намеренно
# спокойный; для рассказа нужен живее.
VOICE_PRESETS = {
    "spokoyno":    {"stability": 0.78, "style": 0.15},
    "zhivo":       {"stability": 0.50, "style": 0.40},
    "emocionalno": {"stability": 0.30, "style": 0.65},
}


def ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True)


def duration(path: Path) -> float:
    out = subprocess.run(["ffmpeg", "-i", str(path)], capture_output=True, text=True).stderr
    for tok in out.split("Duration: "):
        if ":" in tok[:12]:
            h, m, s = tok[:11].split(":")
            return int(h) * 3600 + int(m) * 60 + float(s)
    return 0.0


async def synth(text: str, voice_id: str, preset: str) -> bytes:
    """Озвучка с явными настройками выразительности."""
    vs = VOICE_PRESETS[preset]
    proxy = settings.elevenlabs_proxy or None
    async with httpx.AsyncClient(timeout=180.0, proxy=proxy) as c:
        r = await c.post(
            f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
            headers={"xi-api-key": settings.elevenlabs_api_key},
            json={"text": text, "model_id": "eleven_multilingual_v2",
                  "voice_settings": {**vs, "similarity_boost": 0.8, "use_speaker_boost": True}},
        )
    if r.status_code >= 400:
        raise RuntimeError(f"elevenlabs {r.status_code}: {r.text[:200]}")
    return r.content


def line_preview(line: str, width: int = 55) -> str:
    return line[:width] + "…" if len(line) > width else line


async def poll(client: httpx.AsyncClient, job_set_id: str, label: str, timeout_sec: float) -> str:
    """Ждём job-set до готовности. Свой таймаут вместо десятиминутного из
    ``higgsfield.py``: очередь у них бывает длиннее, чем сама генерация."""
    deadline = time.monotonic() + timeout_sec
    last = ""
    while True:
        r = await client.get(
            f"{settings.higgsfield_base_url}/v1/job-sets/{job_set_id}",
            headers=_vheaders(), timeout=30.0,
        )
        if r.status_code >= 400:
            raise HiggsfieldError(f"job-set {r.status_code}: {r.text[:200]}")
        jobs = r.json().get("jobs") or []
        statuses = [(j.get("status") or "").lower() for j in jobs]
        snap = ",".join(statuses)
        if snap != last:
            print(f"    {label}: {snap}", flush=True)
            last = snap
        if jobs and all(s == "completed" for s in statuses):
            res = jobs[0].get("results") or {}
            url = (res.get("raw") or {}).get("url") or (res.get("min") or {}).get("url")
            if not url:
                raise HiggsfieldError(f"{label}: completed без url")
            return url
        if any(s in ("failed", "error", "nsfw") for s in statuses):
            raise HiggsfieldError(f"{label}: {statuses}")
        if time.monotonic() > deadline:
            raise HiggsfieldError(f"{label}: таймаут {timeout_sec:.0f}s, последний статус {last!r}")
        await asyncio.sleep(10.0)


def split_lines(raw: str, sep: str | None) -> list[str]:
    if sep:
        parts = raw.split(sep)
    else:
        parts = raw.replace("\r\n", "\n").split("\n\n")
    return [" ".join(p.split()) for p in parts if p.strip()]


async def build(
    lines: list[str], portrait: Path, out_path: Path, work: Path, speaker: str,
    voice_id: str, poll_timeout: float, preset: str, logo: Path | None, hq: bool,
) -> None:
    work.mkdir(parents=True, exist_ok=True)
    clips: list[Path] = []

    # Сначала озвучиваем всё и проверяем длины. Липсинк идёт 5-6 минут на
    # реплику, и упереться в потолок на седьмой из десяти — полчаса впустую.
    voices: list[tuple[str, Path, float]] = []
    for i, line in enumerate(lines, start=1):
        # Хэш реплики в имени: правка текста должна инвалидировать кэш, иначе
        # подхватится озвучка от прошлой редакции сценария.
        # Пресет входит в хэш: смена выразительности инвалидирует кэш озвучки.
        tag = f"{i:02d}_{hashlib.sha1((preset + line).encode()).hexdigest()[:8]}"
        mp3 = work / f"voice{tag}.mp3"
        if not mp3.exists():
            mp3.write_bytes(await synth(line, voice_id, preset))
        voices.append((tag, mp3, duration(mp3)))

    too_long = [(i, d) for i, (_, _, d) in enumerate(voices, start=1) if d > MAX_SEGMENT_SEC]
    if too_long:
        print(f"\nреплики длиннее {MAX_SEGMENT_SEC:.0f}s — укоротите текст:")
        for i, d in too_long:
            print(f"  [{i}] {d:.1f}s  {lines[i - 1][:70]}…")
        return
    print(f"озвучка готова: {sum(d for _, _, d in voices):.1f}s всего\n", flush=True)

    # Задачи отправляем все сразу и только потом опрашиваем. Липсинк одной
    # реплики идёт 7-8 минут; последовательно десять штук — больше часа.
    jobs_file = work / "jobs.json"
    jobs: dict[str, str] = (
        json.loads(jobs_file.read_text(encoding="utf-8")) if jobs_file.exists() else {}
    )

    async with httpx.AsyncClient(timeout=120.0) as client:
        image_url = await _upload_bytes(client, portrait.read_bytes(), "image/jpeg")
        print(f"портрет загружен: {portrait.name}", flush=True)

        for i, (tag, mp3, total) in enumerate(voices, start=1):
            clip = work / f"clip{tag}.mp4"
            if clip.exists() and clip.stat().st_size > 100_000:
                continue
            if tag in jobs:
                print(f"[{i}] задача уже отправлена, ждём", flush=True)
                continue
            seg = _round_duration(total)
            wav = work / f"voice{tag}.wav"
            # Добиваем тишиной до длины сегмента: иначе модель растягивает
            # артикуляцию на весь отрезок и губы уходят от слов к концу реплики.
            ff("-i", str(mp3), "-af", f"apad=whole_dur={seg}",
               "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav))
            audio_url = await _upload_bytes(client, wav.read_bytes(), "audio/x-wav")
            # id задачи сохраняем сразу: если процесс упадёт, повторный запуск
            # дождётся её, а не оплатит генерацию заново.
            jobs[tag] = await _speak_submit(
                client, image_url, audio_url, SPEAK_PROMPT, seg
            )
            jobs_file.write_text(json.dumps(jobs, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"[{i}] отправлено {jobs[tag][:14]}  {line_preview(lines[i - 1])}", flush=True)

        for i, (tag, _, total) in enumerate(voices, start=1):
            clip = work / f"clip{tag}.mp4"
            if not (clip.exists() and clip.stat().st_size > 100_000):
                url = await poll(client, jobs[tag], f"line{i}", poll_timeout)
                clip.write_bytes(await _download_url(client, url))
            print(f"[{i}] готово {total:4.1f}s  {line_preview(lines[i - 1])}", flush=True)
            clips.append(clip)

    # Higgsfield отдаёт клип на всю длину сегмента (5/10/15с), а речь короче —
    # режем по звуку, иначе между репликами повисает немая пауза.
    trimmed: list[Path] = []
    for (tag, _, total), clip in zip(voices, clips, strict=True):
        t = work / f"trim{tag}.mp4"
        ff("-i", str(clip), "-t", f"{total + 0.15:.2f}",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
           "-c:a", "aac", "-ar", "48000", "-ac", "2", str(t))
        trimmed.append(t)

    lst = work / "concat.txt"
    lst.write_text("".join(f"file '{p}'\n" for p in trimmed), encoding="utf-8")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    raw = work / "raw_concat.mp4" if (hq or logo) else out_path
    ff("-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(raw))

    if hq or logo:
        # Higgsfield отдаёт 1280x704 при 16 fps — именно низкая частота кадров
        # читается как неживая картинка. Интерполяция до 30 и апскейл до Full HD.
        chain = []
        if hq:
            chain.append("minterpolate=fps=30:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1")
            chain.append("scale=1920:1080:flags=lanczos")
            chain.append("unsharp=5:5:0.5:3:3:0.3")
        vf = ",".join(chain) if chain else "null"
        args = ["-i", str(raw)]
        if logo:
            args += ["-i", str(logo)]
            fc = (f"[0:v]{vf}[v];[1]scale=150:150,format=rgba,colorchannelmixer=aa=0.85[l];"
                  f"[v][l]overlay=W-w-45:45")
            args += ["-filter_complex", fc, "-map", "0:a"]
        else:
            args += ["-vf", vf]
        print("постобработка: " + ("1080p/30" if hq else "") + (" + логотип" if logo else ""), flush=True)
        ff(*args, "-c:v", "libx264", "-preset", "slow", "-crf", "18",
           "-c:a", "aac", "-ar", "48000", "-ac", "2", str(out_path))
    print(f"\n✅ {out_path}  ({len(trimmed)} реплик, {duration(out_path):.1f}s)")


def main() -> int:
    p = argparse.ArgumentParser(description="Говорящая голова: ElevenLabs + липсинк Higgsfield")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--text", help="реплики через | ")
    src.add_argument("--text-file", type=Path, help="файл; реплики разделены пустой строкой")
    p.add_argument("--portrait", type=Path, required=True, help="кадр героя (jpg)")
    p.add_argument("-o", "--out", type=Path, default=Path("talking_head.mp4"))
    p.add_argument("--work", type=Path, default=None, help="папка кэша (по умолч. рядом с --out)")
    p.add_argument("--speaker", default="ambassador", help="роль для выбора голоса")
    p.add_argument("--voice", default="zhivo", choices=sorted(VOICE_PRESETS),
                   help="выразительность озвучки (по умолч. zhivo)")
    p.add_argument("--logo", type=Path, default=None, help="PNG-логотип в угол кадра")
    p.add_argument("--hq", action="store_true", help="апскейл до 1080p и 30 fps")
    p.add_argument("--timeout", type=float, default=2700.0,
                   help="сколько ждать одну задачу липсинка, сек (по умолч. 45 мин)")
    args = p.parse_args()

    raw = args.text if args.text else args.text_file.read_text(encoding="utf-8")
    lines = split_lines(raw, "|" if args.text else None)
    if not lines:
        print("пустой текст", file=sys.stderr)
        return 1
    if not args.portrait.exists():
        print(f"нет портрета: {args.portrait}", file=sys.stderr)
        return 1

    voice_id = settings.voice_for(args.speaker)
    if not voice_id:
        print(f"не задан голос для {args.speaker!r}", file=sys.stderr)
        return 1

    work = args.work or args.out.with_suffix("")
    print(f"реплик: {len(lines)}, голос: {args.speaker}\n")
    asyncio.run(build(lines, args.portrait, args.out, work, args.speaker, voice_id,
                      args.timeout, args.voice, args.logo, args.hq))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
