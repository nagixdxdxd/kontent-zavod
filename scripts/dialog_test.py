"""Pilot: two-person bar-counter dialog via shot-reverse-shot, each with Speak lipsync.

Speak syncs ONE face per audio track, so a real dialog = alternating close-ups:
  A speaks (his line, lipsynced)  ->  B replies (her/his line, lipsynced)
Each talking-head (9:16) is fitted into 16:9 with a blurred-fill background, then concat.

Run: PYTHONPATH=. HF_API_KEY=… HF_SECRET=… .venv/bin/python scripts/dialog_test.py
"""
import asyncio
import os
import subprocess
from pathlib import Path

import httpx

from app.integrations.elevenlabs import synthesize

BASE = "https://platform.higgsfield.ai"
KEY = os.environ["HF_API_KEY"]
SECRET = os.environ["HF_SECRET"]
HEADERS = {
    "hf-api-key": KEY, "hf-secret": SECRET,
    "Authorization": f"Key {KEY}:{SECRET}",
    "Content-Type": "application/json", "Accept": "application/json",
}
UA = {"User-Agent": "Mozilla/5.0"}
OUT = Path("test_output/dialog_test")
OUT.mkdir(parents=True, exist_ok=True)

VOICE_A = "nPczCjzI2devNBz1zQrb"  # Brian — ambassador (deep calm)
VOICE_B = "onwK4e9ZLuTAKqWW03F9"  # Daniel — venue owner (distinct deeper)

# Two speakers at the SAME bar counter, consistent setting, facing each other.
SETTING = (
    "at a premium hookah lounge bar counter, warm amber ambient lighting, bottles and an "
    "ornate black-and-gold hookah softly blurred behind, cinematic, shallow depth of field, "
    "50mm lens, ultra-detailed, photorealistic, 8k"
)
SPEAKERS = {
    "A": {
        "voice": VOICE_A,
        "portrait": ("Photorealistic cinematic WIDE 16:9 horizontal medium shot of a confident "
                     "mature male WTO sales ambassador in a dark fitted shirt seated at the bar "
                     "counter, framed slightly left of center facing right toward a partner, "
                     f"calm persuasive expression, speaking, {SETTING}"),
        "line": "У вас сильная классика. А гости просят что-то глубже, с ароматом сигарного листа?",
    },
    "B": {
        "voice": VOICE_B,
        "portrait": ("Photorealistic cinematic WIDE 16:9 horizontal medium shot of a thoughtful "
                     "male hookah lounge owner in a dark shirt seated at the bar counter, framed "
                     "slightly right of center facing left toward a partner, considering then "
                     f"nodding, speaking, {SETTING}"),
        "line": "Бывает. И часто уходят, не найдя такого вкуса.",
    },
}
ORDER = ["A", "B"]  # shot-reverse-shot


async def _retry(fn, what):
    last = None
    for a in range(6):
        try:
            return await fn()
        except (httpx.TransportError, httpx.HTTPStatusError) as e:
            if isinstance(e, httpx.HTTPStatusError) and e.response.status_code < 500:
                raise
            last = e
            await asyncio.sleep(2 + a * 2)
    raise RuntimeError(f"{what} failed after retries :: {last}")


async def api_post(path, body):
    async def _():
        async with httpx.AsyncClient(timeout=60.0) as c:
            r = await c.post(f"{BASE}{path}", headers=HEADERS, json=body)
            r.raise_for_status()
            return r.json()
    return await _retry(_, f"POST {path}")


async def api_get(path):
    async def _():
        async with httpx.AsyncClient(timeout=30.0) as c:
            r = await c.get(f"{BASE}{path}", headers=HEADERS)
            r.raise_for_status()
            return r.json()
    return await _retry(_, f"GET {path}")


async def fetch(url, t=180):
    async def _():
        async with httpx.AsyncClient(timeout=t, headers=UA) as c:
            r = await c.get(url)
            r.raise_for_status()
            return r.content
    return await _retry(_, "fetch")


async def upload(data, ctype):
    j = await api_post("/files/generate-upload-url", {"content_type": ctype})
    async def _():
        async with httpx.AsyncClient(timeout=120.0) as c:
            r = await c.put(j["upload_url"], content=data, headers={"Content-Type": ctype})
            r.raise_for_status()
    await _retry(_, "upload PUT")
    return j["public_url"]


async def poll(js, kind):
    for _ in range(180):
        jobs = (await api_get(f"/v1/job-sets/{js}")).get("jobs", [])
        st = [j.get("status") for j in jobs]
        if jobs and all(x == "completed" for x in st):
            res = jobs[0].get("results") or {}
            return (res.get("raw") or {}).get("url") or (res.get("min") or {}).get("url")
        if any(x in ("failed", "nsfw", "error") for x in st):
            raise RuntimeError(f"{kind} failed: {jobs}")
        await asyncio.sleep(3)
    raise RuntimeError(f"{kind} timeout")


async def make_shot(key):
    sp = SPEAKERS[key]
    # portrait (cached)
    pj = OUT / f"portrait_{key}.jpg"
    if pj.exists():
        img = pj.read_bytes()
    else:
        js = (await api_post("/v1/text2image/soul", {"params": {
            "prompt": sp["portrait"], "width_and_height": "2048x1152",
            "enhance_prompt": True, "quality": "1080p", "batch_size": 1}}))["id"]
        img = await fetch(await poll(js, f"img {key}"))
        pj.write_bytes(img)
    img_url = await upload(img, "image/jpeg")
    # audio (Brian/Daniel) -> wav
    aud = await synthesize(sp["line"], sp["voice"], "narrator")
    if aud[:3] != b"ID3" and aud[0] != 0xFF:
        raise RuntimeError(f"non-audio for {key}: {aud[:120]!r}")
    (OUT / f"line_{key}.mp3").write_bytes(aud)
    wav = OUT / f"line_{key}.wav"
    subprocess.run(["ffmpeg", "-y", "-i", str(OUT / f"line_{key}.mp3"),
                    "-ar", "44100", "-ac", "1", str(wav)], check=True, capture_output=True)
    aud_url = await upload(wav.read_bytes(), "audio/x-wav")
    # talking head
    js = (await api_post("/v1/speak/higgsfield", {"params": {
        "input_image": {"type": "image_url", "image_url": img_url},
        "input_audio": {"type": "audio_url", "audio_url": aud_url},
        "prompt": "The person speaks calmly to a partner at the bar, natural lip sync, "
                  "subtle matching facial expression and small head movements, no extra motion.",
        "quality": "high", "duration": 5, "enhance_prompt": False, "seed": 42,
    }}))["id"]
    raw = OUT / f"shot_{key}_raw.mp4"
    raw.write_bytes(await fetch(await poll(js, f"speak {key}")))
    # fit 9:16 -> 16:9 with blurred fill background
    fit = OUT / f"shot_{key}.mp4"
    vf = ("[0:v]scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080,"
          "boxblur=20:2[bg];[0:v]scale=-1:1080[fg];[bg][fg]overlay=(W-w)/2:0,setsar=1")
    subprocess.run(["ffmpeg", "-y", "-i", str(raw), "-filter_complex", vf,
                    "-r", "25", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "192k", str(fit)], check=True, capture_output=True)
    print(f"shot {key} ready")
    return fit


async def main():
    shots = []
    for k in ORDER:
        shots.append(await make_shot(k))
    concat = OUT / "concat.txt"
    concat.write_text("".join(f"file '{s.resolve()}'\n" for s in shots), encoding="utf-8")
    final = Path("test_output/dialog_test.mp4")
    subprocess.run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat),
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                    str(final)], check=True, capture_output=True)
    print(f"DONE -> {final}")


if __name__ == "__main__":
    asyncio.run(main())
