"""One-off: animate the WTO hookah scene to a 5s video via Higgsfield DoP (old v1 API).

Submit  POST /v1/image2video/dop  -> {id (job_set), jobs:[...]}
Poll    GET  /v1/job-sets/{id}    -> {jobs:[{status, results:{raw:{url}}}]}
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

IMAGE_URL = os.environ["IMAGE_URL"]
MOTION_DOLLY_IN = "81ca2cd2-05db-4222-9ba0-a32e5185adfb"

PROMPT = (
    "The two men continue their business conversation in the hookah lounge. The man on "
    "the left talks and gestures naturally with his open hand toward the product, "
    "presenting it. The man on the right nods slightly and listens attentively. Thin "
    "wisps of hookah smoke rise and drift slowly. Warm ambient lights glow softly. "
    "Subtle realistic micro-movements, gentle slow camera push-in, cinematic, natural."
)

OUT = "test_output/hookah_scene_01.mp4"


def main():
    os.makedirs("test_output", exist_ok=True)
    with httpx.Client(timeout=60.0) as c:
        r = c.post(
            f"{BASE}/v1/image2video/dop",
            headers=HEADERS,
            json={"params": {
                "model": "dop-preview",
                "prompt": PROMPT,
                "input_images": [{"type": "image_url", "image_url": IMAGE_URL}],
                "motions": [{"id": MOTION_DOLLY_IN, "strength": 0.4}],
            }},
        )
        print("submit", r.status_code, r.text[:300])
        r.raise_for_status()
        job_set = r.json().get("id")
        print("job_set =", job_set)

        deadline = time.time() + 420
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
                print("video url:", url)
                urllib.request.urlretrieve(url, OUT)
                print(f"OK -> {OUT}")
                return
            if any(st in ("failed", "nsfw", "error") for st in statuses):
                raise SystemExit(f"job failed: {jobs}")
            if time.time() > deadline:
                raise SystemExit(f"timeout, last={statuses}")
            time.sleep(4)


if __name__ == "__main__":
    main()
