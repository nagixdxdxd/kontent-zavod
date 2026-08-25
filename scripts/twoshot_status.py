"""Submit the two-shot Speak job and print its raw status over ~4 min to see
whether it's queued/processing/failed (vs. our poller just giving up)."""
import asyncio
from pathlib import Path

from scripts.produce_dialog_scene import OUT, api_get, api_post, fetch, upload

T = Path("test_output/twoshot_test")


async def main():
    img = (T / "twoshot.jpg").read_bytes()
    img_url = await upload(img, "image/jpeg")
    aud_url = await upload((OUT / "t0.wav").read_bytes(), "audio/x-wav")
    js = (await api_post("/v1/speak/higgsfield", {"params": {
        "input_image": {"type": "image_url", "image_url": img_url},
        "input_audio": {"type": "audio_url", "audio_url": aud_url},
        "prompt": "Only the left bearded man speaks; the other listens.",
        "quality": "high", "duration": 10, "enhance_prompt": False, "seed": 42,
    }}))["id"]
    print(f"job-set {js}")
    for i in range(16):
        jobs = (await api_get(f"/v1/job-sets/{js}")).get("jobs", [])
        sts = [j.get("status") for j in jobs]
        print(f"[{i*15:>3}s] {sts}")
        if jobs and all(s in ("completed", "failed", "nsfw", "error") for s in sts):
            print("FINAL:", jobs[0].get("results") or jobs[0])
            return
        await asyncio.sleep(15)
    print("still not terminal after 4 min")


if __name__ == "__main__":
    asyncio.run(main())
