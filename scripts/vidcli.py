#!/usr/bin/env python3
"""vidcli — генератор бренд-роликов WTO из командной строки.

Пайплайн (проверен вручную в проде): OpenRouter LLM планирует ролик →
Higgsfield Soul рисует сцены → Higgsfield DoP оживляет их (motion) →
ElevenLabs озвучивает голосом Artem → ffmpeg собирает с премиум-субтитрами.

Запуск:  python scripts/vidcli.py razbor --topic "клиент говорит: дорого"
         python scripts/vidcli.py razbor --topic "..." --out my.mp4 --scenes 4
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
HF_BASE = "https://platform.higgsfield.ai"
EL_BASE = "https://api.elevenlabs.io/v1"
OR_BASE = "https://openrouter.ai/api/v1"
UA = {"User-Agent": "Mozilla/5.0"}
FONT = "/System/Library/Fonts/Supplemental/PTSans.ttc"  # mac; кириллица

# несколько мягких операторских движений DoP (id из /v1/motions)
MOTIONS = [
    "81ca2cd2-05db-4222-9ba0-a32e5185adfb",  # Dolly In
    "fbcbec5b-30f8-4b17-ba6e-8e8d5b265562",  # Zoom In
    "fa3ddb7c-53ee-4383-aa17-97ae65f180e5",  # Static
    "12ac8798-5370-4801-91a6-f1acb425fc4a",  # Dolly Out
]


def load_env() -> dict[str, str]:
    env: dict[str, str] = {}
    f = ROOT / ".env"
    if f.exists():
        for line in f.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    return env


ENV = load_env()


def _need(key: str) -> str:
    v = ENV.get(key) or os.environ.get(key, "")
    if not v:
        sys.exit(f"ERROR: {key} не задан в .env")
    return v


def _hf_auth() -> tuple[str, str]:
    raw = _need("HIGGSFIELD_API_KEY")
    if ":" in raw:
        uuid, secret = raw.split(":", 1)
    else:
        uuid, secret = raw, _need("HIGGSFIELD_SECRET")
    return uuid, secret


def _hf_headers() -> dict[str, str]:
    uuid, secret = _hf_auth()
    return {
        "hf-api-key": uuid,
        "hf-secret": secret,
        "Authorization": f"Key {uuid}:{secret}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


_NET_ERRS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout, httpx.ReadError,
             httpx.RemoteProtocolError, httpx.PoolTimeout, httpx.WriteError)


def _retry(fn, label: str, tries: int = 5, delay: float = 3.0):
    for i in range(tries):
        try:
            return fn()
        except _NET_ERRS as e:
            if i == tries - 1:
                raise
            print(f"      сеть флапнула ({label}: {type(e).__name__}), повтор {i+1}/{tries-1} …")
            time.sleep(delay * (i + 1))


def _poll_jobset(client: httpx.Client, job_set_id: str, label: str, timeout: float = 300.0) -> str:
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = _retry(lambda: client.get(f"{HF_BASE}/v1/job-sets/{job_set_id}",
                                      headers=_hf_headers(), timeout=30.0), f"{label} poll")
        r.raise_for_status()
        jobs = r.json().get("jobs", [])
        if jobs:
            j = jobs[0]
            st = j.get("status")
            if st == "completed":
                res = j.get("results") or {}
                url = (res.get("raw") or {}).get("url") or res.get("full_quality_url") or res.get("url")
                if not url:
                    raise RuntimeError(f"{label}: completed без url: {j}")
                return url
            if st in ("failed", "nsfw", "cancelled"):
                raise RuntimeError(f"{label}: {st}")
        time.sleep(4)
    raise RuntimeError(f"{label}: timeout")


def hf_soul(client: httpx.Client, prompt: str, wh: str = "2048x1152") -> bytes:
    body = {"params": {"prompt": prompt, "width_and_height": wh, "quality": "1080p",
                       "batch_size": 1, "enhance_prompt": False}}
    r = _retry(lambda: client.post(f"{HF_BASE}/v1/text2image/soul", headers=_hf_headers(),
                                   json=body, timeout=60.0), "soul submit")
    if r.status_code >= 400:
        raise RuntimeError(f"soul submit {r.status_code}: {r.text[:200]}")
    url = _poll_jobset(client, r.json()["id"], "soul", timeout=420.0)
    return _retry(lambda: client.get(url, headers=UA, timeout=120.0), "soul dl").content


def hf_upload(client: httpx.Client, data: bytes, ctype: str) -> str:
    r = _retry(lambda: client.post(f"{HF_BASE}/files/generate-upload-url", headers=_hf_headers(),
                                   json={"content_type": ctype}, timeout=30.0), "presign")
    r.raise_for_status()
    b = r.json()
    # Presign подписывает x-amz-tagging; без него S3 отдаёт 403 SignatureDoesNotMatch.
    hdrs = b.get("upload_headers") or {"Content-Type": ctype}
    _retry(lambda: client.put(b["upload_url"], content=data,
                              headers=hdrs, timeout=120.0), "upload put").raise_for_status()
    return b["public_url"]


def hf_dop(client: httpx.Client, image_url: str, motion_id: str, prompt: str) -> bytes:
    body = {"params": {"model": "dop-preview", "prompt": prompt,
                       "input_images": [{"type": "image_url", "image_url": image_url}],
                       "motions": [{"id": motion_id, "strength": 0.4}]}}
    r = _retry(lambda: client.post(f"{HF_BASE}/v1/image2video/dop", headers=_hf_headers(),
                                   json=body, timeout=60.0), "dop submit")
    if r.status_code >= 400:
        raise RuntimeError(f"dop submit {r.status_code}: {r.text[:200]}")
    url = _poll_jobset(client, r.json()["id"], "dop", timeout=1200.0)
    return _retry(lambda: client.get(url, headers=UA, timeout=180.0), "dop dl").content


def el_tts(text: str) -> bytes:
    voice = ENV.get("ELEVENLABS_VOICE_ID_AMBASSADOR") or _need("ELEVENLABS_VOICE_ID")
    proxy = ENV.get("ELEVENLABS_PROXY") or None
    body = {"text": text, "model_id": "eleven_multilingual_v2",
            "voice_settings": {"stability": 0.5, "similarity_boost": 0.85}}
    with httpx.Client(proxy=proxy, timeout=120.0) as c:
        r = c.post(f"{EL_BASE}/text-to-speech/{voice}",
                   headers={"xi-api-key": _need("ELEVENLABS_API_KEY"), "Content-Type": "application/json"},
                   json=body)
        if r.status_code >= 400:
            raise RuntimeError(f"elevenlabs {r.status_code}: {r.text[:200]}")
        return r.content


_PLAN_PROMPT = """Ты режиссёр коротких обучающих видео для отдела продаж бренда WTO (премиальный \
кальянный табак: экстракт листа, патент с 2015, философия «меньше, но лучшее», вариативность \
крепости 2–9, маленькая банка 20г = 2 премиум-чашки, чек ×2–3).

Сделай РАЗБОР по теме: "{topic}".

Верни СТРОГО JSON без пояснений:
{{
  "vo": "закадровый текст на русском, 40-55 слов, живой тон тренера-аналитика: ошибка → правильный приём → результат",
  "objection": "короткая формулировка возражения в кавычках, до 4 слов",
  "thesis": "ключевая мысль-приём, до 6 слов",
  "payoff": "итог/выгода, до 6 слов",
  "scenes": ["англ. промпт кинокадра 1", "кадр 2", "кадр 3", "кадр 4"]
}}
Сцены — фотореалистичные премиум-кадры бренд-мира (переговоры/продукт/лаунж/рукопожатие), \
стиль: "warm amber tungsten light, dark walnut, brass, shallow depth of field, 50mm, photorealistic, 8k". \
Ровно {n} сцен."""


def llm_plan(topic: str, n: int) -> dict:
    key = _need("OPENROUTER_API_KEY")
    model = ENV.get("OPENROUTER_MODEL") or "anthropic/claude-sonnet-5"
    prompt = _PLAN_PROMPT.format(topic=topic, n=n)
    with httpx.Client(timeout=120.0, trust_env=False) as c:
        r = c.post(f"{OR_BASE}/chat/completions",
                   headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                   json={"model": model, "messages": [{"role": "user", "content": prompt}]})
        r.raise_for_status()
        txt = r.json()["choices"][0]["message"]["content"]
    s, e = txt.find("{"), txt.rfind("}")
    if s < 0 or e < 0:
        raise RuntimeError(f"LLM вернул не-JSON: {txt[:200]}")
    plan = json.loads(txt[s:e + 1])
    plan["scenes"] = plan["scenes"][:n]
    return plan


_TALK_PROMPT = """Ты пишешь короткий монолог для говорящего видео — тренер по продажам бренда WTO \
(премиальный кальянный табак: экстракт листа, патент с 2015, «меньше, но лучшее», маленькая банка \
20г = 2 премиум-чашки, чек ×2–3) разбирает возражение на камеру.

Тема: "{topic}".

Верни СТРОГО JSON без пояснений:
{{
  "spoken": "русский монолог на ~{seconds} секунд речи ({words} слов): ошибка → правильный приём → результат, живой уверенный тон",
  "scene": "англ. краткое описание спикера/обстановки для видео, напр. 'a confident mature man with short dark hair and a neat beard, dark shirt, in a premium dark lounge with warm amber light'"
}}"""


def llm_talk_plan(topic: str, seconds: int) -> dict:
    key = _need("OPENROUTER_API_KEY")
    model = ENV.get("OPENROUTER_MODEL") or "anthropic/claude-sonnet-5"
    prompt = _TALK_PROMPT.format(topic=topic, seconds=seconds, words=int(seconds * 2.3))
    with httpx.Client(timeout=120.0, trust_env=False) as c:
        r = _retry(lambda: c.post(f"{OR_BASE}/chat/completions",
                   headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                   json={"model": model, "messages": [{"role": "user", "content": prompt}]}), "talk plan")
        r.raise_for_status()
        txt = r.json()["choices"][0]["message"]["content"]
    s, e = txt.find("{"), txt.rfind("}")
    return json.loads(txt[s:e + 1])


def or_video(model: str, prompt: str, duration: int, res: str = "720p") -> bytes:
    key = _need("OPENROUTER_API_KEY")
    hdr = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    body = {"model": model, "prompt": prompt, "duration": duration,
            "resolution": res, "aspect_ratio": "16:9", "generate_audio": True}
    with httpx.Client(trust_env=False, timeout=60.0) as c:
        r = _retry(lambda: c.post(f"{OR_BASE}/videos", headers=hdr, json=body), "or submit")
        if r.status_code >= 400:
            raise RuntimeError(f"or submit {r.status_code}: {r.text[:200]}")
        jid = r.json()["id"]
        deadline = time.time() + 900
        while time.time() < deadline:
            st = _retry(lambda: c.get(f"{OR_BASE}/videos/{jid}", headers=hdr), "or poll").json()
            status = st.get("status")
            if status == "completed":
                return _retry(lambda: c.get(f"{OR_BASE}/videos/{jid}/content?index=0", headers=hdr,
                              timeout=180.0, follow_redirects=True), "or dl").content
            if status in ("failed", "error"):
                raise RuntimeError(f"or video {status}: {st.get('error')}")
            time.sleep(10)
    raise RuntimeError("or video timeout")


def cmd_talk(args: argparse.Namespace) -> None:
    print(f"[1/2] LLM пишет монолог: {args.topic!r} …")
    plan = llm_talk_plan(args.topic, args.duration)
    prompt = (f"Cinematic medium shot of {plan['scene']}. Static camera. He looks at the camera and "
              f"says clearly in Russian: \"{plan['spoken']}\" Natural synchronized lip-sync, warm "
              f"confident male Russian voice, cinematic lighting, shallow depth of field, photorealistic.")
    print(f"[2/2] {args.model} генерит видео ({args.duration}s, нативный звук) …")
    vid = or_video(args.model, prompt, args.duration)
    out = Path(args.out).resolve()
    out.write_bytes(vid)
    print(f"✅ Готово: {out}")


def _ff(args: list[str]) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True)


def _dur(path: Path) -> float:
    out = subprocess.run(["ffmpeg", "-i", str(path)], capture_output=True, text=True).stderr
    for tok in out.split("Duration: "):
        if ":" in tok[:12]:
            hh, mm, ss = tok[:11].split(":")
            return int(hh) * 3600 + int(mm) * 60 + float(ss)
    return 0.0


def assemble(clips: list[Path], vo: Path, cap: dict, out: Path, work: Path) -> None:
    norm = []
    for i, c in enumerate(clips):
        n = work / f"z{i}.mp4"
        _ff(["-i", str(c), "-r", "30", "-vf",
             "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-an", str(n)])
        norm.append(n)
    lst = work / "c.txt"
    lst.write_text("".join(f"file '{n}'\n" for n in norm))
    reel = work / "reel.mp4"
    _ff(["-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(reel)])

    scrim = work / "scrim.png"
    _ff(["-f", "lavfi", "-i", "color=c=black:s=1280x340:d=1", "-frames:v", "1",
         "-vf", "format=rgba,geq=r=0:g=0:b=0:a='clip((Y/H)*205,0,205)'", str(scrim)])
    for name, val in [("k", "Р А З Б О Р   В О З Р А Ж Е Н И Я"), ("c1", cap["objection"]),
                      ("c2", cap["thesis"]), ("c3", cap["payoff"])]:
        (work / f"{name}.txt").write_text(val)

    d = _dur(vo)
    b1 = round(d * 0.24, 2)
    a2, b2 = round(d * 0.30, 2), round(d * 0.58, 2)
    a3, b3 = round(d * 0.66, 2), round(d - 0.4, 2)
    fo = round(d - 1.2, 2)
    fade = lambda a, b: f"max(0,min(1,min((t-{a})/0.5,({b}-t)/0.5)))"
    dt = f"drawtext=fontfile={FONT}:shadowcolor=black@0.8:shadowx=0:shadowy=2"
    filt = (
        f"[0:v]tpad=stop_mode=clone:stop_duration=6,trim=0:{d},setpts=PTS-STARTPTS[b];"
        f"[b][1:v]overlay=x=0:y=H-h[bg];"
        f"[bg]{dt}:textfile={work}/k.txt:fontcolor=0xC9A24B:fontsize=25:x=(w-text_w)/2:y=h-168:"
        f"enable='between(t,0.3,{b1})':alpha='{fade(0.3, b1)}'[t1];"
        f"[t1]{dt}:textfile={work}/c1.txt:fontcolor=white:fontsize=46:x=(w-text_w)/2:y=h-125:"
        f"enable='between(t,0.3,{b1})':alpha='{fade(0.3, b1)}'[t2];"
        f"[t2]{dt}:textfile={work}/c2.txt:fontcolor=white:fontsize=42:x=(w-text_w)/2:y=h-128:"
        f"enable='between(t,{a2},{b2})':alpha='{fade(a2, b2)}'[t3];"
        f"[t3]{dt}:textfile={work}/c3.txt:fontcolor=white:fontsize=42:x=(w-text_w)/2:y=h-128:"
        f"enable='between(t,{a3},{b3})':alpha='{fade(a3, b3)}'[v]"
    )
    fscript = work / "filt.txt"
    fscript.write_text(filt)
    _ff(["-i", str(reel), "-i", str(scrim), "-i", str(vo), "-filter_complex_script", str(fscript),
         "-map", "[v]", "-map", "2:a", "-af", f"afade=t=out:st={fo}:d=1.2",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "aac", "-ar", "48000",
         "-t", str(d), str(out)])


def cmd_razbor(args: argparse.Namespace) -> None:
    n = args.scenes
    print(f"[1/5] LLM планирует разбор: {args.topic!r} …")
    plan = llm_plan(args.topic, n)
    print(f"      объекция: {plan['objection']} | тезис: {plan['thesis']}")
    work = Path(tempfile.mkdtemp(prefix="vidcli_"))
    clips: list[Path] = []
    with httpx.Client(trust_env=False) as client:
        for i, scene in enumerate(plan["scenes"]):
            print(f"[2/5] сцена {i+1}/{n}: Soul …")
            img = hf_soul(client, scene)
            url = hf_upload(client, img, "image/png")
            print(f"[3/5] сцена {i+1}/{n}: DoP motion …")
            vid = hf_dop(client, url, MOTIONS[i % len(MOTIONS)], scene)
            p = work / f"clip{i}.mp4"
            p.write_bytes(vid)
            clips.append(p)
    print("[4/5] озвучка ElevenLabs (Artem) …")
    vo = work / "vo.mp3"
    vo.write_bytes(el_tts(plan["vo"]))
    print("[5/5] сборка ffmpeg + премиум-субтитры …")
    out = Path(args.out).resolve()
    assemble(clips, vo, plan, out, work)
    print(f"✅ Готово: {out}")


def main() -> None:
    ap = argparse.ArgumentParser(prog="vidcli", description="Генератор бренд-роликов WTO")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("razbor", help="разбор возражения (кино-B-roll + голос + субтитры)")
    r.add_argument("--topic", required=True, help="тема/возражение, напр. 'клиент говорит дорого'")
    r.add_argument("--scenes", type=int, default=4, help="число сцен (по умолч. 4)")
    r.add_argument("--out", default="razbor.mp4", help="выходной файл")
    r.set_defaults(func=cmd_razbor)
    t = sub.add_parser("talk", help="говорящее видео через OpenRouter (Seedance/Wan/Sora), нативный звук")
    t.add_argument("--topic", required=True, help="тема/возражение")
    t.add_argument("--model", default="bytedance/seedance-2.0", help="модель OpenRouter (по умолч. seedance-2.0)")
    t.add_argument("--duration", type=int, default=15, help="длительность, сек")
    t.add_argument("--out", default="talk.mp4", help="выходной файл")
    t.set_defaults(func=cmd_talk)
    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
