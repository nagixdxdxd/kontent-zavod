"""Стенд: один и тот же кадр прогоняется через ВСЕ видео-модели Doitong.

Смысл — увидеть на одном материале, кто как оживляет наш кадр: движение, лицо,
артефакты, цена. Итог — сводный ролик с подписями моделей.

Контракты у мутаций разные (`imageUrl`, `imageUrls`, `firstFrameUrl`, `images`),
и тип ответа тоже, поэтому схема разбирается на ходу интроспекцией: у каждой
мутации ищется поле-объект в payload и из него берётся id. Ничего не зашито —
переименуют поле, стенд это увидит, а не упадёт молча.

    python -m scripts.doitong_video_bench list          # что есть, без трат
    python -m scripts.doitong_video_bench run [N]       # прогон, N моделей
    python -m scripts.doitong_video_bench reel          # сводный ролик
"""
from __future__ import annotations

import asyncio
import json
import sys

from app.integrations.doitong import Doitong, DoitongError
from scripts.objection_bench import ROOT, dur, sh

OUT = ROOT / "test_output" / "doitong_bench"
FRAME = ROOT / "test_output" / "dialog_habit" / "base.png"
PROMPT = ("The two men keep talking calmly across the table, small natural head "
          "movements and blinking, the hookah smoke drifts slowly. "
          "Locked-off camera, no zoom, no pan.")
SECONDS = 5

# Модели, принимающие кадр на вход. Имя поля под картинку у каждой своё.
MODELS: list[tuple[str, str, dict]] = [
    ("Veo 3", "directVeo3VideoCreate", {"imageUrl": None, "durationSeconds": SECONDS}),
    ("Kling 2.5 (fal)", "falKling25VideoCreate", {"imageUrl": None, "duration": SECONDS}),
    ("Kling O1 (fal)", "falKlingO1VideoCreate", {"imageUrls": [], "duration": SECONDS}),
    ("Kling 2.5 (freepik)", "freepikKlingV25VideoCreate", {"imageUrl": None, "duration": SECONDS}),
    ("Kling (freepik)", "freepikKlingVideoCreate", {"imageUrl": None, "duration": SECONDS}),
    ("Gemini Omni", "geminiOmniVideoCreate", {"imageUrls": [], "duration": SECONDS}),
    ("Grok", "grokVideoCreate", {"imageUrl": None, "duration": SECONDS}),
    ("Luma", "lumaVideoCreate", {"imageUrl": None, "duration": SECONDS}),
    ("Hailuo 2.3", "minimax23VideoCreate", {"imageUrl": None, "duration": SECONDS}),
    ("Hailuo 2.3 Fast", "minimax23FastVideoCreate", {"imageUrl": None, "duration": SECONDS}),
    ("Hailuo", "minimaxVideoCreate", {"imageUrl": None, "duration": SECONDS}),
    ("Seedance 2", "seedance2VideoCreate", {"imageUrl": None, "duration": SECONDS}),
    ("Seedance 2 Fast", "seedance2FastVideoCreate", {"imageUrl": None, "duration": SECONDS}),
    ("Seedance Ark", "seedanceArkVideoCreate", {"imageUrl": None, "duration": SECONDS}),
    ("Seedance", "seedanceVideoCreate", {"imageUrl": None}),
    ("Sora", "soraVideoCreate", {"imageUrl": None, "duration": SECONDS}),
    ("Sora (text)", "soraTextVideoCreate", {"imageUrl": None, "seconds": SECONDS}),
    ("Vidu", "viduVideoCreate", {"images": [], "duration": SECONDS}),
    ("Wan i2v", "wanImageToVideoCreate", {"imageUrl": None, "duration": SECONDS}),
    ("Wan", "wanVideoCreate", {"imageUrl": None}),
]

_STATUS = """
query Animation($id: ID!) {
  videoAnimation(id: $id) { id status videoUrl s3Url url creditCost errorMessage }
}
"""


def _input_type(name: str) -> str:
    return name[0].upper() + name[1:] + "Input"


async def _payload_field(agent: Doitong, mutation: str) -> str:
    """Ищет в ответе мутации поле-объект, в котором лежит id задачи."""
    t = mutation[0].upper() + mutation[1:] + "Payload"
    data = await agent.gql(f'{{ __type(name:"{t}"){{ fields{{ name type{{ kind name '
                           f'ofType{{ kind name }} }} }} }} }}')
    for f in (data.get("__type") or {}).get("fields") or []:
        if f["name"] in ("errors", "clientMutationId", "success"):
            continue
        kind = f["type"].get("kind") or (f["type"].get("ofType") or {}).get("kind")
        if kind in ("OBJECT", "NON_NULL", "LIST"):
            return f["name"]
    raise DoitongError(f"{mutation}: в ответе нет поля с задачей")


async def cmd_list() -> None:
    async with Doitong() as agent:
        for label, mutation, _ in MODELS:
            try:
                field = await _payload_field(agent, mutation)
                print(f"  ✓ {label:22} {mutation}  → {field}")
            except DoitongError as exc:
                print(f"  ✗ {label:22} {mutation}  — {exc}")


async def cmd_run(limit: int | None = None) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    report: dict = json.loads((OUT / "report.json").read_text()) if (
        OUT / "report.json").exists() else {}
    async with Doitong() as agent:
        url = await agent.upload(FRAME, purpose="image")
        for label, mutation, payload in MODELS[:limit] if limit else MODELS:
            dest = OUT / f"{mutation}.mp4"
            if dest.exists():
                print(f"  = {label} уже есть")
                continue
            before = await agent.credits()
            body = {"prompt": PROMPT}
            for key, sample in payload.items():
                body[key] = [url] if isinstance(sample, list) else (
                    url if sample is None else sample)
            try:
                field = await _payload_field(agent, mutation)
                query = (f"mutation M($input: {_input_type(mutation)}!) "
                         f"{{ {mutation}(input: $input) {{ errors {field} {{ id }} }} }}")
                node = (await agent.gql(query, {"input": body})).get(mutation) or {}
                if node.get("errors"):
                    raise DoitongError(str(node["errors"])[:160])
                task = node.get(field) or {}
                task = task[0] if isinstance(task, list) and task else task
                if not task.get("id"):
                    raise DoitongError(f"ответ без id: {json.dumps(node)[:120]}")
                got = await agent.gql(_STATUS, {"id": task["id"]})
                anim = got.get("videoAnimation") or {}
                waited = 0
                while waited < 1800 and not anim.get("videoUrl"):
                    if (anim.get("status") or "").lower() in ("failed", "error"):
                        raise DoitongError(anim.get("errorMessage") or "failed")
                    await asyncio.sleep(6)
                    waited += 6
                    anim = (await agent.gql(_STATUS, {"id": task["id"]})).get(
                        "videoAnimation") or {}
                if not anim.get("videoUrl"):
                    raise DoitongError("не дождались")
                await agent.download(anim["videoUrl"], dest)
                spent = before - await agent.credits()
                report[mutation] = {"label": label, "ok": True, "credits": spent,
                                    "seconds": round(dur(dest), 1)}
                print(f"  ✓ {label:22} {dur(dest):4.1f}s  {spent} кредитов")
            except DoitongError as exc:
                report[mutation] = {"label": label, "ok": False, "error": str(exc)[:200]}
                print(f"  ✗ {label:22} {str(exc)[:110]}")
            (OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))


def cmd_reel() -> None:
    report = json.loads((OUT / "report.json").read_text())
    parts = []
    for mutation, row in report.items():
        clip = OUT / f"{mutation}.mp4"
        if not row.get("ok") or not clip.exists():
            continue
        tagged = OUT / f"tag_{mutation}.mp4"
        label = row["label"].replace(":", "\\:").replace("'", "")
        sh("ffmpeg", "-y", "-v", "error", "-i", str(clip), "-vf",
           "scale=1920:1080:force_original_aspect_ratio=decrease,"
           "pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1,"
           f"drawtext=text='{label}':fontsize=52:fontcolor=white:box=1:boxcolor=black@0.6:"
           "boxborderw=18:x=60:y=h-140",
           "-r", "25", "-c:v", "libx264", "-crf", "20", "-pix_fmt", "yuv420p",
           "-an", str(tagged))
        parts.append(tagged)
    if not parts:
        print("  ! нечего собирать")
        return
    lst = OUT / "_reel.txt"
    lst.write_text("".join(f"file '{p}'\n" for p in parts))
    out = OUT / "DOITONG_MODELS.mp4"
    sh("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
       "-c:v", "libx264", "-crf", "20", "-pix_fmt", "yuv420p", "-r", "25", str(out))
    print(f"  ✓ {out.relative_to(ROOT)}  {dur(out):.1f}s, моделей {len(parts)}")


if __name__ == "__main__":
    sys.stdout.reconfigure(line_buffering=True)
    cmd = sys.argv[1] if len(sys.argv) > 1 else "list"
    arg = int(sys.argv[2]) if len(sys.argv) > 2 else None
    if cmd == "list":
        asyncio.run(cmd_list())
    elif cmd == "run":
        asyncio.run(cmd_run(arg))
    elif cmd == "reel":
        cmd_reel()
    else:
        raise SystemExit("использование: list | run [N] | reel")
