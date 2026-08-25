"""Короткий ролик в духе инстаграм-хуков: говорящий герой и склейка каждые две секунды.

Заказчик принёс образцы (`test_output/видео хз каком модели`) — говорящая голова
в абсурдной локации, тридцать склеек за минуту, вшитые субтитры по два-три слова.
Разбор показал главное: локация ТАМ ОДНА, а тридцать склеек — это перебор ракурсов
одного и того же дубля. Значит, платить за тридцать клипов не нужно.

Отсюда рецепт, который здесь и собран:

1. один кадр героя (2 кредита);
2. наша озвучка целиком — голос один на весь ролик;
3. ОДИН дубль с речью: Seedance ведёт губы под наш голос (9 кредитов за секунду);
4. ракурсы — кропы того же дубля. Это бесплатно и, главное, не рвёт синхрон:
   картинка и звук остаются из одного дубля;
5. субтитры по словам: тайминги берём из расшифровки, а не на глаз.

    python -m scripts.reels_pilot dorogo
    python -m scripts.reels_pilot vecher
"""
from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path

from loguru import logger

from app.config import settings
from app.integrations import higgsfield_mcp, media, whisperx
from app import voice

OUT = Path("test_output/reels")
FPS = 25
# Склейка каждые две секунды — замер по образцу: 30 склеек на 67 секунд.
CUT_SEC = 2.0
# Кропы одного дубля: общий, поясной, крупный. Числа — доля кадра и центр.
ANGLES = [
    ("общий", 1.00, 0.50, 0.50),
    ("крупный", 0.62, 0.50, 0.42),
    ("поясной", 0.80, 0.50, 0.46),
    ("крупный сбоку", 0.62, 0.58, 0.42),
]

REELS = {
    "dorogo": {
        "text": (
            "Твой табак дороже конкурента вдвое. И дешевле в чаше. "
            "Смотри. Обычного нужно двадцать три грамма. Нашего восемь. "
            "Сырья в чаше на двести сорок восемь рублей против двухсот девяноста девяти. "
            "Дороже килограмм. Дешевле вечер."
        ),
        "look": (
            "A man in his thirties sits at a small table with a vintage silver microphone "
            "in the middle of a sand desert at golden hour, a white yacht parked absurdly "
            "on the dunes behind him, he looks straight into the lens and talks, calm and "
            "amused, linen shirt, warm rim light, cinematic 50mm at f2, shallow depth of "
            "field, film grain, no signage, no lettering, no logos anywhere in frame"
        ),
    },
    "vecher": {
        "text": (
            "Гость платит не за табак. Он платит за вечер. "
            "Чаша живёт полтора часа. Столик приносит две тысячи двести. "
            "Табака в ней на восемь грамм. Считай не цену банки, а цену вечера."
        ),
        "look": (
            "A man in his thirties sits in a deep velvet armchair on a rooftop at dusk, a "
            "low brass table with a hookah beside him, city lights far below, he looks "
            "straight into the lens and talks, calm and amused, dark shirt, warm practical "
            "light, cinematic 50mm at f2, shallow depth of field, film grain, no signage, "
            "no lettering, no logos anywhere in frame"
        ),
    },
}


def sh(*args: str) -> None:
    subprocess.run(args, check=True)


def seconds(path: Path) -> float:
    out = subprocess.run(["ffmpeg", "-i", str(path)], capture_output=True, text=True).stderr
    line = next(line for line in out.splitlines() if "Duration" in line)
    h, m, s = line.split("Duration:")[1].split(",")[0].strip().split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def _chunks(words: list[tuple[float, float, str]],
            per: int = 3) -> list[tuple[float, float, str]]:
    """Субтитры по два-три слова — так их успевают прочесть между склейками.

    Расшифровка отдаёт готовые тройки (начало, конец, слово), см.
    `app/integrations/whisperx.py`.
    """
    out: list[tuple[float, float, str]] = []
    for i in range(0, len(words), per):
        group = words[i:i + per]
        start = float(group[0][0])
        end = float(group[-1][1])
        text = " ".join(str(w[2]).strip() for w in group).strip()
        if text:
            out.append((start, max(end, start + 0.4), text.upper()))
    return out


def _ass(cues: list[tuple[float, float, str]], dest: Path) -> None:
    def ts(t: float) -> str:
        cs = int(round(t * 100))
        h, cs = divmod(cs, 360000)
        m, cs = divmod(cs, 6000)
        s, cs = divmod(cs, 100)
        return f"{h}:{m:02d}:{s:02d}.{cs:02d}"

    # Крупно и жирно, как в образце: при склейке каждые две секунды глаз держится
    # за подпись, а не за кадр. Тонкий шрифт на 74 читался как сноска.
    head = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1920\nPlayResY: 1080\n"
        "WrapStyle: 2\n\n"
        "[V4+ Styles]\n"
        "Format: Name,Fontname,Fontsize,PrimaryColour,OutlineColour,BackColour,Bold,Italic,"
        "BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding\n"
        "Style: Hook,PT Sans Narrow,120,&H00FFFFFF,&H00000000,&HB0000000,-1,0,1,6,3,2,"
        "120,120,90,204\n\n"
        "[Events]\nFormat: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n"
    )
    lines = [f"Dialogue: 0,{ts(a)},{ts(b)},Hook,,0,0,0,,{text}" for a, b, text in cues]
    dest.write_text(head + "\n".join(lines) + "\n", "utf-8")


def _angle_filter(index: int) -> str:
    """Кроп-ракурс: та же съёмка, другой план. Синхрон при этом цел."""
    _, scale, cx, cy = ANGLES[index % len(ANGLES)]
    if scale >= 0.999:
        return "null"
    return (f"crop=iw*{scale}:ih*{scale}:(iw-iw*{scale})*{cx}:(ih-ih*{scale})*{cy},"
            f"scale=1920:1080")


async def build(name: str) -> Path:
    spec = REELS[name]
    work = OUT / name
    work.mkdir(parents=True, exist_ok=True)

    mp3 = work / "voice.mp3"
    if not mp3.exists():
        mp3.write_bytes(await voice.speak(spec["text"], settings.story_voice_id,
                                          speaker="narrator"))
    wav = work / "voice.wav"
    if not wav.exists():
        sh("ffmpeg", "-y", "-v", "error", "-i", str(mp3), "-ar", "44100", "-ac", "1", str(wav))
    speech = seconds(wav)
    logger.info("{}: озвучка {:.1f}с", name, speech)

    still = work / "still.png"
    if not still.exists():
        still.write_bytes(await media.image(spec["look"], aspect="16:9"))

    take = work / "take.mp4"
    if not take.exists():
        # Смета до съёмки — та же, что у роликов из бота. Она же дожмёт баланс,
        # если до автопополнения осталось совсем чуть-чуть.
        await media.preflight(round(speech) * settings.dialog_credits_per_second,
                              what=f"дубль на {speech:.0f} секунд")
        logger.info("{}: снимаю дубль с речью, {:.0f}с ≈ {:.0f} кредитов",
                    name, speech, round(speech) * 9)
        take.write_bytes(await higgsfield_mcp.animate_speaking(
            still.read_bytes(), wav.read_bytes(),
            "He talks straight into the lens, calm and amused, small natural head moves",
            duration=speech,
        ))

    # Субтитры по словам: тайминги из расшифровки нашей же дорожки.
    cues = _chunks(await whisperx.words(mp3.read_bytes(), "voice.mp3"))
    subs = work / "subs.ass"
    _ass(cues, subs)

    # Нарезка: каждые две секунды тот же дубль, но другим ракурсом.
    clip_len = seconds(take)
    parts: list[Path] = []
    index = 0
    start = 0.0
    while start < clip_len - 0.2:
        piece = work / f"cut_{index:02d}.mp4"
        length = min(CUT_SEC, clip_len - start)
        sh("ffmpeg", "-y", "-v", "error", "-ss", f"{start:.2f}", "-i", str(take),
           "-t", f"{length:.2f}", "-vf", f"{_angle_filter(index)},fps={FPS}",
           "-c:v", "libx264", "-crf", "16", "-preset", "medium", "-an", str(piece))
        parts.append(piece)
        start += length
        index += 1
    logger.info("{}: {} склеек по {:.0f}с", name, len(parts), CUT_SEC)

    lst = work / "parts.txt"
    lst.write_text("".join(f"file '{p.resolve()}'\n" for p in parts))
    silent = work / "silent.mp4"
    sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
       "-c", "copy", str(silent))

    dest = OUT / f"reel_{name}.mp4"
    sh("ffmpeg", "-y", "-v", "error", "-i", str(silent), "-i", str(wav),
       "-vf", f"ass={subs}", "-c:v", "libx264", "-crf", "17", "-preset", "medium",
       "-c:a", "aac", "-b:a", "160k", "-shortest", str(dest))
    logger.info("{}: готово — {}", name, dest)
    return dest


async def main() -> None:
    names = sys.argv[1:] or list(REELS)
    for name in names:
        await build(name)


if __name__ == "__main__":
    asyncio.run(main())
