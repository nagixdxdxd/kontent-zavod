"""Produce one 30s educational lesson video (6 scenes x 5s) for WTO sales course.

Pipeline:
  1. Higgsfield Soul  -> 6 scene images (16:9), concurrent
  2. Higgsfield DoP   -> 6 image->video 5s clips, concurrent
  3. ElevenLabs       -> narrator voiceover (RU)
  4. ffmpeg           -> per-segment text overlay, concat, mux audio

Run:  PART=1 .venv/bin/python scripts/produce_lesson_video.py   (sandbox OFF)
Env keys: HF_API_KEY, HF_SECRET (Higgsfield). ElevenLabs read from .env via settings.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path

import httpx

from app.integrations.elevenlabs import synthesize
from app.config import settings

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
UA = {"User-Agent": "Mozilla/5.0"}


async def fetch_bytes(url: str, timeout: float = 180.0) -> bytes:
    last = None
    for attempt in range(6):
        try:
            async with httpx.AsyncClient(timeout=timeout, headers=UA) as dc:
                r = await dc.get(url)
                r.raise_for_status()
                return r.content
        except Exception as e:  # noqa: BLE001 — transient CDN/TLS errors
            last = e
            await asyncio.sleep(2 + attempt * 2)
    raise RuntimeError(f"download failed after retries: {url} :: {last}")

MOTION = {
    "dolly_in": "81ca2cd2-05db-4222-9ba0-a32e5185adfb",
    "crane_up": "68af9add-43ea-4261-a706-16b640fdcff9",
    "arc_right": "a85cb3f2-f2be-4ee2-b3b9-808fc6a81acc",
    "arc_left": "c5881721-05b1-47d9-94d6-0203863114e1",
}

ACC = "́"  # combining acute accent — placed AFTER the stressed vowel for RU TTS

# Narrator voice (ElevenLabs voice id) — overrides settings.voice_for("narrator").
NARRATOR_VOICE = "nPczCjzI2devNBz1zQrb"  # Brian — deep, calm, mature (user pick 2026-06-02)

# How the brand "WTO" should be read aloud (letter-by-letter, RU).
BRAND_SAY = "Вэ-Тэ-О"

# Latin/phrase substitutions applied BEFORE word-level stress marking.
PHRASES = {
    "WTO": BRAND_SAY,
    "smart casual": "смарт-кэжуа" + ACC + "л",
    "smart-casual": "смарт-кэжуа" + ACC + "л",
}


def _s(word: str, before: str) -> tuple[str, str]:
    """Helper: place ACC right after the substring `before` inside `word`."""
    i = len(before)
    return word, before + ACC + word[i:]


# Correct Russian stresses for words at risk of TTS error. key=lowercase, value=stressed.
_PAIRS = [
    # Part 1
    ("первый", "пе"), ("продаж", "прода"), ("квалификация", "квалифика"),
    ("раздели", "раздели"),
    ("заведения", "заведе"), ("заведение", "заведе"), ("категории", "катего"),
    ("категория", "катего"), ("флагманы", "флагма"), ("премиум", "пре"),
    ("лаунж", "ла"), ("высокий", "высо"), ("мастера", "мастера"), ("эксперты", "экспе"),
    ("эксперт", "экспе"), ("раскрывается", "раскрыва"), ("средний", "сре"),
    ("сегмент", "сегме"), ("растим", "расти"), ("уровня", "у"), ("низкий", "ни"),
    ("ценник", "це"), ("минимум", "ми"), ("внимания", "внима"), ("решают", "реша"),
    ("критерия", "крите"), ("платёжеспособность", "платёжеспосо"), ("гостя", "го"),
    ("профессионализм", "профессионали"), ("маржа", "маржа"), ("маржи", "маржи"),
    # Part 2
    ("второй", "второ"), ("знакомство", "знако"), ("агрессивные", "агресси"),
    ("продажи", "прода"), ("запрещены", "запрещены"), ("готовься", "гото"),
    ("заранее", "зара"), ("изучи", "изучи"), ("соцсети", "соцсе"), ("приходи", "приходи"),
    ("будни", "бу"), ("резкого", "ре"), ("парфюма", "парфю"), ("входе", "вхо"),
    ("говори", "говори"), ("продать", "прода"), ("табак", "таба"), ("расширить", "расши"),
    ("коллекцию", "колле"), ("сигарного", "сига"), ("листа", "листа"),
    ("гейткиперы", "ге"), ("подстройся", "подстро"), ("задай", "зада"),
    ("вопрос", "вопро"), ("крючок", "крючо"), ("покажи", "покажи"), ("себя", "себя"),
    ("ресурсом", "ресу"), ("который", "кото"), ("поднимет", "подни"), ("статус", "ста"),
    ("кассу", "ка"), ("дегустация", "дегуста"),
    # Part 3
    ("третий", "тре"), ("разведка", "разве"), ("разведки", "разве"), ("собери", "собери"),
    ("максимум", "ма"), ("данных", "да"), ("допроса", "допро"), ("сначала", "снача"),
    ("молча", "мо"), ("оцени", "оцени"), ("полку", "по"), ("какие", "каки"),
    ("бренды", "бре"), ("доминируют", "домини"), ("конкуренты", "конкуре"),
    ("состоянии", "состоя"), ("чаши", "ча"), ("потом", "пото"), ("мягкий", "мя"),
    ("работаете", "рабо"), ("напрямую", "напряму"), ("одного", "одного"),
    ("дистрибьютора", "дистрибью"), ("узнай", "узна"), ("частоту", "частоту"),
    ("претензии", "прете"), ("поставщикам", "поставщика"), ("главное", "гла"),
    ("сколько", "ско"), ("гостей", "госте"), ("просит", "про"), ("нибудь", "нибу"),
    ("поинтереснее", "поинтере"), ("итог", "ито"), ("досье", "досье"),
    # Part 4
    ("выявление", "выявле"), ("боли", "бо"), ("мягко", "мя"),
    ("проблему", "пробле"), ("низкая", "ни"), ("умеют", "уме"), ("продавать", "продава"),
    ("теряет", "теря"), ("используй", "испо"), ("провокации", "провока"),
    ("первая", "пе"), ("гостям", "гостя"), ("дорогих", "дороги"), ("костюмах", "костю"),
    ("предлагаете", "предлага"), ("маркет", "ма"), ("студентам", "студе"),
    ("вторая", "втора"), ("поднять", "подня"), ("кальяна", "кальяна"),
    ("тридцать", "три"), ("пятьдесят", "пятьдеся"), ("процентов", "проце"),
    ("одной", "одно"), ("чашкой", "ча"), ("смотрите", "смо"), ("инструмент", "инструме"),
    ("уникальный", "уника"),
]
STRESS = {w: _s(w, b)[1] for w, b in _PAIRS}


def mark_stress(text: str) -> str:
    # Voice xdADm9fX0hNasTe0AGW0 already stresses plain RU text correctly (user A/B test
    # picked the plain variant). So we apply ONLY Latin/phrase substitutions, NO accents.
    import re
    for src, dst in PHRASES.items():
        text = re.sub(re.escape(src), dst, text, flags=re.IGNORECASE)
    return text


STYLE = (
    " Cinematic photorealistic, widescreen 16:9, warm moody ambient lighting, amber and "
    "subtle neon accents, rich textures, gold highlights, shallow depth of field, 35mm "
    "lens, professional commercial photography, ultra-detailed, 8k."
)

PARTS = {
    "1": {
        "name": "Квалификация заведений",
        "voiceover": (
            "Первый шаг продаж табака WTO — квалификация. Не трать время на всех: "
            "раздели заведения на три категории. Категория А — флагманы: премиум-лаунж, "
            "высокий чек, мастера-эксперты. Здесь табак WTO раскрывается полностью. "
            "Категория Б — средний сегмент, растим до уровня А. "
            "Категория Ц — низкий ценник, минимум внимания. "
            "Решают три критерия: платёжеспособность гостя, профессионализм и маржа."
        ),
        "scenes": [
            ("A confident WTO brand ambassador in a smart-casual dark shirt walking into "
             "an upscale hookah lounge entrance, calmly assessing the venue, premium "
             "interior with leather sofas and a stylish bar.", "ШАГ 1 — КВАЛИФИКАЦИЯ", "dolly_in"),
            ("An elegant premium hookah lounge with well-dressed affluent guests at "
             "tables, a sophisticated bar with premium bottles, a beautiful black-and-gold "
             "hookah glowing on a table, luxurious refined atmosphere.", "Категория A — Флагманы", "crane_up"),
            ("A mid-range modern network hookah bar, casual lively young-adult crowd, a "
             "shelf of mixed tobacco brands behind the bar, neon signage, busy but "
             "standard ambiance.", "Категория B — Средний сегмент", "arc_right"),
            ("A small budget low-cost hookah spot, simple plain interior, a few students "
             "on cheap seating, dim basic lighting, basic equipment, modest vibe.",
             "Категория C — Low-cost", "arc_left"),
            ("Macro close-up of an expert hookah master's hands carefully packing premium "
             "dark cigar-leaf tobacco into an ornate black-and-gold bowl with golden crown "
             "detailing, focused craftsmanship, warm key light.", "Чек • Мастера • Маржа", "dolly_in"),
            ("Hero product shot: a premium matte-black-and-gold WTO tobacco jar and an "
             "ornate hookah bowl on a dark table in a luxe lounge, an ambassador and the "
             "lounge owner softly out of focus behind shaking hands in agreement.",
             "Фокус на объём и статус", "crane_up"),
        ],
    },
    "2": {
        "name": "Знакомство и доверие",
        "voiceover": (
            "Второй шаг — знакомство. Табак WTO — премиум, агрессивные продажи запрещены. "
            "Готовься заранее: изучи соцсети заведения, приходи в будни днём, "
            "smart casual, без резкого парфюма. На входе говори как эксперт: не "
            "«продать табак», а «расширить коллекцию сигарного листа». Мастера — "
            "гейткиперы: подстройся, задай вопрос-крючок про искушённого гостя. "
            "Покажи себя ресурсом, который поднимет статус и кассу. Цель — дегустация."
        ),
        "scenes": [
            ("A WTO brand ambassador at a desk studying a hookah lounge's social media on "
             "a laptop and phone before the visit, focused planning, warm light.",
             "ШАГ 2 — ЗНАКОМСТВО", "dolly_in"),
            ("A neatly dressed ambassador in smart-casual attire walking up to an upscale "
             "hookah lounge entrance during daytime, confident and polished.",
             "Соцсети • будни • smart casual", "arc_right"),
            ("The ambassador greeting a hostess and bartender at the lounge entrance with a "
             "professional friendly handshake, premium interior.",
             "Говори как эксперт", "dolly_in"),
            ("The ambassador talking respectfully with a skilled hookah master behind the "
             "bar, both engaged, mutual professional respect.",
             "Мастера — гейткиперы", "arc_left"),
            ("Close two-shot: ambassador and hookah master leaning in over a premium bowl, "
             "the master intrigued and curious, discussing vintage cigar-leaf tobacco.",
             "Вопрос-крючок про вкус", "dolly_in"),
            ("The ambassador and the lounge owner smiling in agreement, gesturing toward a "
             "planned tasting, an ornate black-and-gold bowl on the table.",
             "Цель — дегустация", "crane_up"),
        ],
    },
    "3": {
        "name": "Разведка",
        "voiceover": (
            "Третий шаг — разведка. Собери максимум данных, но без допроса. Сначала "
            "молча оцени полку: какие бренды доминируют, есть ли премиум-конкуренты, в "
            "каком состоянии чаши. Потом мягкий вопрос: работаете напрямую или через "
            "одного дистрибьютора? Узнай объёмы, частоту и претензии к поставщикам. И "
            "главное — сколько гостей просит что-нибудь поинтереснее. Итог разведки — "
            "досье на заведение."
        ),
        "scenes": [
            ("A WTO ambassador subtly scanning the back-bar tobacco shelf while a hookah is "
             "being prepared, observant and discreet, warm lounge light.",
             "ШАГ 3 — РАЗВЕДКА", "dolly_in"),
            ("Close-up of a hookah bar back-shelf lined with various tobacco jars and "
             "brands, premium and mass-market mixed, assessing glance.",
             "Молча оцени полку", "arc_right"),
            ("Macro close-up of hookah bowls and personal mouthpieces on a bar, judging the "
             "quality and condition as a signal of service level.",
             "Чаши • мундштуки • подача", "dolly_in"),
            ("The ambassador casually chatting with a master over a shared hookah, relaxed "
             "informal soft-question moment, friendly atmosphere.",
             "Мягкий вопрос о поставщиках", "arc_left"),
            ("A hookah master gesturing while explaining supply problems, the ambassador "
             "listening attentively and mentally noting the pain points.",
             "Объёмы • частота • претензии", "dolly_in"),
            ("The ambassador finalizing notes in a sleek folder, a 'dossier' on the venue, "
             "the lounge softly out of focus behind.",
             "Итог — досье на заведение", "crane_up"),
        ],
    },
    "4": {
        "name": "Выявление боли",
        "voiceover": (
            "Четвёртый шаг — выявление боли. Мягко вскрой проблему: низкая маржа, "
            "мастера не умеют продавать премиум, табак теряет вкус. Используй провокации. "
            "Первая: гостям в дорогих костюмах вы предлагаете тот же масс-маркет, что "
            "студентам? Вторая: поднять чек кальяна на тридцать-пятьдесят процентов одной "
            "чашкой — как смотрите? Табак WTO — инструмент маржи: гость платит за статус и "
            "уникальный вкус сигарного листа."
        ),
        "scenes": [
            ("A WTO ambassador and a lounge owner in a serious conversation, the owner "
             "thoughtful and slightly concerned, thinking about business problems.",
             "ШАГ 4 — ВЫЯВЛЕНИЕ БОЛИ", "dolly_in"),
            ("A lounge owner pondering at the bar with ordinary mass-market tobacco jars in "
             "front, a contemplative expression about low margins.",
             "Низкая маржа • слабый сервис", "arc_right"),
            ("A well-dressed VIP guest in expensive suit being served a standard ordinary "
             "hookah in a premium lounge, subtle mismatch and missed opportunity.",
             "VIP — и масс-маркет?", "dolly_in"),
            ("The ambassador gesturing upward showing growth to an intrigued owner, a "
             "premium glowing black-and-gold bowl highlighted on the table.",
             "+30–50% к чеку одной чашкой", "arc_left"),
            ("Macro of a master expertly packing premium cigar-leaf tobacco into an ornate "
             "bowl, emphasizing craft and the culture of the cigar leaf.",
             "Культура сигарного листа", "dolly_in"),
            ("Hero shot: a premium WTO tobacco jar and ornate bowl on a dark table, the "
             "ambassador and owner shaking hands, WTO as a margin tool.",
             "WTO — инструмент маржи", "crane_up"),
        ],
    },
}

PART = os.environ.get("PART", "1")
P = PARTS[PART]
OUTDIR = Path(f"test_output/lesson{PART}")
OUTDIR.mkdir(parents=True, exist_ok=True)
FONT = "test_output/font.ttf"
SEM = asyncio.Semaphore(2)


async def api_post(path: str, json_body: dict) -> dict:
    last = None
    for a in range(6):
        try:
            async with httpx.AsyncClient(timeout=60.0) as cl:
                r = await cl.post(f"{BASE}{path}", headers=HEADERS, json=json_body)
                r.raise_for_status()
                return r.json()
        except httpx.TransportError as e:
            last = e
            await asyncio.sleep(2 + a * 2)
    raise RuntimeError(f"POST {path} failed after retries :: {last}")


async def api_get(path: str) -> dict:
    last = None
    for a in range(6):
        try:
            async with httpx.AsyncClient(timeout=30.0) as cl:
                r = await cl.get(f"{BASE}{path}", headers=HEADERS)
                r.raise_for_status()
                return r.json()
        except httpx.TransportError as e:
            last = e
            await asyncio.sleep(2 + a * 2)
    raise RuntimeError(f"GET {path} failed after retries :: {last}")


async def upload_image(data: bytes) -> str:
    """Upload local image bytes to Higgsfield, return a public URL for DoP."""
    j = await api_post("/files/generate-upload-url", {"content_type": "image/jpeg"})
    pub, up = j["public_url"], j["upload_url"]
    for a in range(6):
        try:
            async with httpx.AsyncClient(timeout=120.0) as uc:
                r = await uc.put(up, content=data, headers={"Content-Type": "image/jpeg"})
                r.raise_for_status()
                return pub
        except httpx.TransportError:
            await asyncio.sleep(2 + a * 2)
    raise RuntimeError("upload_image failed after retries")


async def soul_image(idx: int, prompt: str) -> str:
    async with SEM:
        cached = OUTDIR / f"img_{idx}.jpg"
        if cached.exists():
            print(f"[img {idx}] cached -> upload")
            return await upload_image(cached.read_bytes())
        js = (await api_post("/v1/text2image/soul", {"params": {
            "prompt": prompt + STYLE, "width_and_height": "2048x1152",
            "enhance_prompt": True, "quality": "1080p", "batch_size": 1}}))["id"]
        url = await poll(js, "image")
        img = await fetch_bytes(url)
        cached.write_bytes(img)
        print(f"[img {idx}] generated")
        return await upload_image(img)


async def dop_video(idx: int, image_url: str, motion: str, prompt: str) -> Path:
    async with SEM:
        out = OUTDIR / f"clip_{idx}.mp4"
        if out.exists():
            print(f"[clip {idx}] cached")
            return out
        js = (await api_post("/v1/image2video/dop", {"params": {
            "model": "dop-preview", "prompt": prompt,
            "input_images": [{"type": "image_url", "image_url": image_url}],
            "motions": [{"id": MOTION[motion], "strength": 0.4}]}}))["id"]
        url = await poll(js, "video")
        data = await fetch_bytes(url)
        out.write_bytes(data)
        print(f"[clip {idx}] ok {len(data)} bytes")
        return out


async def poll(job_set: str, kind: str) -> str:
    for _ in range(160):
        body = await api_get(f"/v1/job-sets/{job_set}")
        jobs = body.get("jobs", [])
        st = [j.get("status") for j in jobs]
        if jobs and all(x == "completed" for x in st):
            res = jobs[0].get("results") or {}
            return (res.get("raw") or {}).get("url") or (res.get("min") or {}).get("url")
        if any(x in ("failed", "nsfw", "error") for x in st):
            raise RuntimeError(f"{kind} job failed: {jobs}")
        await asyncio.sleep(3)
    raise RuntimeError(f"{kind} poll timeout")


def overlay_segment(clip: Path, idx: int, text: str) -> Path:
    """Scale clip to 1080p, burn bottom text plate, trim to 5s."""
    txt = OUTDIR / f"t_{idx}.txt"
    txt.write_text(text, encoding="utf-8")
    out = OUTDIR / f"seg_{idx}.mp4"
    vf = (
        "scale=1920:1080:force_original_aspect_ratio=decrease,"
        "pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1,"
        f"drawtext=fontfile={FONT}:textfile={txt}:fontcolor=white:fontsize=58:"
        "box=1:boxcolor=black@0.55:boxborderw=24:x=(w-text_w)/2:y=h-180"
    )
    subprocess.run([
        "ffmpeg", "-y", "-i", str(clip), "-t", "5", "-vf", vf,
        "-r", "25", "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(out),
    ], check=True, capture_output=True)
    return out


def assemble(segs: list[Path], audio: Path) -> Path:
    concat = OUTDIR / "concat.txt"
    concat.write_text("".join(f"file '{s.resolve()}'\n" for s in segs), encoding="utf-8")
    silent = OUTDIR / "silent.mp4"
    subprocess.run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat),
                    "-c", "copy", str(silent)], check=True, capture_output=True)
    final = Path(f"test_output/lesson_part{PART}.mp4")
    subprocess.run([
        "ffmpeg", "-y", "-i", str(silent), "-i", str(audio),
        "-map", "0:v:0", "-map", "1:a:0", "-af", "apad", "-t", "30",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", str(final),
    ], check=True, capture_output=True)
    return final


async def main():
    n = len(P["scenes"])
    cached_clips = [OUTDIR / f"clip_{i}.mp4" for i in range(n)]
    if all(c.exists() for c in cached_clips):
        print("== all clips cached — skipping generation ==")
        clips = cached_clips
    else:
        print("== generating images ==")
        urls = await asyncio.gather(*[soul_image(i, s[0]) for i, s in enumerate(P["scenes"])])
        print("== animating videos ==")
        clips = await asyncio.gather(*[
            dop_video(i, urls[i], P["scenes"][i][2], P["scenes"][i][0]) for i in range(n)])
    print("== narration ==")
    audio = OUTDIR / "vo.mp3"
    vo = mark_stress(P["voiceover"])
    data = await synthesize(vo, NARRATOR_VOICE, "narrator")
    if data[:3] != b"ID3" and (not data or data[0] != 0xFF):
        raise RuntimeError(f"ElevenLabs returned non-audio ({len(data)}b): {data[:120]!r}")
    audio.write_bytes(data)
    print("== overlays ==")
    segs = [overlay_segment(clips[i], i, P["scenes"][i][1]) for i in range(len(clips))]
    print("== assemble ==")
    final = assemble(segs, audio)
    print(f"DONE -> {final}")


if __name__ == "__main__":
    asyncio.run(main())
