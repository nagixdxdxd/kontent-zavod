"""Живой ролик «Почему так дорого»: сначала генерим движение, потом липсинк.

Отличие от `objection_bench`: база каждой реплики — не застывший кадр, а
сгенерированное видео с жестами, мимикой и живым фоном. Липсинк ложится
поверх уже движущейся сцены, поэтому губы шевелятся в живом кадре, а не на
фотографии. Камера намеренно зафиксирована — иначе кроп под липсинк уедет с лица.

    python -m scripts.objection_live still    # кадр с банкой WTO
    python -m scripts.objection_live voice    # озвучка eleven_v3 с эмоциями
    python -m scripts.objection_live base kling-2.5 seedance hailuo   # живые базы
    python -m scripts.objection_live sync kling-2.5                   # липсинк поверх
    python -m scripts.objection_live assemble
"""
from __future__ import annotations

import asyncio
import subprocess
import sys
import wave
from pathlib import Path

import httpx
import numpy as np

from scripts.objection_bench import (  # переиспользуем клиент и утилиты стенда
    API, HEADERS, OUT as BENCH_OUT, ROOT, dur, env, fetch, predict, sh, upload,
)

OUT = ROOT / "test_output" / "objection_live"
STILL = OUT / "still.png"
RAW = OUT / "raw"
# Откалибровано по кадру frontal/f2 (лица развёрнуты в камеру):
# центры голов — (459, 281) и (1435, 318), рты — (480, 404) и (1412, 439).
FACE = {"manager": (79, 0, 760), "owner": (1055, 0, 760)}
# Рот в координатах КРОПА — для проверки, попал ли липсинк в голос.
MOUTH_CROP = {"manager": (401, 404), "owner": (357, 439)}
SYNC_MIN = 0.15  # ниже этого связь считаем отсутствующей

# Вклеивать надо ТОЛЬКО голову. Если смешивать весь кроп 760×760, его край режет
# кисти рук: половина руки приходит из липсинк-версии, половина из базы, и на
# мягком стыке они складываются в полупрозрачные двойные пальцы. Маска ограничена
# головой, руки остаются целиком из базы. Координаты — внутри кропа.
MASK_BOX = {"manager": (230, 111, 300, 340), "owner": (230, 148, 300, 340)}
MASK_BLUR = 34


def feather_mask(who: str, side: int) -> Path:
    mx, my, mw, mh = MASK_BOX[who]
    dest = OUT / "base" / f"mask_{who}_{side}_{MASK_BLUR}.png"
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        sh("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
           f"color=c=black:s={side}x{side}", "-vf",
           f"drawbox=x={mx}:y={my}:w={mw}:h={mh}:color=white:t=fill,"
           f"gblur=sigma={MASK_BLUR}", "-frames:v", "1", str(dest))
    return dest


def composite(base: Path, face: Path, who: str, dest: Path) -> Path:
    x, y, side = FACE[who]
    mask = feather_mask(who, side)
    dest.parent.mkdir(parents=True, exist_ok=True)
    sh("ffmpeg", "-y", "-v", "error", "-i", str(base), "-i", str(face), "-i", str(mask),
       "-filter_complex",
       f"[1:v]scale={side}:{side},setpts=PTS-STARTPTS,format=rgba[f];"
       f"[2:v]format=gray[m];[f][m]alphamerge[fa];[0:v][fa]overlay={x}:{y}:shortest=0",
       "-r", "25", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "medium", "-an",
       str(dest))
    return dest


async def cmd_recomposite() -> None:
    """Пересборка вклейки из сохранённых сырых выходов — без обращений к API."""
    model = sys.argv[2] if len(sys.argv) > 2 else "seedance"
    for i, t in enumerate(TURNS):
        who = t["who"]
        other = "manager" if who == "owner" else "owner"
        base = OUT / "base" / model / f"{i:02d}_{who}.mp4"
        hush_raw = RAW / f"chainhush_{model}_{i:02d}.mp4"
        sync_raw = RAW / f"chainsync_{model}_{i:02d}.mp4"
        if not (base.exists() and hush_raw.exists() and sync_raw.exists()):
            print(f"  ! {model}/{i:02d}: нет исходников, пропускаю")
            continue
        step1 = composite(base, hush_raw, other, OUT / "hushed" / model / f"{i:02d}_{who}.mp4")
        composite(step1, sync_raw, who, OUT / "turns" / model / f"{i:02d}_{who}.mp4")
        print(f"  ✓ {model}/{i:02d}_{who}.mp4")
# Оверлей обязан ПЕРЕКРЫВАТЬ сгенерированную этикетку целиком, иначе её кольцо
# торчит по краям и читается как два логотипа друг на друге. Замерено по кадру:
# крышка занимает 232×216 с левым верхним углом (884, 754).
LOGO_BOX = (884, 754, 232, 216)  # x, y, ширина, высота
# С цепочкой реплик банка неизбежно уползает от кадра к кадру, поэтому статичный
# оверлей больше не годится: бренд теперь впечатан в сам кадр крупными буквами WTO.
LOGO_OVERLAY = False
LOGO_ALPHA = 0.95

# --- кадр -------------------------------------------------------------------

STILL_PROMPT = (
    "Photorealistic documentary photograph, medium wide two-shot: two men sitting "
    "face to face at a dark walnut table in an upscale hookah lounge. On the left, a "
    "sales manager in his thirties, short dark hair, neat stubble, charcoal shirt. On "
    "the right, a lounge owner in his forties, greying temples, close beard, dark "
    "green shirt, arms folded, skeptical. On the table between them, closer to the "
    "left man, stands a round matte black premium tobacco tin. Three large bold gold "
    "letters — W T O — are printed across the centre of its flat lid, big, clean and "
    "perfectly legible, with no other text or ornament on the lid. Two "
    "glasses of tea set well apart from both men's hands. Tack-sharp focus on both "
    "faces with crisp fine detail and clearly resolved skin texture — a moderately "
    "deep depth of field, only the far background softly out of focus. "
    "Warm tungsten key light, deep amber and teal bokeh, other "
    "patrons at far tables, shot on 35mm film, shallow depth of field, visible skin "
    "pores, natural film grain, cinematic colour grade, 16:9."
)

# --- режиссура --------------------------------------------------------------

SCENE = (
    # Без разворота к камере липсинк не цепляется за лицо: в профиль связь правки
    # с голосом падает с 0.38 до 0.036. Держим лица открытыми в кадр.
    "Both men stay turned TOWARD THE CAMERA in three-quarter view throughout — their "
    "faces never turn into profile, both eyes and the mouth of each man stay visible "
    "to the lens; they address each other with their eyes and small head tilts only. "
    "locked-off tripod shot, camera completely static, both men stay in frame. "
    "Lighting stays exactly as in the source frame from start to finish: warm amber "
    "key light and one teal accent, no colour shift, no changing light colours. "
    "All movement is slow, calm and deliberate — hands move unhurriedly and stay "
    "sharp, never blurring or smearing. Hands stay low over the table surface and "
    "never pass in front of the tea glasses or the tin — the model renders "
    "see-through fingers wherever a hand overlaps glass. "
    "Background alive: patrons moving at far tables, thin hookah smoke drifting "
    "through the light, warm lamp light flickering, a waiter crossing far behind. "
    "Photorealistic live-action, 35mm film grain, natural skin texture and pores."
)
NEGATIVE = (
    "cartoon, anime, animation, 3d render, cgi, illustration, plastic skin, beauty "
    "filter, smooth skin, frozen background, static image, still photo, camera pan, "
    "camera zoom, camera push in, morphing face, warping, extra fingers, text, watermark, "
    # слушатель не должен открывать рот — иначе речь визуально уходит не тому
    "both men talking at the same time, listener speaking, listener moving his lips, "
    "listener mouthing words, second person talking, "
    # артефакты, которые вылезли на прошлом прогоне
    "duplicate hand, extra hand, third hand, extra arm, duplicated head, extra head, "
    "duplicate ear, extra ear, deformed ear, doubled facial features, ghosting, "
    "double exposure, motion smear, overlapping limbs, blurred hands, "
    # свет уезжал в малиновый к концу дубля — стык реплик после этого прыгает
    "magenta light, purple light, pink light, disco lighting, colour shift, "
    "changing light colour, strobe, profile view, side view, face turned away, "
    "head turned to the side, back of the head, "
    # призрачный второй контур плеча на движении корпуса и прозрачные пальцы
    # там, где кисть перекрывает стакан
    "double shoulder, duplicated shoulder seam, ghost limb, trailing outline, "
    "motion trail, afterimage, transparent hand, see-through fingers, "
    "hand overlapping glass, hand in front of glass, "
    "deformed hands, melting fingers, distorted logo, unreadable label, "
    # банку нельзя открывать или сдвигать — на её крышку ложится настоящий логотип
    "open tin, opened lid, lid removed, tobacco visible, hand holding the tin, "
    "tin moving, tin lifted, tilted tin"
)
# Кто молчит — тот молчит явно. Без этого модель «разговаривает» обоими.
# Слушатель обязан быть неподвижен корпусом: именно на смещении торса Seedance
# оставляет призрачный второй контур плеча.
_STILL_BODY = ("His torso stays completely still — he does not lean forward or back "
               "and does not shift his shoulders; only his eyes, eyebrows and small "
               "head turns move.")
SILENT = {
    "manager": "ONLY the man on the RIGHT is speaking. The man on the LEFT is SILENT: "
               "his lips stay pressed together, his jaw does not move, he never opens "
               "his mouth — he only listens and reacts with his eyes and eyebrows. "
               + _STILL_BODY,
    "owner": "ONLY the man on the LEFT is speaking. The man on the RIGHT is SILENT: "
             "his lips stay pressed together, his jaw does not move, he never opens "
             "his mouth — he only listens and reacts with his eyes and eyebrows. "
             + _STILL_BODY,
}

# Реплика = кто говорит + что делает в кадре + эмоция в голосе.
# В реплике 3 менеджер поднимает банку WTO этикеткой в камеру — так логотип
# попадает в кадр действием, а не наклейкой поверх картинки.
TURNS = [
    {
        "who": "owner",
        "text": "[skeptical] Слушай, я посмотрел прайс. Почему так дорого? [pause] "
                "У меня весь бар работает на табаке втрое дешевле.",
        "action": "the older man on the right leans back, arms crossed, taps the price "
                  "list with two fingers, raises his eyebrows in open skepticism and "
                  "shakes his head slightly while speaking; the younger man listens, "
                  "blinking, waiting his turn",
    },
    {
        "who": "manager",
        "text": "[calm] Смотрите... вы сейчас сравниваете цену за банку. "
                "А считать надо цену за чашку.",
        "action": "the younger man on the left leans in slightly, opens his palm toward "
                  "the table in a calm explaining gesture, steady confident eye contact; "
                  "the older man listens with folded arms, tilting his head",
    },
    {
        "who": "owner",
        "text": "[dismissive] И что это меняет? Банка есть банка, деньги я плачу за неё.",
        "action": "the older man shrugs dismissively, one eyebrow raised, tilts his head "
                  "and gestures at the tin with the back of his hand; the younger man "
                  "nods slowly, unbothered",
    },
    {
        "who": "manager",
        "text": "[firmly] Меняет всё. Это не лист, а экстракт. [pause] "
                "Где обычному нужно двадцать грамм — нам хватает семи.",
        # Банку намеренно НЕ поднимаем: в движении модели размывают мелкий текст
        # логотипа. Она стоит неподвижно, а настоящий логотип кладём оверлеем.
        # Руки держим ПОДАЛЬШЕ от банки: настоящий логотип кладётся оверлеем и
        # нарисовался бы поверх пальцев. Банка просто стоит в кадре закрытой.
        "action": "the younger man makes a precise explaining gesture with both hands "
                  "held high near his own chest, well away from the table, pinching "
                  "thumb and index finger to show a small amount; nobody touches the "
                  "tobacco tin, it stays closed and perfectly still on the table; the "
                  "older man listens intently, leaning back",
    },
    {
        "who": "owner",
        "text": "[thoughtful] Допустим... Но гость-то готов платить за такую чашку?",
        "action": "the older man uncrosses his arms, leans in, narrows his eyes with "
                  "cautious interest and rubs his chin; the younger man holds a small "
                  "confident smile",
    },
    {
        "who": "manager",
        "text": "[confident] Из банки — ровно две премиальных чашки. Каждая втрое дороже. "
                "[pause] Считайте маржу, а не ценник.",
        "action": "the younger man raises two fingers to count, makes a firm decisive "
                  "gesture with his hand and gives a slight nod at the end with a "
                  "confident half-smile; the older man finally nods back",
    },
]

VOICES = {"manager": "ELEVENLABS_VOICE_ID_AMBASSADOR", "owner": "ELEVENLABS_VOICE_ID_PARTNER"}

# Живость важнее ровности: низкая stability + высокий style = интонация вместо диктора.
V3_SETTINGS = {"manager": {"stability": 0.40, "style": 0.55, "similarity_boost": 0.80,
                           "use_speaker_boost": True},
               "owner":   {"stability": 0.35, "style": 0.65, "similarity_boost": 0.80,
                           "use_speaker_boost": True}}


# На крышку банки кладётся настоящий логотип, поэтому она обязана оставаться
# закрытой, неподвижной и развёрнутой крышкой в камеру во ВСЕХ репликах.
TIN_STATIC = ("The round black and gold tobacco tin on the table never moves: it stays "
              "closed, upright and perfectly still, its flat circular lid always facing "
              "the camera straight on. Nobody touches, lifts, tilts or opens it.")


# Говорящего модель норовит развернуть к собеседнику — тогда липсинк слепнет.
# Требование адресовать реплику в камеру держим отдельной строкой и первым делом.
SPEAKER_FACING = (
    "The SPEAKING man keeps his face turned toward the camera for the whole shot — "
    "he never rotates into profile to look at the other man, he addresses him with "
    "sideways glances and small head tilts only, while his mouth stays fully visible "
    "to the lens.")


def prompt_for(turn: dict, model: str) -> str:
    silent = SILENT["manager" if turn["who"] == "owner" else "owner"]
    # Требование «второй молчит» ставим ПЕРВЫМ: в хвосте промта модели его теряют.
    if model == "hailuo":  # оптимизатор Hailuo перебивает длинные описания
        return (f"{SPEAKER_FACING} {silent} {turn['action']}. {TIN_STATIC} "
                "Static locked camera, photorealistic live-action.")
    return f"{SPEAKER_FACING} {silent} {turn['action']}. {TIN_STATIC} {SCENE}"


# --- модели живой базы ------------------------------------------------------

def base_payload(model: str, img: str, turn: dict, seconds: float) -> tuple[str, dict]:
    p = prompt_for(turn, model)
    if model == "kling-2.5":
        return "kwaivgi/kling-v2.5-turbo-pro", {
            "start_image": img, "prompt": p, "negative_prompt": NEGATIVE,
            "duration": 5 if seconds <= 5.2 else 10}
    if model == "kling-3":
        return "kwaivgi/kling-v3-video", {
            "start_image": img, "prompt": p, "negative_prompt": NEGATIVE, "mode": "pro",
            "duration": 5 if seconds <= 5.2 else 10}
    if model == "seedance":
        return "bytedance/seedance-1-pro", {
            "image": img, "prompt": p, "resolution": "1080p", "camera_fixed": True,
            "duration": max(3, min(12, int(round(seconds)) + 1))}
    if model == "hailuo":
        # 10 секунд у Hailuo доступны только в 768p — длинные реплики режем туда,
        # обратно в 1080p поднимаем при нормализации.
        long_take = seconds > 6.2
        return "minimax/hailuo-2.3", {
            "first_frame_image": img, "prompt": p,
            "resolution": "768p" if long_take else "1080p",
            "duration": 10 if long_take else 6, "prompt_optimizer": True}
    if model == "wan-2.5":
        return "wan-video/wan-2.5-i2v", {
            "image": img, "prompt": p, "negative_prompt": NEGATIVE, "resolution": "1080p",
            "duration": 5 if seconds <= 5.2 else 10}
    raise KeyError(model)


# --- команды ----------------------------------------------------------------

def sharpness(path: Path) -> float:
    """Дисперсия лапласиана — чем выше, тем резче кадр. Мягкий исходник тянет
    мягкость через всю цепочку, поэтому кандидатов отбираем по этому числу."""
    w, h = 960, 540
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-frames:v", "1",
                          "-vf", f"scale={w}:{h},format=gray", "-f", "rawvideo", "-"],
                         capture_output=True).stdout
    if len(raw) < w * h:
        return 0.0
    a = np.frombuffer(raw[:w * h], dtype=np.uint8).astype(np.float32).reshape(h, w)
    lap = a[:-2, 1:-1] + a[2:, 1:-1] + a[1:-1, :-2] + a[1:-1, 2:] - 4 * a[1:-1, 1:-1]
    return float(lap.var())


async def cmd_still() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    async with httpx.AsyncClient() as client:
        logo = await upload(client, ROOT / "assets" / "wto_logo.png")

        async def one(n: int) -> None:
            url = await predict(client, "google/nano-banana-pro", {
                "prompt": STILL_PROMPT, "aspect_ratio": "16:9", "output_format": "png",
                "image_input": [logo], "safety_filter_level": "block_only_high",
            }, label=f"still-{n}")
            if url:
                dest = STILL.with_name(f"cand_{n}.png")
                await fetch(client, url, dest)
                print(f"  ✓ {dest.name}  резкость {sharpness(dest):7.1f}")

        await asyncio.gather(*(one(n) for n in range(1, 6)))
        print("\n  Выбирать по резкости: прежний рабочий кадр давал 582, "
              "мягкий (забракован) — 156.")


async def cmd_voice() -> None:
    import app.integrations.elevenlabs as el  # noqa: PLC0415

    (OUT / "voice").mkdir(parents=True, exist_ok=True)
    for i, t in enumerate(TURNS):
        wav = OUT / "voice" / f"{i:02d}_{t['who']}.wav"
        if wav.exists():
            print(f"  = {wav.name} ({dur(wav):.1f}s)")
            continue
        mp3 = wav.with_suffix(".mp3")
        mp3.write_bytes(await _v3(el, t["text"], env(VOICES[t["who"]]), V3_SETTINGS[t["who"]]))
        sh("ffmpeg", "-y", "-v", "error", "-i", str(mp3), "-ar", "16000", "-ac", "1", str(wav))
        print(f"  ✓ {wav.name}  {dur(wav):.1f}s")


async def _v3(el, text: str, voice_id: str, settings_: dict) -> bytes:
    """eleven_v3 напрямую — в app-обёртке зашит multilingual_v2 без эмоций."""
    from app.config import settings  # noqa: PLC0415

    async with httpx.AsyncClient(timeout=180, proxy=settings.elevenlabs_proxy or None) as c:
        r = await c.post(
            f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
            headers={"xi-api-key": settings.elevenlabs_api_key, "Accept": "audio/mpeg"},
            json={"text": text, "model_id": "eleven_v3", "voice_settings": settings_})
        if r.status_code >= 300:
            raise el.ElevenLabsError(f"v3 {r.status_code}: {r.text[:200]}")
        return r.content


async def cmd_base() -> None:
    models = sys.argv[2:] or ["kling-2.5"]
    RAW.mkdir(parents=True, exist_ok=True)
    async with httpx.AsyncClient() as client:
        img = await upload(client, STILL)

        async def one(model: str, i: int, t: dict) -> None:
            dest = OUT / "base" / model / f"{i:02d}_{t['who']}.mp4"
            if dest.exists():
                print(f"  = {model}/{dest.name}")
                return
            wav = OUT / "voice" / f"{i:02d}_{t['who']}.wav"
            seconds = dur(wav)
            mdl, payload = base_payload(model, img, t, seconds)
            url = await predict(client, mdl, payload, label=f"{model}:{i:02d}")
            if not url:
                print(f"  ✗ {model}/{dest.name}")
                return
            raw = await fetch(client, url, RAW / f"base_{model}_{i:02d}.mp4")
            dest.parent.mkdir(parents=True, exist_ok=True)
            # подрезаем под длину реплики и приводим к 1080p25
            sh("ffmpeg", "-y", "-v", "error", "-i", str(raw), "-t", f"{seconds:.2f}",
               "-vf", "scale=1920:1080,fps=25", "-c:v", "libx264", "-pix_fmt", "yuv420p",
               "-preset", "medium", "-an", str(dest))
            print(f"  ✓ {model}/{dest.name}  {dur(dest):.1f}s")

        await asyncio.gather(*(one(m, i, t) for m in models for i, t in enumerate(TURNS)))


async def _lipsync_face(client: httpx.AsyncClient, src: Path, who: str, audio: Path,
                        tag: str, dest: Path) -> Path | None:
    """Кроп одного лица → липсинк → вклейка обратно с растушёвкой."""
    x, y, side = FACE[who]
    crop = OUT / "crop" / f"{tag}.mp4"
    crop.parent.mkdir(parents=True, exist_ok=True)
    sh("ffmpeg", "-y", "-v", "error", "-i", str(src), "-vf", f"crop={side}:{side}:{x}:{y}",
       "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "medium", "-an", str(crop))
    url = await predict(client, "sync/lipsync-2", {
        "video": await upload(client, crop), "audio": await upload(client, audio),
        "active_speaker": True, "sync_mode": "cut_off"}, label=tag)
    if not url:
        return None
    raw = await fetch(client, url, RAW / f"{tag}.mp4")
    dest.parent.mkdir(parents=True, exist_ok=True)
    return composite(src, raw, who, dest)


async def cmd_sync() -> None:
    """Два прохода липсинка на реплику.

    Слушателя гоним с ТИШИНОЙ на входе: промтом «второй молчит» не держится —
    каждый новый дубль заново бросает кости, и модель то и дело заставляет
    молчащего шевелить губами. Липсинк по тишине закрывает ему рот детерминированно.
    """
    models = sys.argv[2:] or ["kling-2.5"]
    async with httpx.AsyncClient() as client:
        async def one(model: str, i: int, t: dict) -> None:
            who = t["who"]
            other = "manager" if who == "owner" else "owner"
            base = OUT / "base" / model / f"{i:02d}_{who}.mp4"
            dest = OUT / "turns" / model / f"{i:02d}_{who}.mp4"
            if dest.exists() or not base.exists():
                print(f"  {'=' if dest.exists() else '!'} {model}/{base.name}")
                return
            voice = OUT / "voice" / f"{i:02d}_{who}.wav"
            quiet = OUT / "base" / f"sil_{dur(base):.2f}.wav"
            if not quiet.exists():
                sh("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                   "anullsrc=r=16000:cl=mono", "-t", f"{dur(base):.2f}", str(quiet))

            hushed = OUT / "hushed" / model / f"{i:02d}_{who}.mp4"
            step1 = await _lipsync_face(client, base, other, quiet,
                                        f"hush_{model}_{i:02d}", hushed)
            if step1 is None:
                print(f"  ✗ {model}/{dest.name} (тишина)")
                return
            if await _lipsync_face(client, step1, who, voice,
                                   f"sync_{model}_{i:02d}", dest) is None:
                print(f"  ✗ {model}/{dest.name} (речь)")
                return
            print(f"  ✓ {model}/{dest.name}")

        await asyncio.gather(*(one(m, i, t) for m in models for i, t in enumerate(TURNS)))


def tin_matches(clip: Path, tol: float = 35.0) -> bool:
    # Замер по 12 репликам: банка на месте даёт 12–30, развёрнутая — 43–48.
    """Осталась ли банка такой же, как на эталонном кадре.

    Модели иногда доворачивают её крышкой от камеры — тогда круглый логотип
    ложиться не должен. Сравниваем середину клипа с эталоном по области банки.
    """
    x, y, w, h = LOGO_BOX
    box = f"crop={w}:{h}:{x}:{y},scale=48:44,format=gray"

    def px(src: str, extra: list[str]) -> np.ndarray:
        raw = subprocess.run(
            ["ffmpeg", "-v", "error", *extra, "-i", src, "-vf", f"scale=1920:1080,{box}",
             "-frames:v", "1", "-f", "rawvideo", "-"], capture_output=True).stdout
        return np.frombuffer(raw[:48 * 44], dtype=np.uint8).astype(np.int16)

    ref = px(str(STILL), [])
    mid = px(str(clip), ["-ss", f"{max(0.5, dur(clip) / 2):.2f}"])
    if ref.size == 0 or mid.size == 0:
        return False
    return float(np.abs(ref - mid).mean()) < tol


def sync_score(crop: Path, raw: Path, who: str, audio: Path) -> float:
    """Насколько правка липсинка у рта следует за громкостью голоса.

    Профиль даёт ~0.04 (связи нет), лицо в камеру ~0.38. Считаем покадрово
    разницу между тем, что отправили, и тем, что вернулось, в области рта.
    """
    mx, my = MOUTH_CROP[who]
    w = h = 96

    def px(p: Path) -> np.ndarray:
        out = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(p), "-vf",
             f"crop=170:120:{mx - 85}:{my - 60},scale={w}:{h},format=gray",
             "-r", "25", "-f", "rawvideo", "-"], capture_output=True).stdout
        n = len(out) // (w * h)
        return np.frombuffer(out[:n * w * h], dtype=np.uint8).reshape(n, h, w).astype(np.float32)

    a, b = px(crop), px(raw)
    n = min(len(a), len(b))
    if n < 4:
        return 0.0
    edit = np.abs(a[:n] - b[:n]).mean(axis=(1, 2))
    wav = wave.open(str(audio))
    sr = wav.getframerate()
    pcm = np.frombuffer(wav.readframes(wav.getnframes()), dtype=np.int16).astype(np.float32)
    step = sr // 25
    env = np.array([np.sqrt((pcm[k * step:(k + 1) * step] ** 2).mean() + 1e-9)
                    for k in range(len(pcm) // step)])
    L = min(len(edit), len(env))
    if L < 4:
        return 0.0
    m = (edit[:L] - edit[:L].mean()) / (edit[:L].std() + 1e-9)
    v = (env[:L] - env[:L].mean()) / (env[:L].std() + 1e-9)
    return abs(float(np.corrcoef(m, v)[0, 1]))


async def cmd_chain() -> None:
    """Цепочка: каждая реплика стартует с последнего кадра предыдущей.

    Раньше все реплики генерились от одного эталонного кадра — поэтому поза
    сбрасывалась на каждом стыке и человек «телепортировался» обратно в исходное
    положение. Здесь стартовый кадр берётся из хвоста уже готовой предыдущей
    реплики, поэтому движение продолжается непрерывно. Побочный эффект: генерить
    приходится строго последовательно, параллелить нельзя.
    """
    model = sys.argv[2] if len(sys.argv) > 2 else "seedance"
    RAW.mkdir(parents=True, exist_ok=True)
    start = STILL
    async with httpx.AsyncClient() as client:
        for i, t in enumerate(TURNS):
            who = t["who"]
            other = "manager" if who == "owner" else "owner"
            base = OUT / "base" / model / f"{i:02d}_{who}.mp4"
            dest = OUT / "turns" / model / f"{i:02d}_{who}.mp4"
            seconds = dur(OUT / "voice" / f"{i:02d}_{who}.wav")

            if not dest.exists():
                mdl, payload = base_payload(model, await upload(client, start), t, seconds)
                url = await predict(client, mdl, payload, label=f"chain:{model}:{i:02d}")
                if not url:
                    print(f"  ✗ {model}/{base.name}: генерация не прошла")
                    return
                raw = await fetch(client, url, RAW / f"chain_{model}_{i:02d}.mp4")
                base.parent.mkdir(parents=True, exist_ok=True)
                sh("ffmpeg", "-y", "-v", "error", "-i", str(raw), "-t", f"{seconds:.2f}",
                   "-vf", "scale=1920:1080,fps=25", "-c:v", "libx264", "-pix_fmt",
                   "yuv420p", "-preset", "medium", "-an", str(base))

                quiet = OUT / "base" / f"sil_{seconds:.2f}.wav"
                if not quiet.exists():
                    sh("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                       "anullsrc=r=16000:cl=mono", "-t", f"{seconds:.2f}", str(quiet))
                hushed = OUT / "hushed" / model / f"{i:02d}_{who}.mp4"
                step1 = await _lipsync_face(client, base, other, quiet,
                                            f"chainhush_{model}_{i:02d}", hushed)
                if step1 is None or await _lipsync_face(
                        client, step1, who, OUT / "voice" / f"{i:02d}_{who}.wav",
                        f"chainsync_{model}_{i:02d}", dest) is None:
                    print(f"  ✗ {model}/{dest.name}: липсинк не прошёл")
                    return
                # Не жжём остальные реплики, если модель развернула лицо в профиль
                # и липсинк перестал цепляться за голос.
                score = sync_score(OUT / "crop" / f"chainsync_{model}_{i:02d}.mp4",
                                   RAW / f"chainsync_{model}_{i:02d}.mp4", who,
                                   OUT / "voice" / f"{i:02d}_{who}.wav")
                mark = "✓" if score >= SYNC_MIN else "✗"
                print(f"  {mark} {model}/{dest.name}  {dur(dest):.1f}s  "
                      f"липсинк-связь {score:.3f}")
                if score < SYNC_MIN:
                    print(f"    СТОП: связь ниже {SYNC_MIN} — липсинк не цепляется. "
                          "Остальные реплики не генерю, чтобы не тратить впустую.")
                    return
            else:
                print(f"  = {model}/{dest.name}")

            # хвост готовой реплики — стартовый кадр следующей
            tail = OUT / "chain" / model / f"{i:02d}_last.png"
            tail.parent.mkdir(parents=True, exist_ok=True)
            sh("ffmpeg", "-y", "-v", "error", "-sseof", "-0.08", "-i", str(dest),
               "-frames:v", "1", "-update", "1", str(tail))
            start = tail


async def cmd_fixtin() -> None:
    """Перекатывает реплики, где модель развернула банку, пока проверка не примет.

    Ограничение по числу попыток — чтобы лотерея не съела бюджет молча.
    """
    models = sys.argv[2:] or ["hailuo"]
    attempts = 4
    async with httpx.AsyncClient() as client:
        img = await upload(client, STILL)
        for model in models:
            for i, t in enumerate(TURNS):
                base = OUT / "base" / model / f"{i:02d}_{t['who']}.mp4"
                if not base.exists() or tin_matches(base):
                    continue
                for n in range(1, attempts + 1):
                    print(f"  ↻ {model}/{base.name}: попытка {n}")
                    seconds = dur(OUT / "voice" / f"{i:02d}_{t['who']}.wav")
                    mdl, payload = base_payload(model, img, t, seconds)
                    url = await predict(client, mdl, payload, label=f"{model}:{i:02d}:{n}")
                    if not url:
                        continue
                    raw = await fetch(client, url, RAW / f"fix_{model}_{i:02d}_{n}.mp4")
                    sh("ffmpeg", "-y", "-v", "error", "-i", str(raw), "-t", f"{seconds:.2f}",
                       "-vf", "scale=1920:1080,fps=25", "-c:v", "libx264", "-pix_fmt",
                       "yuv420p", "-preset", "medium", "-an", str(base))
                    if tin_matches(base):
                        print(f"  ✓ {model}/{base.name}: банка на месте")
                        # старый липсинк относится к прошлому дублю — пересчитать
                        (OUT / "turns" / model / base.name).unlink(missing_ok=True)
                        break
                else:
                    print(f"  ✗ {model}/{base.name}: за {attempts} попыток не сошлось")


async def cmd_assemble() -> None:
    font = "/System/Library/Fonts/Supplemental/Arial Bold.ttf"
    cat = OUT / "voice" / "_full.wav"
    lst = OUT / "voice" / "_list.txt"
    lst.write_text("".join(
        "file '%s'\n" % (OUT / "voice" / f"{i:02d}_{t['who']}.wav")
        for i, t in enumerate(TURNS)))
    sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
       "-ar", "16000", "-ac", "1", str(cat))
    parts = []
    for d in sorted((OUT / "turns").glob("*")) if (OUT / "turns").is_dir() else []:
        clips = sorted(d.glob("*.mp4"))
        if len(clips) != len(TURNS):
            print(f"  ! {d.name}: {len(clips)}/{len(TURNS)} — пропускаю")
            continue
        # Логотип кладём только там, где банка осталась крышкой в камеру:
        # модели иногда «поворачивают» её, и круглый оверлей лёг бы поперёк.
        stamped = [] if LOGO_OVERLAY else list(clips)
        for c in clips if LOGO_OVERLAY else []:
            s = OUT / "stamped" / d.name / c.name
            s.parent.mkdir(parents=True, exist_ok=True)
            if tin_matches(c):
                sh("ffmpeg", "-y", "-v", "error", "-i", str(c),
                   "-i", str(ROOT / "assets" / "wto_logo.png"), "-filter_complex",
                   f"[1:v]scale={LOGO_BOX[2]}:{LOGO_BOX[3]},format=rgba,"
                   f"colorchannelmixer=aa={LOGO_ALPHA}[lg];"
                   f"[0:v][lg]overlay={LOGO_BOX[0]}:{LOGO_BOX[1]}",
                   "-c:v", "libx264", "-preset", "medium", "-crf", "19",
                   "-pix_fmt", "yuv420p", "-an", str(s))
            else:
                print(f"    · {d.name}/{c.name}: банка развернулась — логотип не кладу")
                sh("ffmpeg", "-y", "-v", "error", "-i", str(c), "-c", "copy", str(s))
            stamped.append(s)
        clips = stamped

        vl = d / "_list.txt"
        vl.write_text("".join(f"file '{p}'\n" for p in clips))
        out = OUT / f"live_{d.name}.mp4"
        # Настоящий логотип кладём поверх сгенерённой банки: модели размывают
        # мелкий текст. Банка в кадре неподвижна, поэтому позиция фиксированная.
        sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(vl),
           "-i", str(cat), "-c:v", "copy", "-c:a", "aac", "-b:a", "160k",
           "-shortest", str(out))
        print(f"  ✓ {out.relative_to(ROOT)}  {dur(out):.1f}s")
        tag = OUT / f"_reel_{d.name}.mp4"
        sh("ffmpeg", "-y", "-v", "error", "-i", str(out), "-vf",
           f"drawtext=fontfile='{font}':text='{d.name} + lipsync-2':x=40:y=h-92:fontsize=46:"
           "fontcolor=white:box=1:boxcolor=black@0.65:boxborderw=18",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "160k", str(tag))
        parts.append(tag)
    if parts:
        rl = OUT / "_reel.txt"
        rl.write_text("".join(f"file '{p}'\n" for p in parts))
        reel = OUT / "OBJECTION_LIVE.mp4"
        sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(rl),
           "-c", "copy", str(reel))
        print(f"\n  ИТОГ: {reel.relative_to(ROOT)}  {dur(reel):.1f}s")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "still"
    asyncio.run({"still": cmd_still, "voice": cmd_voice, "base": cmd_base,
                 "sync": cmd_sync, "chain": cmd_chain, "fixtin": cmd_fixtin,
                 "recomposite": cmd_recomposite, "assemble": cmd_assemble}[cmd]())
