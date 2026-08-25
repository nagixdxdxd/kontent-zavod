"""Full dialog scene at the bar counter — ambassador (A) ↔ venue owner (B).

Character consistency: ONE cached portrait per character, reused for ALL their lines,
so Speak animates the same face every time → identical characters across shots.

Per turn:  synth voice -> wav -> upload -> Speak(portrait, audio) -> talking-head ->
           normalize to 1920x1080@25fps.  Then concat all turns -> dialog scene.

Run: PYTHONPATH=. HF_API_KEY=… HF_SECRET=… .venv/bin/python scripts/produce_dialog_scene.py
"""
import asyncio
import os
import subprocess
import wave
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
OUT = Path("test_output/dialog_scene")
OUT.mkdir(parents=True, exist_ok=True)

VOICE_A = "nPczCjzI2devNBz1zQrb"  # Brian — ambassador
VOICE_B = "onwK4e9ZLuTAKqWW03F9"  # Daniel — venue owner

SETTING = (
    "at a premium hookah lounge bar counter, warm amber ambient lighting, bottles and an "
    "ornate black-and-gold hookah softly blurred behind, cinematic over-the-shoulder "
    "framing, shallow depth of field, 50mm lens, ultra-detailed, photorealistic, 8k"
)

# ONE portrait per character — generated once, reused for every line of that character.
PORTRAITS = {
    "A": ("Photorealistic cinematic WIDE 16:9 horizontal over-the-shoulder medium shot. In "
          "focus: a confident mature male WTO sales ambassador, short dark hair, neat short "
          "beard, dark fitted shirt, seated at the bar counter facing right toward a partner, "
          "calm persuasive expression, speaking. Out-of-focus shoulder of the listener in the "
          f"left foreground. {SETTING}"),
    "B": ("Photorealistic cinematic WIDE 16:9 horizontal over-the-shoulder medium shot. In "
          "focus: a thoughtful mature male hookah lounge owner, clean-shaven, navy shirt, "
          "seated at the bar counter facing left toward a partner, considering then nodding, "
          "speaking. Out-of-focus shoulder of the ambassador in the right foreground. "
          f"{SETTING}"),
}

# Dialog turns (speaker, line) — sourced from WTO modules 2–4 (hook → pain → offer → close).
TURNS = [
    ("A", "У вас сильная классическая линейка. А гости просят что-то глубже, с ароматом сигарного листа?"),
    ("B", "Бывает. Просят подороже, а предложить толком нечего."),
    ("A", "Знакомая история. Премиум продаётся тяжело, мастера уходят в средний чек?"),
    ("B", "Так и есть. И маржа на классике невысокая."),
    ("A", "Поэтому и предлагаю табак WTO. Гость платит за статус и вкус, которого нет в масс-маркете."),
    ("B", "Звучит убедительно. Давай попробуем."),
]


async def _retry(fn, what):
    last = None
    for a in range(6):
        try:
            return await fn()
        except (httpx.TransportError, httpx.HTTPStatusError) as e:
            # Higgsfield intermittently returns transient 403/429 on /speak even with
            # valid auth; retry those alongside 5xx/transport errors. Other 4xx are real.
            if (isinstance(e, httpx.HTTPStatusError)
                    and e.response.status_code < 500
                    and e.response.status_code not in (403, 429)):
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
    for _ in range(400):
        jobs = (await api_get(f"/v1/job-sets/{js}")).get("jobs", [])
        st = [j.get("status") for j in jobs]
        if jobs and all(x == "completed" for x in st):
            res = jobs[0].get("results") or {}
            return (res.get("raw") or {}).get("url") or (res.get("min") or {}).get("url")
        if any(x in ("failed", "nsfw", "error") for x in st):
            raise RuntimeError(f"{kind} failed: {jobs}")
        await asyncio.sleep(3)
    raise RuntimeError(f"{kind} timeout")


# --- cached portrait per character (the consistency anchor) -----------------
_portrait_url: dict[str, str] = {}


async def portrait_url(key: str) -> str:
    if key in _portrait_url:
        return _portrait_url[key]
    pj = OUT / f"portrait_{key}.jpg"
    if pj.exists():
        img = pj.read_bytes()
    else:
        js = (await api_post("/v1/text2image/soul", {"params": {
            "prompt": PORTRAITS[key], "width_and_height": "2048x1152",
            "enhance_prompt": True, "quality": "1080p", "batch_size": 1}}))["id"]
        img = await fetch(await poll(js, f"portrait {key}"))
        pj.write_bytes(img)
        print(f"portrait {key} generated")
    url = await upload(img, "image/jpeg")
    _portrait_url[key] = url
    return url


async def make_turn(idx: int, key: str, line: str) -> Path:
    fit = OUT / f"turn_{idx}_{key}.mp4"
    if fit.exists():
        print(f"turn {idx} ({key}) cached")
        return fit
    img_url = await portrait_url(key)
    # voice -> wav
    aud = await synthesize(line, VOICE_A if key == "A" else VOICE_B, "narrator")
    if aud[:3] != b"ID3" and aud[0] != 0xFF:
        raise RuntimeError(f"non-audio turn {idx}: {aud[:120]!r}")
    mp3 = OUT / f"t{idx}.mp3"; wav = OUT / f"t{idx}.wav"
    mp3.write_bytes(aud)
    subprocess.run(["ffmpeg", "-y", "-i", str(mp3), "-ar", "44100", "-ac", "1", str(wav)],
                   check=True, capture_output=True)
    aud_url = await upload(wav.read_bytes(), "audio/x-wav")
    # Speak duration tier (5/10/15 only) must cover the whole phrase, else it gets cut off.
    with wave.open(str(wav)) as w:
        alen = w.getnframes() / w.getframerate()
    sdur = 5 if alen <= 4.6 else (10 if alen <= 9.6 else 15)
    # talking head
    js = (await api_post("/v1/speak/higgsfield", {"params": {
        "input_image": {"type": "image_url", "image_url": img_url},
        "input_audio": {"type": "audio_url", "audio_url": aud_url},
        "prompt": "The person speaks calmly to a partner at the bar, natural lip sync, subtle "
                  "matching facial expression and small head movements, no extra motion.",
        "quality": "high", "duration": sdur, "enhance_prompt": False, "seed": 42,
    }}))["id"]
    raw = OUT / f"turn_{idx}_{key}_raw.mp4"
    raw.write_bytes(await fetch(await poll(js, f"speak {idx}")))
    # normalize to 1920x1080@25fps and trim to exactly the spoken phrase (Speak pads idle
    # frames up to the duration tier; keep only through the last word).
    subprocess.run([
        "ffmpeg", "-y", "-i", str(raw), "-t", f"{alen + 0.10:.3f}",
        "-vf", "scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080,setsar=1",
        "-r", "25", "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", str(fit)], check=True, capture_output=True)
    print(f"turn {idx} ({key}) ready  (audio {alen:.2f}s, speak tier {sdur}s)")
    return fit


async def main():
    # portraits first (sequential → stable), then turns sequentially (shared TLS friendliness)
    await portrait_url("A")
    await portrait_url("B")
    clips = []
    for i, (key, line) in enumerate(TURNS):
        clips.append(await make_turn(i, key, line))
    concat = OUT / "concat.txt"
    concat.write_text("".join(f"file '{c.resolve()}'\n" for c in clips), encoding="utf-8")
    final = Path("test_output/dialog_scene.mp4")
    subprocess.run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat),
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                    str(final)], check=True, capture_output=True)
    print(f"DONE -> {final}")


if __name__ == "__main__":
    asyncio.run(main())
