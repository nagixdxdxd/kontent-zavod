"""Прогон одного и того же кадра/промпта по всем видео-моделям Replicate.

Критерий отбора — фотореализм: живой человек, кожа с порами, зерно плёнки.
Мультяшность/CGI отсекаем негативным промптом и глазами на выходе.

    python -m scripts.bench_replicate            # оба стенда
    python -m scripts.bench_replicate i2v        # только оживление кадра
    python -m scripts.bench_replicate lipsync    # только липсинк/говорящая голова
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "test_output" / "bench_replicate"
API = "https://api.replicate.com/v1"
TOKEN = os.environ.get("REPLICATE_API_TOKEN") or ""
if not TOKEN:
    for line in (ROOT / ".env").read_text().splitlines():
        if line.startswith("REPLICATE_API_TOKEN="):
            TOKEN = line.split("=", 1)[1].strip()
HEADERS = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}

PROMPT = (
    "Documentary footage of the same middle-aged man with a grey-streaked beard sitting in a "
    "warm amber-lit lounge, talking directly to the camera. Subtle natural head movement, he "
    "gestures once with his hand, blinks naturally. Shallow depth of field, real skin texture "
    "with visible pores, natural film grain, handheld 35mm camera, photorealistic live-action."
)
NEGATIVE = (
    "cartoon, anime, animation, 3d render, cgi, illustration, painting, stylized, plastic skin, "
    "waxy face, morphing, warping, distorted face, extra fingers, text, watermark"
)
DIALOG_PROMPT = (
    "Two men sitting at a dark wooden table in a warm amber lounge, having a calm business "
    "conversation, natural micro-expressions, photorealistic live-action documentary footage."
)


def sh(*args: str) -> None:
    subprocess.run(args, check=True, capture_output=True)


async def upload(client: httpx.AsyncClient, path: Path) -> str:
    """Заливает локальный файл в Replicate Files API, возвращает публичный URL."""
    mime = {
        ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".wav": "audio/wav", ".mp3": "audio/mpeg", ".mp4": "video/mp4",
    }[path.suffix.lower()]
    r = await client.post(
        f"{API}/files",
        headers={"Authorization": f"Bearer {TOKEN}"},
        files={"content": (path.name, path.read_bytes(), mime)},
        timeout=180,
    )
    r.raise_for_status()
    return r.json()["urls"]["get"]


# Аккаунт лимитирован 6 созданиями предсказаний в минуту — сабмиты идут через
# один шлюз с паузой, поллинг GET'ами под лимит не попадает.
SUBMIT_LOCK = asyncio.Lock()
SUBMIT_GAP = 11.0


async def submit(client: httpx.AsyncClient, model: str, payload: dict,
                 community: bool = False) -> httpx.Response:
    # У community-моделей нет эндпоинта /models/.../predictions — только пин версии.
    url, body = f"{API}/models/{model}/predictions", {"input": payload}
    if community:
        meta = (await client.get(f"{API}/models/{model}", headers=HEADERS, timeout=60)).json()
        url, body = f"{API}/predictions", {
            "version": meta["latest_version"]["id"], "input": payload}
    for attempt in range(8):
        async with SUBMIT_LOCK:
            r = await client.post(url, headers=HEADERS, json=body, timeout=120)
            await asyncio.sleep(SUBMIT_GAP)
        if r.status_code != 429:
            return r
        await asyncio.sleep(min(60, 15 * (attempt + 1)))
    return r


async def run_one(client: httpx.AsyncClient, job: dict, sem: asyncio.Semaphore) -> dict:
    name, model, payload = job["name"], job["model"], job["input"]
    res = {"name": name, "model": model, "stage": job["stage"]}
    done = OUT / job["stage"] / f"{name}.mp4"
    if done.exists():
        print(f"  = {name:24} уже есть, пропускаю")
        return res | {"status": "ok", "file": str(done.relative_to(ROOT)),
                      "mb": round(done.stat().st_size / 1e6, 1), "sec": 0, "cached": True}
    async with sem:
        t0 = time.time()
        try:
            r = await submit(client, model, payload, community=job.get("community", False))
            if r.status_code >= 400:
                res |= {"status": "reject", "error": r.text[:300], "sec": round(time.time() - t0)}
                print(f"  ✗ {name:24} REJECT {r.text[:160]}")
                return res
            pred = r.json()
            get_url = pred["urls"]["get"]
            print(f"  → {name:24} started")

            while pred["status"] not in ("succeeded", "failed", "canceled"):
                await asyncio.sleep(5)
                if time.time() - t0 > 1200:
                    res |= {"status": "timeout", "sec": 1200}
                    print(f"  ✗ {name:24} TIMEOUT")
                    return res
                pred = (await client.get(get_url, headers=HEADERS, timeout=60)).json()

            res["sec"] = round(time.time() - t0)
            if pred["status"] != "succeeded":
                res |= {"status": "failed", "error": str(pred.get("error"))[:300]}
                print(f"  ✗ {name:24} FAILED {str(pred.get('error'))[:120]}")
                return res

            out = pred["output"]
            url = out[0] if isinstance(out, list) else out
            if isinstance(url, dict):
                url = url.get("url") or url.get("video")
            dest = OUT / job["stage"] / f"{name}.mp4"
            dest.parent.mkdir(parents=True, exist_ok=True)
            async with client.stream("GET", url, timeout=600) as resp:
                resp.raise_for_status()
                with dest.open("wb") as fh:
                    async for chunk in resp.aiter_bytes(1 << 16):
                        fh.write(chunk)
            mb = dest.stat().st_size / 1e6
            res |= {"status": "ok", "file": str(dest.relative_to(ROOT)), "mb": round(mb, 1),
                    "metrics": pred.get("metrics", {})}
            print(f"  ✓ {name:24} {res['sec']:>4}s  {mb:5.1f} MB")
            return res
        except Exception as exc:  # noqa: BLE001 — стенд, нужен полный отчёт по всем моделям
            res |= {"status": "error", "error": f"{type(exc).__name__}: {exc}"[:300],
                    "sec": round(time.time() - t0)}
            print(f"  ✗ {name:24} ERROR {exc}")
            return res


def build_i2v(img: str) -> list[dict]:
    return [
        {"name": "kling-2.5-turbo-pro", "model": "kwaivgi/kling-v2.5-turbo-pro",
         "input": {"start_image": img, "prompt": PROMPT, "duration": 5, "negative_prompt": NEGATIVE}},
        {"name": "kling-3-pro", "model": "kwaivgi/kling-v3-video",
         "input": {"start_image": img, "prompt": PROMPT, "duration": 5, "mode": "pro",
                   "negative_prompt": NEGATIVE}},
        {"name": "veo-3.1-fast", "model": "google/veo-3.1-fast",
         "input": {"image": img, "prompt": PROMPT, "duration": 4, "resolution": "1080p",
                   "generate_audio": False, "negative_prompt": NEGATIVE}},
        {"name": "seedance-1-pro", "model": "bytedance/seedance-1-pro",
         "input": {"image": img, "prompt": PROMPT, "duration": 5, "resolution": "1080p"}},
        {"name": "seedance-2.0", "model": "bytedance/seedance-2.0",
         "input": {"image": img, "prompt": PROMPT, "duration": 5, "resolution": "1080p",
                   "generate_audio": False}},
        {"name": "hailuo-2.3", "model": "minimax/hailuo-2.3",
         "input": {"first_frame_image": img, "prompt": PROMPT, "duration": 6, "resolution": "1080p"}},
        {"name": "wan-2.5-i2v", "model": "wan-video/wan-2.5-i2v",
         "input": {"image": img, "prompt": PROMPT, "duration": 5, "resolution": "1080p",
                   "negative_prompt": NEGATIVE}},
        {"name": "gen-4.5", "model": "runwayml/gen-4.5",
         "input": {"image": img, "prompt": PROMPT, "duration": 5}},
        {"name": "ray-3.2", "model": "luma/ray-3.2",
         "input": {"start_image": img, "prompt": PROMPT, "duration": 5, "resolution": "1080p"}},
        {"name": "pixverse-v6", "model": "pixverse/pixverse-v6",
         "input": {"image": img, "prompt": PROMPT, "duration": 5, "quality": "1080p",
                   "negative_prompt": NEGATIVE}},
    ]


def build_lipsync(two_shot_img: str, two_shot_vid: str, portrait: str,
                  audio_a: str, audio_b: str) -> list[dict]:
    return [
        # Главная гипотеза: липсинк по готовому 1080p two-shot, лицо выбирает сама модель.
        {"name": "lipsync-2_twoshot", "model": "sync/lipsync-2",
         "input": {"video": two_shot_vid, "audio": audio_a, "active_speaker": True,
                   "sync_mode": "cut_off"}},
        {"name": "lipsync-2-pro_twoshot", "model": "sync/lipsync-2-pro",
         "input": {"video": two_shot_vid, "audio": audio_a, "active_speaker": True,
                   "sync_mode": "cut_off"}},
        {"name": "kling-lip-sync_twoshot", "model": "kwaivgi/kling-lip-sync",
         "input": {"video_url": two_shot_vid, "audio_file": audio_a}},
        # Двухголосый диалог из одной картинки.
        {"name": "multitalk_twoshot", "model": "zsxkib/multitalk", "community": True,
         "input": {"image": two_shot_img, "first_audio": audio_a, "second_audio": audio_b,
                   "prompt": DIALOG_PROMPT, "num_frames": 201, "sampling_steps": 40}},
        # Управляем ли мы тем, КОМУ шевелить губами: тот же кадр, голос второго спикера.
        {"name": "lipsync-2_steer-B", "model": "sync/lipsync-2",
         "input": {"video": two_shot_vid, "audio": audio_b, "active_speaker": True,
                   "sync_mode": "cut_off"}},
        # Одиночная говорящая голова из портрета — замена Higgsfield speak.
        {"name": "omni-human_portrait", "model": "bytedance/omni-human",
         "input": {"image": portrait, "audio": audio_a}},
        {"name": "wan-2.2-s2v_portrait", "model": "wan-video/wan-2.2-s2v",
         "input": {"image": portrait, "audio": audio_a, "prompt": PROMPT}},
        {"name": "wan-2.5-i2v-audio_portrait", "model": "wan-video/wan-2.5-i2v",
         "input": {"image": portrait, "audio": audio_a, "prompt": PROMPT, "duration": 5,
                   "resolution": "1080p"}},
    ]


def build_retry(portrait_data: str, twoshot_img: str) -> list[dict]:
    """Добор упавших: у одних глотал URL без расширения, у других сработал фильтр
    на реальное лицо — им скармливаем сгенерённых персонажей."""
    return [
        {"name": "wan-2.5-i2v_datauri", "model": "wan-video/wan-2.5-i2v",
         "input": {"image": portrait_data, "prompt": PROMPT, "duration": 5,
                   "resolution": "1080p", "negative_prompt": NEGATIVE}},
        {"name": "veo-3.1-fast_genface", "model": "google/veo-3.1-fast",
         "input": {"image": twoshot_img, "prompt": DIALOG_PROMPT, "duration": 4,
                   "resolution": "1080p", "generate_audio": False}},
        {"name": "seedance-2.0_genface", "model": "bytedance/seedance-2.0",
         "input": {"image": twoshot_img, "prompt": DIALOG_PROMPT, "duration": 5,
                   "resolution": "1080p", "generate_audio": False}},
        {"name": "ray-3.2_retry", "model": "luma/ray-3.2",
         "input": {"start_image": twoshot_img, "prompt": DIALOG_PROMPT, "duration": 5,
                   "resolution": "1080p"}},
    ]


async def main() -> None:
    stages = sys.argv[1:] or ["i2v", "lipsync"]
    OUT.mkdir(parents=True, exist_ok=True)

    portrait_p = ROOT / "assets" / "portrait_real.jpg"
    twoshot_p = ROOT / "assets" / "anchor_twoshot.png"
    audio_a_p = ROOT / "test_output" / "th_audio.wav"
    audio_b_p = ROOT / "test_output" / "th_partner_audio.wav"

    # Статичный 1080p two-shot 5с — вход для липсинк-моделей, которым нужно видео.
    twoshot_vid_p = OUT / "_twoshot_static.mp4"
    if "lipsync" in stages and not twoshot_vid_p.exists():
        sh("ffmpeg", "-y", "-loop", "1", "-i", str(twoshot_p), "-t", "5", "-r", "25",
           "-vf", "scale=1920:1080", "-c:v", "libx264", "-pix_fmt", "yuv420p",
           "-preset", "medium", str(twoshot_vid_p))

    async with httpx.AsyncClient() as client:
        print("Загружаю исходники…")
        portrait = await upload(client, portrait_p)
        jobs: list[dict] = []
        if "i2v" in stages:
            jobs += [j | {"stage": "i2v"} for j in build_i2v(portrait)]
        if "retry" in stages:
            data_uri = "data:image/jpeg;base64," + base64.b64encode(
                portrait_p.read_bytes()).decode()
            jobs += [j | {"stage": "retry"} for j in
                     build_retry(data_uri, await upload(client, twoshot_p))]
        if "lipsync" in stages:
            twoshot_img = await upload(client, twoshot_p)
            twoshot_vid = await upload(client, twoshot_vid_p)
            audio_a = await upload(client, audio_a_p)
            audio_b = await upload(client, audio_b_p)
            jobs += [j | {"stage": "lipsync"} for j in
                     build_lipsync(twoshot_img, twoshot_vid, portrait, audio_a, audio_b)]

        print(f"Запускаю {len(jobs)} моделей…\n")
        sem = asyncio.Semaphore(20)
        results = await asyncio.gather(*(run_one(client, j, sem) for j in jobs))

    (OUT / "report.json").write_text(json.dumps(results, indent=2, ensure_ascii=False))
    print("\n" + "=" * 70)
    for r in sorted(results, key=lambda x: (x["stage"], x["status"] != "ok", x["name"])):
        mark = "OK " if r["status"] == "ok" else r["status"].upper()
        extra = r.get("file", r.get("error", ""))[:60]
        print(f"{r['stage']:8} {r['name']:26} {mark:8} {r.get('sec', 0):>4}s  {extra}")
    ok = sum(1 for r in results if r["status"] == "ok")
    print(f"\n{ok}/{len(results)} прошло. Файлы: {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    asyncio.run(main())
