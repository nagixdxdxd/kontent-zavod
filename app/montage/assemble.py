"""Сборка ролика: резы → ускорение → ритм → биролы → субтитры → интро.

Каждый этап — отдельный проход ffmpeg. Так дороже по времени, чем один
мегафильтр, но каждый промежуточный файл можно посмотреть глазами, когда
что-то поехало, — на монтаже это окупается.
"""
from __future__ import annotations

from pathlib import Path

from loguru import logger

from app.montage import ffmpeg
from app.montage.broll import BRollSlot
from app.montage.clean import KeepRange
from app.montage.rhythm import Shot
from app.montage.stylekit import StyleKit

_MAX_KEEPS = 120  # потолок на размер фильтрграфа
_ROOT = Path(__file__).resolve().parents[2]

_V_ENC = ("-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p")
_A_ENC = ("-c:a", "aac", "-b:a", "192k", "-ar", "48000")


def _cap_keeps(keeps: list[KeepRange]) -> list[KeepRange]:
    """Схлопывает самые мелкие вырезы, пока фрагментов не станет ≤ потолка."""
    keeps = sorted(keeps, key=lambda k: k.start)
    while len(keeps) > _MAX_KEEPS:
        gaps = [(keeps[i + 1].start - keeps[i].end, i) for i in range(len(keeps) - 1)]
        _, i = min(gaps)
        merged = KeepRange(keeps[i].start, keeps[i + 1].end, f"{keeps[i].text} {keeps[i + 1].text}".strip())
        keeps[i : i + 2] = [merged]
    return keeps


def _escape_filter_path(path: Path) -> str:
    return str(path).replace("\\", "/").replace(":", r"\:")


def _scale_pad(kit: StyleKit) -> str:
    return (
        f"scale={kit.width}:{kit.height}:force_original_aspect_ratio=decrease,"
        f"pad={kit.width}:{kit.height}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1"
    )


async def cut_and_speed(src: Path, keeps: list[KeepRange], kit: StyleKit, out: Path) -> Path:
    """Вырезает паузы, склеивает встык, ускоряет и приводит к формату кита."""
    keeps = _cap_keeps(keeps)
    speed = kit.speed or 1.0

    parts: list[str] = []
    labels: list[str] = []
    for i, k in enumerate(keeps):
        parts.append(f"[0:v]trim=start={k.start:.3f}:end={k.end:.3f},setpts=PTS-STARTPTS[v{i}]")
        parts.append(f"[0:a]atrim=start={k.start:.3f}:end={k.end:.3f},asetpts=PTS-STARTPTS[a{i}]")
        labels.append(f"[v{i}][a{i}]")
    parts.append(f"{''.join(labels)}concat=n={len(keeps)}:v=1:a=1[vc][ac]")
    parts.append(f"[vc]setpts=PTS/{speed},fps={kit.fps},{_scale_pad(kit)}[vout]")
    parts.append(f"[ac]atempo={speed}[aout]")

    await ffmpeg.run_checked(
        "ffmpeg", "-y", "-i", str(src),
        "-filter_complex", ";".join(parts),
        "-map", "[vout]", "-map", "[aout]",
        *_V_ENC, *_A_ENC,
        str(out),
    )
    logger.info("assemble.cut_and_speed: {} фрагментов, скорость ×{}", len(keeps), speed)
    return out


async def apply_rhythm(src: Path, shots: list[Shot], kit: StyleKit, out: Path) -> Path:
    """Наезд/отъезд по карте ритмов — из статичной головы получается монтаж.

    Каждый план режется отдельным сегментом со своим фиксированным кропом:
    менять размер кропа по времени внутри одной цепочки ffmpeg не даёт —
    размер кадра на выходе фильтра обязан быть постоянным.
    """
    active = [s for s in shots if s.zoom > 1.0]
    if not active or len(shots) < 2:
        return src

    parts: list[str] = []
    labels: list[str] = []
    for i, shot in enumerate(shots):
        zoom = max(1.0, shot.zoom)
        cw = int(kit.width / zoom) // 2 * 2
        ch = int(kit.height / zoom) // 2 * 2
        parts.append(
            f"[0:v]trim=start={shot.start:.3f}:end={shot.end:.3f},setpts=PTS-STARTPTS,"
            f"crop={cw}:{ch}:(iw-{cw})/2:(ih-{ch})/2,"
            f"scale={kit.width}:{kit.height},setsar=1[s{i}]"
        )
        labels.append(f"[s{i}]")
    parts.append(f"{''.join(labels)}concat=n={len(shots)}:v=1:a=0[vout]")

    await ffmpeg.run_checked(
        "ffmpeg", "-y", "-i", str(src),
        "-filter_complex", ";".join(parts),
        "-map", "[vout]", "-map", "0:a",
        *_V_ENC, "-c:a", "copy",
        str(out),
    )
    logger.info("assemble.apply_rhythm: {} наездов из {} планов", len(active), len(shots))
    return out


async def overlay_broll(src: Path, slots: list[BRollSlot], kit: StyleKit, out: Path) -> Path:
    """Перебивки поверх спикера — картинка меняется, звук остаётся."""
    slots = [s for s in slots if s.path and s.path.exists()]
    if not slots:
        return src

    inputs: list[str] = ["-i", str(src)]
    parts: list[str] = []
    for i, slot in enumerate(slots, start=1):
        inputs += ["-i", str(slot.path)]
        parts.append(
            f"[{i}:v]trim=start=0:end={slot.duration:.3f},setpts=PTS-STARTPTS+{slot.start:.3f}/TB,"
            f"scale={kit.width}:{kit.height}:force_original_aspect_ratio=increase,"
            f"crop={kit.width}:{kit.height},setsar=1[b{i}]"
        )

    chain = "[0:v]"
    for i, slot in enumerate(slots, start=1):
        label = f"[ov{i}]" if i < len(slots) else "[vout]"
        parts.append(
            f"{chain}[b{i}]overlay=enable='between(t,{slot.start:.3f},{slot.end:.3f})':"
            f"eof_action=pass{label}"
        )
        chain = label

    await ffmpeg.run_checked(
        "ffmpeg", "-y", *inputs,
        "-filter_complex", ";".join(parts),
        "-map", "[vout]", "-map", "0:a",
        *_V_ENC, "-c:a", "copy",
        str(out),
    )
    logger.info("assemble.overlay_broll: {} перебивок вклеено", len(slots))
    return out


async def burn_subtitles(src: Path, ass_path: Path, kit: StyleKit, out: Path) -> Path:
    fonts_dir = _ROOT / "fonts"
    vf = f"subtitles='{_escape_filter_path(ass_path)}'"
    if fonts_dir.exists():
        vf += f":fontsdir='{_escape_filter_path(fonts_dir)}'"
    await ffmpeg.run_checked(
        "ffmpeg", "-y", "-i", str(src),
        "-vf", vf, "-c:a", "copy", *_V_ENC,
        str(out),
    )
    logger.info("assemble.burn_subtitles: субтитры вшиты ({})", kit.subtitles.font)
    return out


async def prepend_intro(src: Path, kit: StyleKit, out: Path) -> Path:
    """Брендированное интро встык, без переходов."""
    intro = kit.resolve(kit.intro.clip_path)
    if intro is None:
        return src

    parts = [
        f"[0:v]{_scale_pad(kit)},fps={kit.fps}[iv]",
        f"[1:v]{_scale_pad(kit)},fps={kit.fps}[mv]",
        "[0:a]aformat=sample_rates=48000:channel_layouts=stereo[ia]",
        "[1:a]aformat=sample_rates=48000:channel_layouts=stereo[ma]",
        "[iv][ia][mv][ma]concat=n=2:v=1:a=1[vout][aout]",
    ]
    await ffmpeg.run_checked(
        "ffmpeg", "-y", "-i", str(intro), "-i", str(src),
        "-filter_complex", ";".join(parts),
        "-map", "[vout]", "-map", "[aout]",
        *_V_ENC, *_A_ENC,
        str(out),
    )
    logger.info("assemble.prepend_intro: {}", intro.name)
    return out
