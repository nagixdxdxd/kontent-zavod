"""Диалог крупными планами: один герой в кадре, реплики режутся встык.

Почему так, а не общим планом (проверено замерами, см. историю в памяти):
  · лицо занимает весь кадр → у рта максимум пикселей, липсинк работает;
  · в кадре один человек → некому промахнуться, таргетинг не нужен;
  · выход липсинка И ЕСТЬ готовый план → ни маски, ни шва, ни потери фактуры.
Синхрон на этой схеме 0.212 при контроле 0.099 — лучший из всех, что мы получили
на живой базе (общий план давал 0.038 при контроле 0.234).

Разделение труда между сервисами тоже по замерам: Doitong рисует картинку и
живую базу, Replicate делает липсинк. У Doitong липсинк не ведёт губы за голосом
ни в одном из шести проверенных режимов и стоит 4550 кредитов; у Replicate он
артикулирует и стоит центы.

    python -m scripts.dialog_solo stills     # два портрета героев
    python -m scripts.dialog_solo bases [N]  # живые базы, Kling 1080p
    python -m scripts.dialog_solo sync [N]   # липсинк на Replicate
    python -m scripts.dialog_solo assemble
"""
from __future__ import annotations

import asyncio
import subprocess
import sys

import httpx

from app.integrations.doitong import Doitong, DoitongError
from scripts.dialog_habit import TURNS
from scripts.objection_bench import ROOT, dur, fetch, predict, sh, upload

OUT = ROOT / "test_output" / "dialog_solo"
VOICE = ROOT / "test_output" / "dialog_habit" / "voice"

# Общий язык кадра: та же кальянная, та же документальная фактура, что заказчик
# принял на общем плане. Крупность — по грудь, лицо во весь кадр.
_LOOK = (
    "Documentary video still, frame grab from a Sony FX3 cinema camera, 50mm lens at f2, "
    "shallow depth of field. Evening interior of a hookah lounge. TIGHT CHEST-UP SHOT of "
    "ONE man alone, his head fills most of the frame, face turned three-quarter toward the "
    "camera, mouth clearly visible, eyes looking slightly off-lens as if at someone sitting "
    "across the table. Behind him, heavily out of focus: warm lamps, velvet sofas, hookah "
    "smoke, other guests. Available light only, slightly underexposed, sensor noise in the "
    "shadows, real skin with visible pores, blemishes and asymmetry, individual hairs sharp. "
    "NOT a render, NOT AI-smooth, no beauty retouching, no plastic skin, no studio softbox, "
    "no text, no logo, no watermark."
)
FACES = {
    "owner": "A man about 50, grey-streaked beard, tired heavy eyes, dark green shirt.",
    "manager": "A man about 30, short dark hair, light stubble, acne scars on the cheeks, "
               "plain grey shirt.",
}

# Настроение задаётся на КАЖДУЮ реплику: без этого модель выдаёт улыбку в камеру
# независимо от текста (проверено — на нейтральном промте оба смеялись).
MOOD = [
    "speaks with tired skepticism, raises one eyebrow, gives a short dismissive shrug",
    "speaks calmly and confidently, small open-hand gesture near the chest, steady gaze",
    "speaks dismissively, tilts his head, one corner of the mouth down, brief eye roll",
    "speaks firmly and precisely, slight forward lean, small chopping hand gesture, no smile",
    "speaks thoughtfully, slower, looks aside for a moment, small frown of consideration",
    "speaks with quiet conviction, calm nods while talking, warm but serious expression",
]

_ANIM = """
query { videoAnimationsAccount(offset: 0, limit: 2) {
  id status modelName creditCost bestUrl resultUrl s3Url errorMessage } }
"""


async def cmd_stills() -> None:
    (OUT / "still").mkdir(parents=True, exist_ok=True)
    async with Doitong() as d:
        before = await d.credits()
        for who, look in FACES.items():
            dest = OUT / "still" / f"{who}.png"
            if dest.exists():
                print(f"  = {who} уже есть")
                continue
            ids = await d.image(f"{_LOOK} The man: {look}", aspect="16:9",
                                resolution="2K", count=1)
            node = await d.wait_picture(ids[0])
            raw = OUT / "still" / f"{who}_raw.png"
            await d.download(node["_url"], raw)
            sh("ffmpeg", "-y", "-v", "error", "-i", str(raw), "-vf", "scale=1920:1080",
               "-frames:v", "1", str(dest))
            raw.unlink()
            print(f"  ✓ {who}")
        print(f"  списано {before - await d.credits()}")


async def cmd_bases(limit: int | None = None) -> None:
    (OUT / "base").mkdir(parents=True, exist_ok=True)
    async with Doitong() as d:
        before = await d.credits()
        print(f"кредитов до: {before}")
        for i, t in enumerate(TURNS[:limit] if limit else TURNS):
            who = t["who"]
            dest = OUT / "base" / f"{i:02d}_{who}.mp4"
            if dest.exists():
                print(f"  = база {i:02d} уже есть")
                continue
            prompt = (
                f"The man {MOOD[i]}. He keeps his face toward the camera, mouth visible to "
                "the lens, only small natural head movements and blinking. He never turns "
                "into profile, never looks down, never covers his face with his hands. "
                "Locked-off tripod, static camera, no zoom, no pan, no cut."
            )
            url = await d.upload(OUT / "still" / f"{who}.png", purpose="image")
            q = ("mutation M($input: FreepikKlingVideoCreateInput!) "
                 "{ freepikKlingVideoCreate(input: $input) { errors response { id } } }")
            node = (await d.gql(q, {"input": {
                "prompt": prompt, "imageUrl": url, "duration": 10, "aspectRatio": "16:9",
                "negativePrompt": "profile, head turned away, looking down, hands over face, "
                                  "laughing, camera pan, zoom, framing change"}})
                    )["freepikKlingVideoCreate"]
            if node.get("errors"):
                print(f"  ✗ база {i:02d}: {node['errors']}")
                continue
            for _ in range(220):
                r = (await d.gql(_ANIM))["videoAnimationsAccount"][0]
                got = r.get("bestUrl") or r.get("resultUrl") or r.get("s3Url")
                if got:
                    await d.download(got, dest)
                    print(f"  ✓ база {i:02d} ({who})  {r['creditCost']} кредитов")
                    break
                if (r.get("status") or "").lower() in ("failed", "error"):
                    print(f"  ✗ база {i:02d}: {r.get('errorMessage')}")
                    break
                await asyncio.sleep(8)
        print(f"списано {before - await d.credits()}")


async def cmd_sync(limit: int | None = None) -> None:
    """Липсинк на Replicate: он единственный реально ведёт губы за голосом."""
    (OUT / "shot").mkdir(parents=True, exist_ok=True)
    async with httpx.AsyncClient(timeout=900) as c:
        for i, t in enumerate(TURNS[:limit] if limit else TURNS):
            who = t["who"]
            base, wav = OUT / "base" / f"{i:02d}_{who}.mp4", VOICE / f"{i:02d}_{who}.wav"
            dest = OUT / "shot" / f"{i:02d}_{who}.mp4"
            if dest.exists() or not base.exists():
                print(f"  = реплика {i:02d}" if dest.exists() else f"  ! нет базы {i:02d}")
                continue
            trimmed = OUT / "shot" / f"{i:02d}_in.mp4"
            sh("ffmpeg", "-y", "-v", "error", "-i", str(base), "-t", f"{dur(wav):.2f}",
               "-an", "-c:v", "libx264", "-crf", "15", "-pix_fmt", "yuv420p", str(trimmed))
            url = await predict(c, "sync/lipsync-2",
                                {"video": await upload(c, trimmed),
                                 "audio": await upload(c, wav)}, label=f"{i:02d}")
            if not url:
                print(f"  ✗ реплика {i:02d}: модель отбила")
                continue
            await fetch(c, url, dest)
            trimmed.unlink()
            print(f"  ✓ реплика {i:02d} ({who})  {dur(dest):.1f}с")


# --- сцена целиком: общий план + липсинк по голове говорящего ---
# Работает вопреки ожиданиям: в общем плане рот на экране мелкий, поэтому
# ограниченное качество липсинка не разглядеть, а замер даёт лучший результат
# из всех схем — 0.121 при контроле 0.013 (в крупном плане было 0.212/0.099).
HEAD = {"manager": (180, 220, 280, 280), "owner": (1465, 200, 300, 300)}
HEAD_BLUR = 22
OFFSETS = [0.0, 2.0, 6.5, 8.0, 3.0, 5.0]   # разные точки источника: сцена не повторяется


def _src20():
    """20 секунд из десяти: прямой проход плюс обратный, стык незаметен."""
    src = OUT / "wide_work" / "src20.mp4"
    if src.exists():
        return src
    src.parent.mkdir(parents=True, exist_ok=True)
    sh("ffmpeg", "-y", "-v", "error", "-i", str(OUT / "base" / "wide.mp4"),
       "-i", str(ROOT / "assets" / "wto_logo.png"), "-filter_complex",
       "[1:v]scale=104:104,colorchannelmixer=aa=0.93[l];"
       "[0:v][l]overlay=x=908:y=672,scale=1920:1080,setsar=1,format=yuv420p,split[a][b];"
       "[b]reverse[r];[a][r]concat=n=2:v=1[v]",
       "-map", "[v]", "-r", "24", "-an",
       "-c:v", "libx264", "-crf", "17", "-preset", "medium", "-pix_fmt", "yuv420p", str(src))
    return src


async def cmd_scene(limit: int | None = None) -> None:
    work = OUT / "wide_work"
    work.mkdir(parents=True, exist_ok=True)
    src = _src20()
    async with httpx.AsyncClient(timeout=900) as c:
        for i, t in enumerate(TURNS[:limit] if limit else TURNS):
            who = t["who"]
            dest = work / f"scene_{i:02d}.mp4"
            if dest.exists():
                print(f"  = сцена {i:02d} уже есть")
                continue
            wav = VOICE / f"{i:02d}_{who}.wav"
            secs, off = dur(wav), OFFSETS[i]
            seg = work / f"seg_{i:02d}.mp4"
            sh("ffmpeg", "-y", "-v", "error", "-ss", f"{off:.2f}", "-i", str(src),
               "-t", f"{secs:.2f}", "-an", "-c:v", "libx264", "-crf", "16",
               "-pix_fmt", "yuv420p", str(seg))

            x, y, w, h = HEAD[who]
            crop = work / f"crop_{i:02d}.mp4"
            sh("ffmpeg", "-y", "-v", "error", "-i", str(seg), "-vf",
               f"crop={w}:{h}:{x}:{y},scale=1024:1024:flags=lanczos", "-an",
               "-c:v", "libx264", "-crf", "15", "-pix_fmt", "yuv420p", str(crop))

            url = await predict(c, "sync/lipsync-2",
                                {"video": await upload(c, crop), "audio": await upload(c, wav)},
                                label=f"scene{i:02d}")
            if not url:
                print(f"  ✗ сцена {i:02d}: липсинк отбил")
                continue
            synced = work / f"sync_{i:02d}.mp4"
            await fetch(c, url, synced)

            mask = work / f"mask_{i:02d}.png"
            if not mask.exists():
                sh("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                   "color=c=black:s=1920x1080", "-vf",
                   f"drawbox=x={x + HEAD_BLUR}:y={y + HEAD_BLUR}:w={w - 2 * HEAD_BLUR}:"
                   f"h={h - 2 * HEAD_BLUR}:color=white:t=fill,gblur=sigma={HEAD_BLUR}",
                   "-frames:v", "1", str(mask))
            sh("ffmpeg", "-y", "-v", "error", "-i", str(seg), "-i", str(synced),
               "-i", str(mask), "-filter_complex",
               f"[1:v]scale={w}:{h}:flags=lanczos,setpts=PTS-STARTPTS,"
               f"pad=1920:1080:{x}:{y},format=rgba[o];"
               "[2:v]format=gray[m];[o][m]alphamerge[oa];[0:v][oa]overlay=0:0:shortest=1",
               "-r", "24", "-an", "-c:v", "libx264", "-crf", "18", "-preset", "medium",
               "-pix_fmt", "yuv420p", str(dest))
            print(f"  ✓ сцена {i:02d} ({who})  {dur(dest):.1f}с")


def cmd_scene_assemble() -> None:
    work = OUT / "wide_work"
    parts = sorted(work.glob("scene_*.mp4"))
    if not parts:
        print("  ! сцен нет")
        return
    vl = OUT / "_scene_v.txt"
    vl.write_text("".join(f"file '{p}'\n" for p in parts))
    out = OUT / "DIALOG_SCENE.mp4"
    sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(vl),
       "-i", str(OUT / "voice_full.wav"), "-r", "24", "-c:v", "libx264", "-preset", "medium",
       "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
       "-shortest", str(out))
    print(f"  ✓ {out.relative_to(ROOT)}  {dur(out):.1f}с, сцен {len(parts)}")


# --- финальная схема: общий план, лица в камеру, база Seedance, липсинк Replicate ---
# Ключ не в модели липсинка, а в посадке: на профиле провалились три разные
# модели подряд (0.7×, 0.4×, 1.3× к контролю), на лице в камеру первая же дала
# 4.8×. Диван один, оба развёрнуты к объективу, переглядываются глазами.
WIDE_STILL = OUT / "still" / "wide3.png"
WIDE_HEAD = {"manager": (480, 30, 400, 400), "owner": (1120, 40, 420, 420)}
WIDE_BLUR = 26
TIN = (838, 790, 190, 190)      # банка на переднем плане
# Заказчик попросил не эмблему, а просто надпись WTO.
# Надпись рисуем картинкой, а не drawtext: банка — цилиндр, снятый чуть сверху,
# её поясок провисает к центру, и прямая строка выглядит криво. Гнём строку по
# той же дуге и ставим по фактическому центру банки (943, а не 933).
TIN_LABEL = (943, 880)      # центр надписи: середина корпуса банки
TIN_ARC = 0                 # РОВНО: изгиб по цилиндру рвал буквы ступеньками
# Банку накрываем чистым куском исходного кадра. Иначе цепочка тянет за собой
# то, что было нарисовано поверх: логотип из прошлой версии Kling перерисовал
# как каракули, и надпись легла на них.
TIN_PATCH = (800, 750, 270, 290)


_ANIM_ONE = """
query { videoAnimationsAccount(offset: 0, limit: 2) {
  id status modelName creditCost bestUrl resultUrl s3Url errorMessage } }
"""


async def _doitong_base(prompt: str, dest) -> bool:
    """База на подписке Doitong. Возвращает False, когда кредитов не хватает —
    тогда вызывающий уходит на Replicate."""
    async with Doitong() as d:
        if await d.credits() < 5000:
            return False
        url = await d.upload(WIDE_STILL, purpose="image")
        # Kling — единственный на Doitong, кто даёт 1080p по вменяемой цене:
        # 4200 за 10 секунд. Seedance 1.5 и 2.0-fast упираются в 720p, а полный
        # Seedance 2.0 берёт 30550 за 8 секунд в 1080p — на диалог не годится.
        q = ("mutation M($input: FreepikKlingVideoCreateInput!) "
             "{ freepikKlingVideoCreate(input: $input) { errors response { id } } }")
        try:
            node = (await d.gql(q, {"input": {
                "prompt": prompt, "imageUrl": url, "duration": 10,
                "aspectRatio": "16:9",
                "negativePrompt": "profile, head turned away, looking down, laughing, "
                                  "camera pan, zoom, framing change, hand near the tin"}})
                    )["freepikKlingVideoCreate"]
        except DoitongError as exc:
            print(f"    doitong отказал: {str(exc)[:120]}")
            return False
        if node.get("errors"):
            print(f"    doitong отказал: {node['errors']}")
            return False
        for _ in range(220):
            r = (await d.gql(_ANIM_ONE))["videoAnimationsAccount"][0]
            got = r.get("bestUrl") or r.get("resultUrl") or r.get("s3Url")
            if got:
                await d.download(got, dest)
                print(f"    база: {r['modelName']}, {r['creditCost']} кредитов")
                return True
            if (r.get("status") or "").lower() in ("failed", "error"):
                print(f"    doitong отказал: {r.get('errorMessage')}")
                return False
            await asyncio.sleep(8)
        return False


async def cmd_wide(limit: int | None = None) -> None:
    """Своя база на каждую реплику: Seedance стоит доллары, а не кредиты."""
    work = OUT / "wide2"
    work.mkdir(parents=True, exist_ok=True)
    async with httpx.AsyncClient(timeout=1200) as c:
        img = await upload(c, WIDE_STILL)
        for i, t in enumerate(TURNS[:limit] if limit else TURNS):
            who = t["who"]
            dest = work / f"scene_{i:02d}.mp4"
            if dest.exists():
                print(f"  = реплика {i:02d} уже есть")
                continue
            wav = VOICE / f"{i:02d}_{who}.wav"
            speaker = "the older man on the right" if who == "owner" else "the younger man on the left"
            listener = "the younger man on the left" if who == "owner" else "the older man on the right"
            prompt = (
                f"{speaker.capitalize()} {MOOD[i]} while {listener} listens and reacts. "
                "Both men keep their faces toward the camera, mouths visible to the lens, "
                "they glance at each other only with their eyes. Neither turns into profile, "
                "nobody looks down. The black tin on the table stays completely still, "
                "nobody touches it. Hookah smoke drifts, guests move in the background."
            )
            base = work / f"base_{i:02d}.mp4"
            if not base.exists():
                # Базы гоним на Doitong, пока хватает подписки (seedance-1.5-pro,
                # 1300 за 5 секунд), дальше — на Replicate за доллар. Липсинк в
                # любом случае только Replicate: у Doitong он не ведёт губы.
                ok = await _doitong_base(prompt, base)
                if not ok:
                    url = await predict(c, "bytedance/seedance-1-pro",
                                        {"image": img, "prompt": prompt, "duration": 10,
                                         "resolution": "1080p", "aspect_ratio": "16:9",
                                         "camera_fixed": True, "fps": 24}, label=f"base{i:02d}")
                    if not url:
                        print(f"  ✗ реплика {i:02d}: база не вышла")
                        continue
                    await fetch(c, url, base)

            secs = dur(wav)
            seg = work / f"seg_{i:02d}.mp4"
            sh("ffmpeg", "-y", "-v", "error", "-i", str(base), "-t", f"{secs:.2f}", "-an",
               "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p", str(seg))
            if dur(seg) < secs - 0.2:      # реплика длиннее базы — доклеиваем обратным ходом
                sh("ffmpeg", "-y", "-v", "error", "-i", str(base), "-filter_complex",
                   "[0:v]split[a][b];[b]reverse[r];[a][r]concat=n=2:v=1[v]", "-map", "[v]",
                   "-t", f"{secs:.2f}", "-an", "-c:v", "libx264", "-crf", "16",
                   "-pix_fmt", "yuv420p", str(seg))

            head_png = work / f"head_{i:02d}.png"
            sh("ffmpeg", "-y", "-v", "error", "-i", str(seg), "-frames:v", "1", str(head_png))
            x, y, w, h = _locate_head(head_png, who)
            print(f"    голова найдена: {x},{y} {w}×{h}")
            crop = work / f"crop_{i:02d}.mp4"
            sh("ffmpeg", "-y", "-v", "error", "-i", str(seg), "-vf",
               f"crop={w}:{h}:{x}:{y},scale=1024:1024:flags=lanczos", "-an",
               "-c:v", "libx264", "-crf", "15", "-pix_fmt", "yuv420p", str(crop))
            # Готовый липсинк переиспользуем: пересборка монтажа не должна
            # заново дёргать платную модель (на этом однажды упёрлись в баланс).
            synced = work / f"sync_{i:02d}.mp4"
            url = "cached" if synced.exists() else None
            for attempt in range(1, 4 if url is None else 0):
                url = await predict(c, "sync/lipsync-2",
                                    {"video": await upload(c, crop),
                                     "audio": await upload(c, wav)},
                                    label=f"sync{i:02d}#{attempt}")
                if url:
                    break
                print(f"    липсинк отбил, повтор {attempt + 1}/3")
                await asyncio.sleep(20)
            if not url:
                print(f"  ✗ реплика {i:02d}: липсинк не прошёл трижды")
                continue
            if url != "cached":
                await fetch(c, url, synced)

            mask = work / f"mask_{i:02d}.png"
            if not mask.exists():
                sh("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                   "color=c=black:s=1920x1088", "-vf",
                   f"drawbox=x={x + WIDE_BLUR}:y={y + WIDE_BLUR}:w={w - 2 * WIDE_BLUR}:"
                   f"h={h - 2 * WIDE_BLUR}:color=white:t=fill,gblur=sigma={WIDE_BLUR}",
                   "-frames:v", "1", str(mask))
            # Липсинк возвращает кроп чуть светлее оригинала, и на склейке
            # проступает прямоугольник вокруг головы. Считаем поправку по кадру
            # и гасим разницу до вклейки.
            lut = _match_levels(seg, synced, (x, y, w, h))
            patch = work / "tin_patch.png"
            if not patch.exists():
                px, py, pw, ph = TIN_PATCH
                sh("ffmpeg", "-y", "-v", "error", "-i", str(WIDE_STILL), "-vf",
                   f"crop={pw}:{ph}:{px}:{py}", "-frames:v", "1", str(patch))
            pmask = work / "tin_mask.png"
            if not pmask.exists():
                px, py, pw, ph = TIN_PATCH
                sh("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                   "color=c=black:s=1920x1088", "-vf",
                   f"drawbox=x={px + 14}:y={py + 14}:w={pw - 28}:h={ph - 28}:"
                   "color=white:t=fill,gblur=sigma=12", "-frames:v", "1", str(pmask))
            px, py, pw, ph = TIN_PATCH
            label = _label_png(work / "wto_label.png")
            from PIL import Image as _I
            lw, lh = _I.open(label).size
            lx, ly = TIN_LABEL[0] - lw // 2, TIN_LABEL[1] - lh // 2
            sh("ffmpeg", "-y", "-v", "error", "-i", str(seg), "-i", str(synced),
               "-i", str(mask), "-i", str(patch), "-i", str(pmask), "-i", str(label),
               "-filter_complex",
               f"[1:v]scale={w}:{h}:flags=lanczos,{lut},setpts=PTS-STARTPTS,"
               f"pad=1920:1088:{x}:{y},format=rgba[o];"
               "[2:v]format=gray[m];[o][m]alphamerge[oa];"
               "[0:v][oa]overlay=0:0:shortest=1[withhead];"
               f"[3:v]pad=1920:1088:{px}:{py},format=rgba[tp];"
               "[4:v]format=gray[tm];[tp][tm]alphamerge[tpa];"
               f"[withhead][tpa]overlay=0:0[clean];"
               f"[clean][5:v]overlay=x={{lx}}:y={{ly}}".format(lx=lx, ly=ly),
               "-r", "24", "-an", "-c:v", "libx264", "-crf", "18", "-preset", "medium",
               "-pix_fmt", "yuv420p", str(dest))
            print(f"  ✓ реплика {i:02d} ({who})  {dur(dest):.1f}с")


def cmd_wide_assemble() -> None:
    parts = sorted((OUT / "wide2").glob("scene_*.mp4"))
    if not parts:
        print("  ! сцен нет")
        return
    vl = OUT / "_wide2_v.txt"
    vl.write_text("".join(f"file '{p}'\n" for p in parts))
    out = OUT / "DIALOG_WIDE_FINAL.mp4"
    sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(vl),
       "-i", str(OUT / "voice_full.wav"), "-r", "24", "-c:v", "libx264", "-preset", "medium",
       "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
       "-shortest", str(out))
    print(f"  ✓ {out.relative_to(ROOT)}  {dur(out):.1f}с, сцен {len(parts)}")


# --- версия 2: непрерывная сцена, молчащий слушатель, чистый синхрон ---
# Три дефекта первой версии и их причины:
#   1) фон сбрасывался на каждой склейке — база каждой реплики стартовала с
#      одного и того же кадра; лечится цепочкой (старт = хвост предыдущей);
#   2) слушатель открывал рот и играл не по теме — в промте было настроение
#      только говорящего; теперь молчание слушателя прописано явно и в негативе;
#   3) рот не попадал в слова на части реплик — пересобираем базы.
LISTEN = ("The other man LISTENS IN SILENCE: his mouth stays CLOSED the whole time, "
          "he does not speak, does not smile, only small nods, blinks and a calm attentive "
          "look at his companion.")
NEG2 = ("both men talking, listener talking, listener open mouth, listener smiling, "
        "laughing, profile, head turned away, looking down, hands over face, "
        "camera pan, zoom, cut, scene change, framing change, hand near the tin")


def _label_png(dest, text="WTO", size=64, arc=None):
    """Готовит надпись, изогнутую по цилиндру банки."""
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont

    if dest.exists():
        return dest
    arc = TIN_ARC if arc is None else arc
    font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Impact.ttf", size)
    pad = size
    tmp = Image.new("RGBA", (size * 6, size * 3), (0, 0, 0, 0))
    d = ImageDraw.Draw(tmp)
    d.text((pad, pad), text, font=font, fill=(232, 200, 122, 255),
           stroke_width=2, stroke_fill=(0, 0, 0, 120))
    tmp = tmp.crop(tmp.getbbox())
    a = np.array(tmp)
    h, w = a.shape[:2]
    out = np.zeros((h + arc * 2, w, 4), dtype=np.uint8)
    for x in range(w):
        # провис по параболе: у краёв ноль, в середине максимум
        dy = int(round(arc * (1 - ((x - w / 2) / (w / 2)) ** 2)))
        out[dy:dy + h, x] = a[:, x]
    Image.fromarray(out).save(dest)
    return dest


def _match_levels(seg, synced, box):
    """Поправка яркости вклейки по области головы."""
    import numpy as np
    x, y, w, h = box
    def grab(src, vf):
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", "0.5", "-i", str(src),
                              "-vf", vf, "-frames:v", "1", "-f", "rawvideo",
                              "-pix_fmt", "rgb24", "-"], capture_output=True).stdout
        n = len(raw) // 3
        side = int(n ** 0.5)
        return np.frombuffer(raw[:side * side * 3], dtype=np.uint8).reshape(
            side, side, 3).astype(np.float32)
    a = grab(seg, f"crop={w}:{h}:{x}:{y},scale=256:256")
    b = grab(synced, "scale=256:256")
    parts = []
    for i, ch in enumerate("rgb"):
        k = a[:, :, i].std() / (b[:, :, i].std() + 1e-6)
        off = a[:, :, i].mean() - k * b[:, :, i].mean()
        parts.append(f"{ch}='clip(val*{k:.4f}{off:+.2f},0,255)'")
    return "lutrgb=" + ":".join(parts)


def _ncc(img, tpl):
    """Нормированная взаимная корреляция через БПФ."""
    import numpy as np
    h, w = tpl.shape
    H, W = img.shape
    t = tpl - tpl.mean()
    f = np.fft.rfft2(img, s=(H, W))
    g = np.fft.rfft2(t[::-1, ::-1], s=(H, W))
    corr = np.fft.irfft2(f * g, s=(H, W))[h - 1:, w - 1:]
    ii = np.cumsum(np.cumsum(img.astype(np.float64) ** 2, 0), 1)
    ii = np.pad(ii, ((1, 0), (1, 0)))
    energy = ii[h:, w:] - ii[:-h, w:] - ii[h:, :-w] + ii[:-h, :-w]
    score = corr / (np.sqrt(np.maximum(energy, 1e-6)) * np.sqrt((t ** 2).sum()) + 1e-9)
    y, x = np.unravel_index(np.argmax(score), score.shape)
    return float(score[y, x]), int(x), int(y)


def _locate_head(frame_png, who):
    """Ищет голову на кадре базы.

    Цепочка накапливает смещение: к третьей реплике камера наезжает, и рамка,
    прибитая к координатам исходного кадра, промахивается мимо лица — липсинк
    получает кроп без рта и перестаёт попадать в слова. Поэтому положение
    ищем на каждой реплике заново, шаблоном с исходного кадра.
    """
    import numpy as np
    from PIL import Image

    k = 4
    x, y, w, h = WIDE_HEAD[who]
    still = np.asarray(Image.open(WIDE_STILL).convert("L"), dtype=np.float64)
    tpl = still[y:y + h, x:x + w][::k, ::k]
    # Ищем только вокруг ожидаемого места: без этого шаблон однажды нашёлся
    # на диване внизу кадра (y=669 вместо 30), и липсинк ушёл мимо лица.
    M = 260
    box = (max(0, x - M), max(0, y - M), min(1920, x + w + M), min(1088, y + h + M))
    shot = Image.open(frame_png).convert("L").crop(box)
    best = (-1.0, 1.0, x, y)
    for scale in [round(v, 3) for v in np.arange(0.85, 1.45, 0.05)]:
        small = np.asarray(shot.resize((int(shot.width / k / scale),
                                        int(shot.height / k / scale))), dtype=np.float64)
        if small.shape[0] <= tpl.shape[0] or small.shape[1] <= tpl.shape[1]:
            continue
        score, sx, sy = _ncc(small, tpl)
        if score > best[0]:
            best = (score, scale,
                    box[0] + int(sx * k * scale), box[1] + int(sy * k * scale))
    _, scale, nx, ny = best
    return nx, ny, int(w * scale), int(h * scale)


async def cmd_flow(limit: int | None = None) -> None:
    """Собирает диалог как одну непрерывную сцену."""
    work = OUT / "flow"
    work.mkdir(parents=True, exist_ok=True)
    async with httpx.AsyncClient(timeout=1200) as c:
        for i, t in enumerate(TURNS[:limit] if limit else TURNS):
            who = t["who"]
            dest = work / f"scene_{i:02d}.mp4"
            if dest.exists():
                print(f"  = реплика {i:02d} уже есть")
                continue
            wav = VOICE / f"{i:02d}_{who}.wav"
            secs = dur(wav)
            speaker = ("the older man on the right" if who == "owner"
                       else "the younger man on the left")
            prompt = (
                f"{speaker.capitalize()} {MOOD[i]}. {LISTEN} "
                "Both men keep their faces toward the camera, mouths visible to the lens, "
                "they glance at each other only with their eyes. "
                "The black tin on the table stays completely still, nobody touches it. "
                "Hookah smoke drifts, guests move slightly in the background. "
                "Locked-off tripod, static camera, no zoom, no pan, no cut, one continuous shot."
            )
            # старт = хвост предыдущей реплики: тогда фон, дым и позы продолжаются,
            # а не откатываются в начало на каждой склейке
            # Стартовый кадр — хвост последней ГОТОВОЙ сцены: если какая-то
            # реплика не собралась, цепочка не рвётся, а продолжается с той,
            # что есть.
            start = work / f"start_{i:02d}.png"
            prev = next((work / f"scene_{k:02d}.mp4" for k in range(i - 1, -1, -1)
                         if (work / f"scene_{k:02d}.mp4").exists()), None)
            if prev is None:
                sh("ffmpeg", "-y", "-v", "error", "-i", str(WIDE_STILL), "-frames:v", "1",
                   str(start))
            else:
                sh("ffmpeg", "-y", "-v", "error", "-sseof", "-0.10", "-i", str(prev),
                   "-frames:v", "1", "-update", "1", str(start))

            base = work / f"base_{i:02d}.mp4"
            if not base.exists():
                if not await _kling_base(prompt, start, base):
                    print(f"  ✗ реплика {i:02d}: база не вышла")
                    continue

            seg = work / f"seg_{i:02d}.mp4"
            sh("ffmpeg", "-y", "-v", "error", "-i", str(base), "-t", f"{secs:.2f}", "-an",
               "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p", str(seg))
            if dur(seg) < secs - 0.2:
                # Реплика длиннее базы. Раньше я дотягивал обратным проходом —
                # на экране это читалось как «время пошло вспять» (заказчик
                # заметил на 47-й секунде). Теперь генерим ПРОДОЛЖЕНИЕ сцены
                # с хвоста первой части и склеиваем встык.
                tail = work / f"tail_{i:02d}.png"
                sh("ffmpeg", "-y", "-v", "error", "-sseof", "-0.10", "-i", str(base),
                   "-frames:v", "1", "-update", "1", str(tail))
                base_b = work / f"base_{i:02d}b.mp4"
                if not base_b.exists() and not await _kling_base(prompt, tail, base_b):
                    print(f"  ✗ реплика {i:02d}: продолжение не вышло")
                    continue
                lst = work / f"cat_{i:02d}.txt"
                lst.write_text(f"file '{base}'\nfile '{base_b}'\n")
                joined = work / f"joined_{i:02d}.mp4"
                sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0",
                   "-i", str(lst), "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p",
                   "-an", str(joined))
                sh("ffmpeg", "-y", "-v", "error", "-i", str(joined), "-t", f"{secs:.2f}",
                   "-an", "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p", str(seg))

            head_png = work / f"head_{i:02d}.png"
            sh("ffmpeg", "-y", "-v", "error", "-i", str(seg), "-frames:v", "1", str(head_png))
            x, y, w, h = _locate_head(head_png, who)
            print(f"    голова найдена: {x},{y} {w}×{h}")
            crop = work / f"crop_{i:02d}.mp4"
            sh("ffmpeg", "-y", "-v", "error", "-i", str(seg), "-vf",
               f"crop={w}:{h}:{x}:{y},scale=1024:1024:flags=lanczos", "-an",
               "-c:v", "libx264", "-crf", "15", "-pix_fmt", "yuv420p", str(crop))
            # Готовый липсинк переиспользуем: пересборка монтажа не должна
            # заново дёргать платную модель (на этом однажды упёрлись в баланс).
            synced = work / f"sync_{i:02d}.mp4"
            url = "cached" if synced.exists() else None
            for attempt in range(1, 4 if url is None else 0):
                url = await predict(c, "sync/lipsync-2",
                                    {"video": await upload(c, crop),
                                     "audio": await upload(c, wav)},
                                    label=f"sync{i:02d}#{attempt}")
                if url:
                    break
                print(f"    липсинк отбил, повтор {attempt + 1}/3")
                await asyncio.sleep(20)
            if not url:
                print(f"  ✗ реплика {i:02d}: липсинк не прошёл трижды")
                continue
            if url != "cached":
                await fetch(c, url, synced)

            mask = work / f"mask_{i:02d}.png"
            if not mask.exists():
                sh("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                   "color=c=black:s=1920x1088", "-vf",
                   f"drawbox=x={x + WIDE_BLUR}:y={y + WIDE_BLUR}:w={w - 2 * WIDE_BLUR}:"
                   f"h={h - 2 * WIDE_BLUR}:color=white:t=fill,gblur=sigma={WIDE_BLUR}",
                   "-frames:v", "1", str(mask))
            # Липсинк возвращает кроп чуть светлее оригинала, и на склейке
            # проступает прямоугольник вокруг головы. Считаем поправку по кадру
            # и гасим разницу до вклейки.
            lut = _match_levels(seg, synced, (x, y, w, h))
            patch = work / "tin_patch.png"
            if not patch.exists():
                px, py, pw, ph = TIN_PATCH
                sh("ffmpeg", "-y", "-v", "error", "-i", str(WIDE_STILL), "-vf",
                   f"crop={pw}:{ph}:{px}:{py}", "-frames:v", "1", str(patch))
            pmask = work / "tin_mask.png"
            if not pmask.exists():
                px, py, pw, ph = TIN_PATCH
                sh("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                   "color=c=black:s=1920x1088", "-vf",
                   f"drawbox=x={px + 14}:y={py + 14}:w={pw - 28}:h={ph - 28}:"
                   "color=white:t=fill,gblur=sigma=12", "-frames:v", "1", str(pmask))
            px, py, pw, ph = TIN_PATCH
            label = _label_png(work / "wto_label.png")
            from PIL import Image as _I
            lw, lh = _I.open(label).size
            lx, ly = TIN_LABEL[0] - lw // 2, TIN_LABEL[1] - lh // 2
            sh("ffmpeg", "-y", "-v", "error", "-i", str(seg), "-i", str(synced),
               "-i", str(mask), "-i", str(patch), "-i", str(pmask), "-i", str(label),
               "-filter_complex",
               f"[1:v]scale={w}:{h}:flags=lanczos,{lut},setpts=PTS-STARTPTS,"
               f"pad=1920:1088:{x}:{y},format=rgba[o];"
               "[2:v]format=gray[m];[o][m]alphamerge[oa];"
               "[0:v][oa]overlay=0:0:shortest=1[withhead];"
               f"[3:v]pad=1920:1088:{px}:{py},format=rgba[tp];"
               "[4:v]format=gray[tm];[tp][tm]alphamerge[tpa];"
               f"[withhead][tpa]overlay=0:0[clean];"
               f"[clean][5:v]overlay=x={{lx}}:y={{ly}}".format(lx=lx, ly=ly),
               "-r", "24", "-an", "-c:v", "libx264", "-crf", "18", "-preset", "medium",
               "-pix_fmt", "yuv420p", str(dest))
            print(f"  ✓ реплика {i:02d} ({who})  {dur(dest):.1f}с")


async def _kling_base(prompt: str, start, dest) -> bool:
    async with Doitong() as d:
        if await d.credits() < 5000:
            print("    кредитов не хватает")
            return False
        url = await d.upload(start, purpose="image")
        q = ("mutation M($input: FreepikKlingVideoCreateInput!) "
             "{ freepikKlingVideoCreate(input: $input) { errors response { id } } }")
        try:
            node = (await d.gql(q, {"input": {
                "prompt": prompt, "imageUrl": url, "duration": 10,
                "aspectRatio": "16:9", "negativePrompt": NEG2}}))["freepikKlingVideoCreate"]
        except DoitongError as exc:
            print(f"    doitong: {str(exc)[:120]}")
            return False
        if node.get("errors"):
            print(f"    doitong: {node['errors']}")
            return False
        for _ in range(240):
            r = (await d.gql(_ANIM_ONE))["videoAnimationsAccount"][0]
            got = r.get("bestUrl") or r.get("resultUrl") or r.get("s3Url")
            if got:
                await d.download(got, dest)
                print(f"    база: {r['modelName']}, {r['creditCost']} кредитов")
                return True
            if (r.get("status") or "").lower() in ("failed", "error"):
                print(f"    doitong: {r.get('errorMessage')}")
                return False
            await asyncio.sleep(8)
        return False


FADE = 0.0    # НАПЛЫВ ЗАПРЕЩЁН: он укорачивает видео на длину перехода,
              # и звук уезжает относительно губ. Синхрон важнее прыжка поз.


def cmd_flow_assemble() -> None:
    parts = sorted((OUT / "flow").glob("scene_*.mp4"))
    if not parts:
        print("  ! сцен нет")
        return
    # Короткий наплыв вместо встык: Kling заново усаживает людей в начале каждой
    # генерации, и на резком стыке видно, как меняются позы рук и ног.
    vl = OUT / "_flow_v.txt"
    vl.write_text("".join(f"file '{pth}'\n" for pth in parts))
    out = OUT / "DIALOG_FLOW.mp4"
    sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(vl),
       "-i", str(OUT / "voice_full.wav"), "-r", "24", "-c:v", "libx264", "-preset", "medium",
       "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
       "-shortest", str(out))
    print(f"  ✓ {out.relative_to(ROOT)}  {dur(out):.1f}с, сцен {len(parts)}")


def cmd_assemble() -> None:
    shots = sorted((OUT / "shot").glob("[0-9]*_*.mp4"))
    shots = [p for p in shots if not p.stem.endswith("_in")]
    if not shots:
        print("  ! планов нет")
        return
    lst = OUT / "_audio.txt"
    lst.write_text("".join(f"file '{VOICE / (p.stem + '.wav')}'\n" for p in shots))
    cat = OUT / "voice_full.wav"
    sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
       "-ar", "16000", "-ac", "1", str(cat))
    vl = OUT / "_video.txt"
    vl.write_text("".join(f"file '{p}'\n" for p in shots))
    out = OUT / "DIALOG_SOLO.mp4"
    sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(vl),
       "-i", str(cat), "-r", "24", "-c:v", "libx264", "-preset", "medium", "-crf", "18",
       "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-shortest", str(out))
    print(f"  ✓ {out.relative_to(ROOT)}  {dur(out):.1f}с, планов {len(shots)}")


if __name__ == "__main__":
    sys.stdout.reconfigure(line_buffering=True)
    cmd = sys.argv[1] if len(sys.argv) > 1 else "stills"
    arg = int(sys.argv[2]) if len(sys.argv) > 2 else None
    if cmd == "stills":
        asyncio.run(cmd_stills())
    elif cmd == "bases":
        asyncio.run(cmd_bases(arg))
    elif cmd == "sync":
        asyncio.run(cmd_sync(arg))
    elif cmd == "flow":
        asyncio.run(cmd_flow(arg))
    elif cmd == "flow_assemble":
        cmd_flow_assemble()
    elif cmd == "wide":
        asyncio.run(cmd_wide(arg))
    elif cmd == "wide_assemble":
        cmd_wide_assemble()
    elif cmd == "scene":
        asyncio.run(cmd_scene(arg))
    elif cmd == "scene_assemble":
        cmd_scene_assemble()
    elif cmd == "assemble":
        cmd_assemble()
    else:
        raise SystemExit("использование: stills | bases [N] | sync [N] | assemble")
