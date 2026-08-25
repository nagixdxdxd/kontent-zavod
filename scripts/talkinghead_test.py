"""Pilot: one talking-head clip via Higgsfield Speak (lipsync) — test sync quality.

1. Soul -> portrait image of the ambassador (medium close-up, speaking pose)
2. ElevenLabs (Brian) -> short line -> upload as public audio URL
3. Higgsfield Speak (/v1/speak/higgsfield) -> talking-head w/ lipsync, ~5s
4. download result

Run:  PYTHONPATH=. HF_API_KEY=… HF_SECRET=… .venv/bin/python scripts/talkinghead_test.py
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
NARRATOR = "nPczCjzI2devNBz1zQrb"  # Brian

OUT = Path("test_output/th_test")
OUT.mkdir(parents=True, exist_ok=True)

PORTRAIT = (
    "Photorealistic medium close-up portrait of a confident, mature, well-groomed male "
    "sales ambassador in a dark fitted shirt, sitting in a premium hookah lounge, looking "
    "directly toward camera as if speaking to a partner, calm authoritative expression, "
    "natural relaxed posture, warm ambient lighting, amber accents, shallow depth of "
    "field, 50mm lens, professional cinematic photography, ultra-detailed, 8k."
)
LINE = "Первый шаг продаж табака WTO — квалификация заведения."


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


async def poll_jobset(js, kind):
    for _ in range(160):
        jobs = (await api_get(f"/v1/job-sets/{js}")).get("jobs", [])
        st = [j.get("status") for j in jobs]
        if jobs and all(x == "completed" for x in st):
            res = jobs[0].get("results") or {}
            return (res.get("raw") or {}).get("url") or (res.get("min") or {}).get("url")
        if any(x in ("failed", "nsfw", "error") for x in st):
            raise RuntimeError(f"{kind} failed: {jobs}")
        await asyncio.sleep(3)
    raise RuntimeError(f"{kind} timeout")


async def main():
    # 1. portrait
    img_cache = OUT / "portrait.jpg"
    if img_cache.exists():
        print("portrait cached")
        img = img_cache.read_bytes()
    else:
        js = (await api_post("/v1/text2image/soul", {"params": {
            "prompt": PORTRAIT, "width_and_height": "1152x2048",  # 9:16 portrait framing
            "enhance_prompt": True, "quality": "1080p", "batch_size": 1}}))["id"]
        img = await fetch(await poll_jobset(js, "image"))
        img_cache.write_bytes(img)
        print("portrait generated")
    img_url = await upload(img, "image/jpeg")

    # 2. audio (Brian) — Speak only accepts audio/x-wav, so transcode mp3 -> wav
    aud = await synthesize(LINE, NARRATOR, "narrator")
    if aud[:3] != b"ID3" and aud[0] != 0xFF:
        raise RuntimeError(f"non-audio from ElevenLabs: {aud[:120]!r}")
    mp3p = OUT / "line.mp3"
    wavp = OUT / "line.wav"
    mp3p.write_bytes(aud)
    subprocess.run(["ffmpeg", "-y", "-i", str(mp3p), "-ar", "44100", "-ac", "1",
                    str(wavp)], check=True, capture_output=True)
    aud_url = await upload(wavp.read_bytes(), "audio/x-wav")
    print("audio ready:", aud_url[:60])

    # 3. talking head (Speak)
    submit = await api_post("/v1/speak/higgsfield", {"params": {
        "input_image": {"type": "image_url", "image_url": img_url},
        "input_audio": {"type": "audio_url", "audio_url": aud_url},
        "prompt": "The man calmly speaks to a business partner, natural lip sync, subtle "
                  "facial expression and small head movements matching speech, no extra motion.",
        "quality": "high", "duration": 5, "enhance_prompt": False, "seed": 42,
    }})
    js = submit.get("id")
    print("speak job:", js)
    vurl = await poll_jobset(js, "speak")
    (OUT / "talkinghead.mp4").write_bytes(await fetch(vurl))
    print("DONE -> test_output/th_test/talkinghead.mp4")


if __name__ == "__main__":
    asyncio.run(main())
