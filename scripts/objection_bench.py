"""Ролик «Почему так дорого» — один и тот же диалог всеми движками Replicate.

Жёсткие условия: персонажи, фон и голоса неизменны от движка к движку.
Кадр генерится один раз и переиспользуется, реплики озвучиваются один раз
двумя разными голосами ElevenLabs.

    python -m scripts.objection_bench still     # кандидаты кадра
    python -m scripts.objection_bench voice     # озвучка реплик
    python -m scripts.objection_bench render    # прогон движков
    python -m scripts.objection_bench assemble  # сборка сравнительного ролика
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import subprocess
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "test_output" / "objection"
API = "https://api.replicate.com/v1"

TOKEN = os.environ.get("REPLICATE_API_TOKEN") or ""
if not TOKEN:
    for line in (ROOT / ".env").read_text().splitlines():
        if line.startswith("REPLICATE_API_TOKEN="):
            TOKEN = line.split("=", 1)[1].strip()
HEADERS = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}

SUBMIT_LOCK = asyncio.Lock()
SUBMIT_GAP = 11.0

# Кадр: два человека за столом, кальянная. Композиция специально симметричная —
# каждого спикера можно вырезать ровно половиной кадра под покадровый липсинк.
STILL_PROMPT = (
    "Photorealistic documentary photograph, medium wide two-shot: two men sitting "
    "face to face at a dark walnut table in an upscale hookah lounge. On the left, a "
    "sales manager in his thirties, short dark hair, neat stubble, charcoal shirt, "
    "calm confident posture. On the right, a lounge owner in his forties, greying "
    "temples, close beard, dark green shirt, arms folded, skeptical expression. "
    "Between them on the table a small tin of premium tobacco and two glasses of tea. "
    "Warm tungsten key light, deep amber and teal background bokeh of the lounge "
    "interior, shot on 35mm film, shallow depth of field, visible skin pores and "
    "natural skin texture, subtle film grain, cinematic colour grade, 16:9."
)
STILL_NEGATIVE = (
    "cartoon, anime, 3d render, cgi, illustration, painting, stylized, plastic skin, "
    "airbrushed, beauty filter, smooth skin, text, watermark, logo, deformed hands"
)

# Реплики по базе знаний: возражение «дорого» отрабатывается через экстракт,
# граммовку и прибыль с чашки, а не через скидку.
DIALOG = [
    ("owner", "Слушай, я посмотрел прайс. Почему так дорого? У меня весь бар работает на табаке втрое дешевле."),
    ("manager", "Смотрите, вы сейчас сравниваете цену за банку. А считать надо цену за чашку."),
    ("owner", "И что это меняет? Банка есть банка, деньги я плачу за неё."),
    ("manager", "Меняет всё. Это не лист, а экстракт. Где обычному нужно двадцать грамм, нам хватает семи."),
    ("owner", "Допустим. Но гость-то готов платить за такую чашку?"),
    ("manager", "Из банки — ровно две премиальных чашки. Каждая втрое дороже. Считайте маржу, а не ценник."),
]

VOICES = {"manager": "ELEVENLABS_VOICE_ID_AMBASSADOR", "owner": "ELEVENLABS_VOICE_ID_PARTNER"}


def env(key: str) -> str:
    for line in (ROOT / ".env").read_text().splitlines():
        if line.startswith(key + "="):
            return line.split("=", 1)[1].strip()
    return ""


def sh(*args: str) -> None:
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(f"{args[0]} failed: {r.stderr[-500:]}")


def dur(path: Path) -> float:
    """Длительность через ffmpeg — ffprobe в системе нет."""
    out = subprocess.run(["ffmpeg", "-i", str(path)], capture_output=True, text=True).stderr
    for tok in out.split("Duration: "):
        if ":" in tok[:12]:
            h, m, s = tok[:11].split(":")
            return int(h) * 3600 + int(m) * 60 + float(s)
    raise RuntimeError(f"no duration in {path}")


async def upload(client: httpx.AsyncClient, path: Path) -> str:
    mime = {".png": "image/png", ".jpg": "image/jpeg", ".wav": "audio/wav",
            ".mp3": "audio/mpeg", ".mp4": "video/mp4"}[path.suffix.lower()]
    r = await client.post(f"{API}/files", headers={"Authorization": f"Bearer {TOKEN}"},
                          files={"content": (path.name, path.read_bytes(), mime)}, timeout=300)
    r.raise_for_status()
    return r.json()["urls"]["get"]


def data_uri(path: Path) -> str:
    mime = "image/png" if path.suffix == ".png" else "image/jpeg"
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode()


async def _retry(fn, tries: int = 8, what: str = "запрос"):
    """Сеть до Replicate ходит через прокси и регулярно рвётся. Обрыв не должен
    убивать прогон — особенно последовательную цепочку, где падение теряет всё."""
    last: Exception | None = None
    for attempt in range(tries):
        try:
            return await fn()
        except (httpx.TransportError, httpx.HTTPError) as exc:
            last = exc
            wait = min(30, 3 * (attempt + 1))
            print(f"    · сеть оборвалась на {what} ({type(exc).__name__}), "
                  f"повтор через {wait}с")
            await asyncio.sleep(wait)
    raise last  # type: ignore[misc]


async def predict(client: httpx.AsyncClient, model: str, payload: dict,
                  community: bool = False, label: str = "") -> str | None:
    """Ставит задачу, ждёт результат, возвращает URL выхода."""
    url, body = f"{API}/models/{model}/predictions", {"input": payload}
    if community:
        meta = (await _retry(lambda: client.get(f"{API}/models/{model}", headers=HEADERS,
                                                timeout=60), what="метаданные")).json()
        url, body = f"{API}/predictions", {"version": meta["latest_version"]["id"], "input": payload}
    for attempt in range(10):
        async with SUBMIT_LOCK:
            r = await _retry(lambda: client.post(url, headers=HEADERS, json=body,
                                                 timeout=120), what="постановку задачи")
            await asyncio.sleep(SUBMIT_GAP)
        if r.status_code != 429:
            break
        await asyncio.sleep(min(60, 15 * (attempt + 1)))
    if r.status_code >= 400:
        print(f"  ✗ {label or model}: REJECT {r.text[:200]}")
        return None
    pred = r.json()
    get_url = pred["urls"]["get"]
    while pred["status"] not in ("succeeded", "failed", "canceled"):
        await asyncio.sleep(6)
        pred = (await _retry(lambda: client.get(get_url, headers=HEADERS, timeout=60),
                             what="опрос статуса")).json()
    if pred["status"] != "succeeded":
        print(f"  ✗ {label or model}: {pred['status']} — {str(pred.get('error'))[:200]}")
        return None
    out = pred["output"]
    out = out[0] if isinstance(out, list) else out
    return out.get("url") if isinstance(out, dict) else out


async def fetch(client: httpx.AsyncClient, url: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)

    async def once() -> Path:
        async with client.stream("GET", url, timeout=900) as resp:
            resp.raise_for_status()
            with dest.open("wb") as fh:
                async for chunk in resp.aiter_bytes(1 << 16):
                    fh.write(chunk)
        return dest

    return await _retry(once, what="скачивание")


# ---------------------------------------------------------------- кадр

async def cmd_still() -> None:
    cands = [
        ("flux-1.1-pro-ultra", "black-forest-labs/flux-1.1-pro-ultra",
         {"prompt": STILL_PROMPT, "aspect_ratio": "16:9", "output_format": "png",
          "raw": True, "safety_tolerance": 6}),
        ("seedream-4", "bytedance/seedream-4",
         {"prompt": STILL_PROMPT, "aspect_ratio": "16:9", "size": "2K"}),
        ("nano-banana-pro", "google/nano-banana-pro",
         {"prompt": STILL_PROMPT, "aspect_ratio": "16:9", "output_format": "png"}),
    ]
    async with httpx.AsyncClient() as client:
        async def one(name: str, model: str, payload: dict) -> None:
            url = await predict(client, model, payload, label=name)
            if url:
                p = await fetch(client, url, OUT / "stills" / f"{name}.png")
                print(f"  ✓ {name}: {p.relative_to(ROOT)}")
        await asyncio.gather(*(one(*c) for c in cands))


# ---------------------------------------------------------------- голос

async def cmd_voice() -> None:
    """Озвучка через прямой ElevenLabs — на Replicate только пресетные голоса."""
    import app.integrations.elevenlabs as el  # noqa: PLC0415 — нужен .env-config

    (OUT / "voice").mkdir(parents=True, exist_ok=True)
    for i, (who, text) in enumerate(DIALOG):
        mp3 = OUT / "voice" / f"{i:02d}_{who}.mp3"
        wav = mp3.with_suffix(".wav")
        if wav.exists():
            print(f"  = {wav.name} уже есть ({dur(wav):.1f}s)")
            continue
        speaker = "ambassador" if who == "manager" else "partner"
        audio = await el.synthesize(text, env(VOICES[who]), speaker=speaker)
        mp3.write_bytes(audio)
        sh("ffmpeg", "-y", "-v", "error", "-i", str(mp3), "-ar", "16000", "-ac", "1", str(wav))
        print(f"  ✓ {wav.name}  {dur(wav):.1f}s  «{text[:48]}…»")


# ---------------------------------------------------------------- рендер

STILL = OUT / "stills" / "nano-banana-pro.png"
RAW = OUT / "raw"  # сырые выходы моделей — чтобы пересборка не стоила новых прогонов
# Липсинк-модели сами выбирают лицо и переключить его нельзя: ни флагом
# active_speaker, ни зеркалом (проверено — на hflip модель держится за то же
# лицо). Единственный надёжный таргетинг — оставить в кадре ровно одно лицо:
# кроп → липсинк → вклейка на прежнее место. Кроп берётся из нативного 1080p,
# поэтому апскейла нет.
FACE = {"manager": (145, 0, 760), "owner": (1080, 0, 760)}  # x, y, сторона кропа


def turns() -> list[tuple[int, str, Path]]:
    return [(i, who, OUT / "voice" / f"{i:02d}_{who}.wav") for i, (who, _) in enumerate(DIALOG)]


def base_clip(seconds: float, flip: bool, dest: Path) -> Path:
    if dest.exists():
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    vf = "scale=1920:1080" + (",hflip" if flip else "")
    sh("ffmpeg", "-y", "-v", "error", "-loop", "1", "-i", str(STILL), "-t", f"{seconds:.2f}",
       "-r", "25", "-vf", vf, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "medium",
       str(dest))
    return dest


def silence(seconds: float, dest: Path) -> Path:
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        sh("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
           "anullsrc=r=16000:cl=mono", "-t", f"{seconds:.2f}", str(dest))
    return dest


def face_crop(who: str, dest: Path) -> Path:
    if not dest.exists():
        x, y, side = FACE[who]
        dest.parent.mkdir(parents=True, exist_ok=True)
        sh("ffmpeg", "-y", "-v", "error", "-i", str(STILL),
           "-vf", f"scale=1920:1080,crop={side}:{side}:{x}:{y}", str(dest))
    return dest


def feather_mask(side: int, inset: int = 70, sigma: int = 26) -> Path:
    """Мягкая маска: модель перекодирует весь кроп, и жёсткая вклейка даёт
    вертикальный перепад яркости на стыке. Растушёванный край его прячет."""
    dest = OUT / "base" / f"mask_{side}_{inset}_{sigma}.png"
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        sh("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
           f"color=c=black:s={side}x{side}", "-vf",
           f"drawbox=x={inset}:y={inset}:w={side - 2 * inset}:h={side - 2 * inset}:"
           f"color=white:t=fill,gblur=sigma={sigma}", "-frames:v", "1", str(dest))
    return dest


def composite(base: Path, face: Path, who: str, dest: Path) -> Path:
    x, y, side = FACE[who]
    mask = feather_mask(side)
    sh("ffmpeg", "-y", "-v", "error", "-i", str(base), "-i", str(face), "-i", str(mask),
       "-filter_complex",
       f"[1:v]scale={side}:{side},setpts=PTS-STARTPTS,format=rgba[f];"
       f"[2:v]format=gray[m];[f][m]alphamerge[fa];[0:v][fa]overlay={x}:{y}:shortest=0",
       "-r", "25", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "medium", "-an",
       str(dest))
    return dest


def crop_clip(who: str, seconds: float) -> Path:
    """Статичный клип с ровно одним лицом — гарантия, что липсинк возьмёт нужное."""
    x, y, side = FACE[who]
    dest = OUT / "base" / f"crop_{who}_{seconds:.2f}.mp4"
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        sh("ffmpeg", "-y", "-v", "error", "-loop", "1", "-i", str(STILL), "-t", f"{seconds:.2f}",
           "-r", "25", "-vf", f"scale=1920:1080,crop={side}:{side}:{x}:{y}",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "medium", str(dest))
    return dest


async def engine_lipsync(client: httpx.AsyncClient, model: str, who: str,
                         audio: Path, seconds: float, dest: Path) -> Path | None:
    """Кроп говорящего → липсинк → вклейка обратно в общий кадр."""
    vid = await upload(client, crop_clip(who, seconds))
    aud = await upload(client, audio)
    payload = ({"video_url": vid, "audio_file": aud} if "kling" in model
               else {"video": vid, "audio": aud, "active_speaker": True, "sync_mode": "cut_off"})
    url = await predict(client, model, payload, label=f"{model.split('/')[-1]}:{dest.stem}")
    if not url:
        return None
    raw = await fetch(client, url, RAW / f"{dest.parent.name}_{dest.stem}.mp4")
    return composite(base_clip(seconds, False, OUT / "base" / f"{seconds:.2f}_n.mp4"),
                     raw, who, dest)


async def engine_multitalk(client: httpx.AsyncClient, who: str, audio: Path,
                           seconds: float, dest: Path) -> Path | None:
    """Оба лица из одной картинки: говорящему — его дорожка, второму тишина."""
    sil = silence(seconds, OUT / "base" / f"sil_{seconds:.2f}.wav")
    speech, quiet = await upload(client, audio), await upload(client, sil)
    first, second = (speech, quiet) if who == "manager" else (quiet, speech)
    frames = min(201, max(25, int(round(seconds * 25)) // 4 * 4 + 1))
    url = await predict(client, "zsxkib/multitalk", {
        "image": await upload(client, STILL), "first_audio": first, "second_audio": second,
        "prompt": "Two men having a calm business conversation at a table in a hookah lounge, "
                  "photorealistic documentary footage.",
        "num_frames": frames, "sampling_steps": 40,
    }, community=True, label=f"multitalk:{dest.stem}")
    if not url:
        return None
    raw = await fetch(client, url, dest.with_suffix(".raw.mp4"))
    sh("ffmpeg", "-y", "-v", "error", "-i", str(raw),
       "-vf", "scale=1920:1080:force_original_aspect_ratio=decrease,"
              "pad=1920:1080:(ow-iw)/2:(oh-ih)/2", "-r", "25",
       "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "medium", "-an", str(dest))
    raw.unlink()
    return dest


async def engine_omnihuman(client: httpx.AsyncClient, who: str, audio: Path,
                           seconds: float, dest: Path) -> Path | None:
    """Говорящая голова из кропа лица, потом вклейка обратно в общий кадр."""
    crop = face_crop(who, OUT / "base" / f"face_{who}.png")
    url = await predict(client, "bytedance/omni-human", {
        "image": await upload(client, crop), "audio": await upload(client, audio),
    }, label=f"omni-human:{dest.stem}")
    if not url:
        return None
    raw = await fetch(client, url, RAW / f"{dest.parent.name}_{dest.stem}.mp4")
    return composite(base_clip(seconds, False, OUT / "base" / f"{seconds:.2f}_n.mp4"),
                     raw, who, dest)


ENGINES = {
    "lipsync-2":     lambda c, w, a, s, d: engine_lipsync(c, "sync/lipsync-2", w, a, s, d),
    "lipsync-2-pro": lambda c, w, a, s, d: engine_lipsync(c, "sync/lipsync-2-pro", w, a, s, d),
    "kling-lipsync": lambda c, w, a, s, d: engine_lipsync(c, "kwaivgi/kling-lip-sync", w, a, s, d),
    "multitalk":     lambda c, w, a, s, d: engine_multitalk(c, w, a, s, d),
    "omnihuman":     lambda c, w, a, s, d: engine_omnihuman(c, w, a, s, d),
}


async def cmd_render() -> None:
    names = sys.argv[2:] or list(ENGINES)
    async with httpx.AsyncClient() as client:
        async def one(eng: str, idx: int, who: str, wav: Path) -> None:
            dest = OUT / "turns" / eng / f"{idx:02d}_{who}.mp4"
            if dest.exists():
                print(f"  = {eng}/{dest.name} уже есть")
                return
            dest.parent.mkdir(parents=True, exist_ok=True)
            r = await ENGINES[eng](client, who, wav, dur(wav), dest)
            print(f"  {'✓' if r else '✗'} {eng}/{dest.name}")

        await asyncio.gather(*(one(e, i, w, p) for e in names for i, w, p in turns()))


async def cmd_assemble() -> None:
    """Каждый движок — отдельный ролик со сквозной звуковой дорожкой, плюс сводный."""
    font = "/System/Library/Fonts/Supplemental/Arial Bold.ttf"
    voices = OUT / "voice"
    cat = OUT / "voice" / "_full.wav"
    lst = OUT / "voice" / "_list.txt"
    lst.write_text("".join(f"file '{voices / f'{i:02d}_{w}.wav'}'\n" for i, w, _ in turns()))
    sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
       "-ar", "16000", "-ac", "1", str(cat))

    made: list[tuple[str, Path]] = []
    for eng in ENGINES:
        clips = sorted((OUT / "turns" / eng).glob("*.mp4")) if (OUT / "turns" / eng).is_dir() else []
        if len(clips) != len(DIALOG):
            print(f"  ! {eng}: {len(clips)}/{len(DIALOG)} реплик — пропускаю")
            continue
        vlist = OUT / "turns" / eng / "_list.txt"
        vlist.write_text("".join(f"file '{p}'\n" for p in clips))
        out = OUT / f"objection_{eng}.mp4"
        sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(vlist),
           "-i", str(cat), "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-shortest", str(out))
        made.append((eng, out))
        print(f"  ✓ {out.relative_to(ROOT)}  {dur(out):.1f}s")

    reel_parts = []
    for eng, path in made:
        tagged = OUT / f"_reel_{eng}.mp4"
        sh("ffmpeg", "-y", "-v", "error", "-i", str(path), "-vf",
           f"drawtext=fontfile='{font}':text='{eng}':x=40:y=h-92:fontsize=46:fontcolor=white:"
           "box=1:boxcolor=black@0.65:boxborderw=18", "-c:v", "libx264", "-preset", "veryfast",
           "-crf", "20", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", str(tagged))
        reel_parts.append(tagged)
    if reel_parts:
        rl = OUT / "_reel_list.txt"
        rl.write_text("".join(f"file '{p}'\n" for p in reel_parts))
        reel = OUT / "OBJECTION_ALL_ENGINES.mp4"
        sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(rl),
           "-c", "copy", str(reel))
        print(f"\n  ИТОГ: {reel.relative_to(ROOT)}  {dur(reel):.1f}s")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "still"
    asyncio.run({"still": cmd_still, "voice": cmd_voice,
                 "render": cmd_render, "assemble": cmd_assemble}[cmd]())
