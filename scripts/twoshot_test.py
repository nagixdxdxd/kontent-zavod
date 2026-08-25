"""Feasibility probe: can Higgsfield Speak drive ONE speaker inside a two-shot
(both interlocutors visible) without flapping the listener's mouth?

Generates a locked two-shot, runs Speak with turn-0 audio (ambassador speaking),
then dumps frames so we can judge whether the listener stays stable.
"""
import asyncio
import subprocess
from pathlib import Path

from scripts.produce_dialog_scene import OUT, SETTING, api_post, fetch, poll, upload

T = Path("test_output/twoshot_test")
T.mkdir(parents=True, exist_ok=True)

TWOSHOT = (
    "Photorealistic cinematic WIDE 16:9 two-shot, locked static camera, both subjects fully in "
    "frame. TWO men seated at a premium hookah lounge bar counter, turned three-quarter toward "
    "each other. LEFT man: confident mature WTO sales ambassador, short dark hair, neat short "
    "beard, dark fitted shirt, speaking. RIGHT man: thoughtful mature hookah lounge owner, navy "
    f"shirt, clean-shaven, listening. {SETTING}"
)


async def main():
    img_p = T / "twoshot.jpg"
    if img_p.exists():
        img = img_p.read_bytes()
    else:
        js = (await api_post("/v1/text2image/soul", {"params": {
            "prompt": TWOSHOT, "width_and_height": "2048x1152",
            "enhance_prompt": True, "quality": "1080p", "batch_size": 1}}))["id"]
        img = await fetch(await poll(js, "twoshot"))
        img_p.write_bytes(img)
        print("twoshot image generated")
    img_url = await upload(img, "image/jpeg")

    wav = OUT / "t0.wav"  # ambassador's first line (already synthesized)
    aud_url = await upload(wav.read_bytes(), "audio/x-wav")

    js = (await api_post("/v1/speak/higgsfield", {"params": {
        "input_image": {"type": "image_url", "image_url": img_url},
        "input_audio": {"type": "audio_url", "audio_url": aud_url},
        "prompt": "Only the LEFT man (dark shirt, beard) speaks to his partner; the RIGHT man "
                  "stays silent and still, just listening. Natural lip sync on the speaker only, "
                  "subtle head movement, locked camera, no other motion.",
        "quality": "high", "duration": 10, "enhance_prompt": False, "seed": 42,
    }}))["id"]
    raw = T / "twoshot_speak.mp4"
    raw.write_bytes(await fetch(await poll(js, "speak twoshot")))
    print(f"speak clip -> {raw}")

    for t in (0.5, 2.0, 3.5, 5.0):
        subprocess.run(["ffmpeg", "-y", "-ss", str(t), "-i", str(raw),
                        "-frames:v", "1", str(T / f"frame_{t}.jpg")],
                       check=True, capture_output=True)
    print("frames dumped")


if __name__ == "__main__":
    asyncio.run(main())
