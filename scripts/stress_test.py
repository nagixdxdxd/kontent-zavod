"""A/B test: which text trick forces correct Russian stress on the given voice."""
import asyncio
from pathlib import Path

from app.integrations.elevenlabs import synthesize

VOICE = "xdADm9fX0hNasTe0AGW0"
ACC = "́"
OUT = Path("test_output/stress_test")
OUT.mkdir(parents=True, exist_ok=True)

# Same phrase, 4 stress-encoding methods. Target words: категОрия, флагмАны, маржА, листА.
VARIANTS = {
    "A_plain":  "Категория А — флагманы. Высокая маржа на продаже сигарного листа.",
    "B_accent": f"Катего{ACC}рия А — флагма{ACC}ны. Высо{ACC}кая маржа{ACC} на прода{ACC}же сига{ACC}рного листа{ACC}.",
    "C_capvowel": "КатегОрия А — флагмАны. ВысОкая маржА на продАже сигАрного листА.",
    "D_dash":   "Катег-О-рия А — флаг-мА-ны. Вы-сО-кая мар-жА на про-дА-же си-гА-рно-го лис-тА.",
}


async def main():
    for name, text in VARIANTS.items():
        data = await synthesize(text, VOICE, "narrator")
        (OUT / f"{name}.mp3").write_bytes(data)
        print(f"ok {name}.mp3 ({len(data)} bytes)")


if __name__ == "__main__":
    asyncio.run(main())
