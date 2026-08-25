"""One-off: WTO hookah-lounge pitch scene via Higgsfield Soul (old v1 API).

Submit  POST /v1/text2image/soul   -> {id (job_set), jobs:[...]}
Poll    GET  /v1/job-sets/{id}     -> {jobs:[{status, results:{raw:{url}}}]}
"""
import os
import time
import urllib.request

import httpx

BASE = "https://platform.higgsfield.ai"
KEY = os.environ["HF_API_KEY"]
SECRET = os.environ["HF_SECRET"]
HEADERS = {
    "hf-api-key": KEY,
    "hf-secret": SECRET,
    "Authorization": f"Key {KEY}:{SECRET}",
    "Content-Type": "application/json",
    "Accept": "application/json",
}

PROMPT = (
    "Cinematic photorealistic widescreen 16:9 horizontal scene inside a premium "
    "hookah lounge. Two men sitting across a low dark wooden table on plush leather "
    "sofas, engaged in a focused business conversation — an expert-to-expert dialogue. "
    "On the LEFT: a confident, well-groomed sales ambassador in smart-casual attire "
    "(dark fitted shirt), leaning slightly forward, one hand presenting toward the "
    "product on the table with an open, persuasive gesture. On the RIGHT: the lounge "
    "owner, mid-30s, attentive, arms relaxed, listening with genuine interest. On the "
    "table between them: a premium matte-black-and-gold tobacco jar (luxury branded "
    "packaging) and an ornate black-and-gold hookah bowl with golden crown detailing, "
    "plus a sleek modern hookah standing beside the table with soft wisps of smoke "
    "rising. Warm moody ambient lighting, amber and subtle neon accents, bokeh "
    "background of the lounge, rich textures, gold highlights, shallow depth of field, "
    "35mm lens, professional commercial photography, ultra-detailed, 8k."
)

OUT = "test_output/hookah_scene_01.jpg"


def main():
    os.makedirs("test_output", exist_ok=True)
    with httpx.Client(timeout=60.0) as c:
        r = c.post(
            f"{BASE}/v1/text2image/soul",
            headers=HEADERS,
            json={"params": {
                "prompt": PROMPT,
                "width_and_height": "2048x1152",
                "enhance_prompt": True,
                "quality": "1080p",
                "batch_size": 1,
            }},
        )
        print("submit", r.status_code, r.text[:300])
        r.raise_for_status()
        job_set = r.json().get("id")
        print("job_set =", job_set)

        deadline = time.time() + 300
        last = None
        while True:
            s = c.get(f"{BASE}/v1/job-sets/{job_set}", headers=HEADERS)
            s.raise_for_status()
            jobs = s.json().get("jobs", [])
            statuses = [j.get("status") for j in jobs]
            if statuses != last:
                print("statuses:", statuses)
                last = statuses
            if jobs and all(st == "completed" for st in statuses):
                res = jobs[0].get("results") or {}
                url = (res.get("raw") or {}).get("url") or (res.get("min") or {}).get("url")
                if not url:
                    raise SystemExit(f"completed, no url: {jobs[0]}")
                print("image url:", url)
                urllib.request.urlretrieve(url, OUT)
                print(f"OK -> {OUT}")
                return
            if any(st in ("failed", "nsfw", "error") for st in statuses):
                raise SystemExit(f"job failed: {jobs}")
            if time.time() > deadline:
                raise SystemExit(f"timeout, last={statuses}")
            time.sleep(3)


if __name__ == "__main__":
    main()
