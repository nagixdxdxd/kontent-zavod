"""Make-or-break test: on the SAME two-shot, ask Speak to animate the RIGHT man
(turn-1 audio = owner's line). If the right face moves and the left stays still,
the alternating-speaker two-shot works. If the left moves again, Speak ignores
which face we want and the approach needs rethinking.
"""
import asyncio
import subprocess
from pathlib import Path

from scripts.produce_dialog_scene import OUT, api_get, api_post, fetch, upload

T = Path("test_output/twoshot_test")


async def main():
    img_url = await upload((T / "twoshot.jpg").read_bytes(), "image/jpeg")
    aud_url = await upload((OUT / "t1.wav").read_bytes(), "audio/x-wav")  # owner's line (B)
    js = (await api_post("/v1/speak/higgsfield", {"params": {
        "input_image": {"type": "image_url", "image_url": img_url},
        "input_audio": {"type": "audio_url", "audio_url": aud_url},
        "prompt": "Only the RIGHT man (bald, navy shirt) speaks to his partner now; the LEFT "
                  "bearded man stays silent and just listens. Lip sync on the right man only, "
                  "locked camera.",
        "quality": "high", "duration": 5, "enhance_prompt": False, "seed": 42,
    }}))["id"]
    print(f"job-set {js}")
    for _ in range(240):  # up to ~60 min (queue is congested)
        jobs = (await api_get(f"/v1/job-sets/{js}")).get("jobs", [])
        st = [j.get("status") for j in jobs]
        if jobs and all(s == "completed" for s in st):
            r = jobs[0].get("results") or {}
            url = (r.get("raw") or {}).get("url") or (r.get("min") or {}).get("url")
            raw = T / "twoshot_speak_B.mp4"
            raw.write_bytes(await fetch(url))
            for t in (0.5, 1.5, 2.5, 3.5):
                subprocess.run(["ffmpeg", "-y", "-ss", str(t), "-i", str(raw),
                                "-frames:v", "1", str(T / f"B_frame_{t}.jpg")],
                               check=True, capture_output=True)
            print("B_DONE frames dumped")
            return
        if any(s in ("failed", "nsfw", "error") for s in st):
            print("B_FAILED", st)
            return
        await asyncio.sleep(15)
    print("B_TIMEOUT still queued")


if __name__ == "__main__":
    asyncio.run(main())
