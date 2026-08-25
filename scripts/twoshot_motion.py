"""Decide objectively which face Speak actually animated.

For the A-clip (A should speak) and B-clip (B should speak), sample frames and
measure temporal variance of the mouth region for LEFT vs RIGHT face. The
animated (speaking) face has much higher variance. If LEFT dominates in BOTH
clips, Speak ignores the prompt and always drives the same face.
"""
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image

T = Path("test_output/twoshot_test")
# mouth-region boxes in the 1280x704 Speak output (x0,y0,x1,y1)
LEFT_MOUTH = (360, 270, 470, 340)
RIGHT_MOUTH = (820, 280, 940, 360)


def sample(clip: Path, n=24):
    d = T / f"_m_{clip.stem}"
    d.mkdir(exist_ok=True)
    subprocess.run(["ffmpeg", "-y", "-i", str(clip), "-vf", f"fps=8,scale=1280:704",
                    str(d / "f_%03d.png")], check=True, capture_output=True)
    return sorted(d.glob("f_*.png"))


def region_var(frames, box):
    stack = np.stack([np.asarray(Image.open(f).convert("L").crop(box), float) for f in frames])
    # mean over time of per-pixel temporal std → overall motion energy in the region
    return float(stack.std(axis=0).mean())


for clip in ("twoshot_speak.mp4", "twoshot_speak_B.mp4"):
    p = T / clip
    if not p.exists():
        print(f"{clip}: MISSING")
        continue
    fr = sample(p)
    lv = region_var(fr, LEFT_MOUTH)
    rv = region_var(fr, RIGHT_MOUTH)
    who = "LEFT" if lv > rv else "RIGHT"
    print(f"{clip:24s} left_mouth_motion={lv:6.2f}  right_mouth_motion={rv:6.2f}  "
          f"-> animated: {who}  (ratio L/R={lv/max(rv,0.01):.2f})")
