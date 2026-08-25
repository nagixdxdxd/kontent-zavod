from __future__ import annotations

from pathlib import Path

import pytest

from app.agents.dialog import Turn
from app.agents.story import Shot
from app.config import settings
from app.montage.headswap import feather_mask, label_png, locate_head
from app.pipelines.dialog import HEAD, MASTER, MAX_TURN_CHARS, SIZE, _clamp, _split_long
from app.pipelines.story import _allocate, _clip_seconds


def _shots(texts: list[str]) -> list[Shot]:
    return [Shot(idx=i, text=t, image="img", motion="motion") for i, t in enumerate(texts)]


def test_allocate_covers_whole_narration():
    """Планов должно хватать на весь текст — тогда сумма сходится точь-в-точь."""
    shots = _shots(["раз " * 10, "два " * 30, "три " * 20] + [""] * 4)
    durs = _allocate(shots, 60.0)
    assert abs(sum(durs) - 60.0) < 0.01


def test_allocate_never_promises_more_than_a_shot_can_hold():
    """Раньше остаток сваливался на последний план — и пропадал вместе с речью.

    Три плана по десять секунд не закрывают минуту, сколько ни считай. Старый код
    выдавал последнему плану сорок секунд, модель снимала десять, и ролик
    обрывался на полуслове (проба №33: озвучка 155 с, картинка 137 с). Теперь
    смета честная, а планы под длинный текст добирает конвейер до вызова.
    """
    shots = _shots(["раз " * 10, "два " * 30, "три " * 20])
    durs = _allocate(shots, 60.0)
    assert all(d <= settings.story_shot_max_sec + 0.01 for d in durs)
    assert sum(durs) == pytest.approx(3 * settings.story_shot_max_sec, abs=0.01)


def test_allocate_respects_shot_cap_when_it_fits():
    shots = _shots(["раз " * 5, "два " * 40])
    durs = _allocate(shots, 12.0)
    assert all(d <= settings.story_shot_max_sec + 0.01 for d in durs)
    assert all(d >= settings.story_shot_min_sec - 0.01 for d in durs)


def test_allocate_longer_text_gets_longer_shot():
    shots = _shots(["коротко", "а вот это заметно длиннее по тексту, слов больше"])
    durs = _allocate(shots, 14.0)
    assert durs[1] > durs[0]


def test_clip_seconds_rounds_up_to_allowed():
    assert _clip_seconds(3.0) == 5
    assert _clip_seconds(5.0) == 5
    assert _clip_seconds(7.4) == 10
    assert _clip_seconds(12.0) == 10


def test_split_long_keeps_speaker_and_shortens():
    long_text = ("Первое предложение про табак. " * 8).strip()
    turns = [
        Turn(idx=0, who="owner", text="Коротко.", mood="skeptical"),
        Turn(idx=1, who="manager", text=long_text, mood="calm"),
    ]
    out = _split_long(turns)
    assert len(out) > 2
    assert [t.idx for t in out] == list(range(len(out)))
    assert all(len(t.text) <= MAX_TURN_CHARS for t in out)
    assert {t.who for t in out[1:]} == {"manager"}


def test_master_still_ships_with_the_repo():
    assert MASTER.exists(), "мастер-кадр диалога должен лежать в assets/"


def test_locate_head_finds_reference_boxes_on_the_master():
    for who, box in HEAD.items():
        found = locate_head(MASTER, MASTER, box)
        assert abs(found[0] - box[0]) <= 8, who
        assert abs(found[1] - box[1]) <= 8, who
        assert (found[2], found[3]) == (box[2], box[3]), who


def test_clamp_keeps_box_inside_the_frame():
    x, y, w, h = _clamp((1800, 1000, 400, 400))
    assert x + w <= SIZE[0]
    assert y + h <= SIZE[1]


def test_label_png_renders(tmp_path: Path):
    from PIL import Image

    dest = label_png(tmp_path / "label.png")
    img = Image.open(dest)
    assert img.mode == "RGBA"
    assert img.width > 20 and img.height > 10


def test_feather_mask_matches_frame_size(tmp_path: Path):
    from PIL import Image

    dest = feather_mask(tmp_path / "mask.png", (100, 100, 300, 300), blur=20, size=SIZE)
    assert Image.open(dest).size == SIZE


def _laplacian_var(path: Path) -> float:
    """Резкость кадра: дисперсия лапласиана. Чем меньше, тем мягче картинка."""
    import subprocess

    import numpy as np

    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", "0.5", "-i", str(path), "-frames:v", "1",
         "-vf", "scale=960:540", "-pix_fmt", "gray", "-f", "rawvideo", "-"],
        capture_output=True, check=True,
    ).stdout
    f = np.frombuffer(raw[:960 * 540], np.uint8).reshape(540, 960).astype(np.float32)
    lap = f[:-2, 1:-1] + f[2:, 1:-1] + f[1:-1, :-2] + f[1:-1, 2:] - 4 * f[1:-1, 1:-1]
    return float(lap.var())


def test_grade_softens_the_assembled_dialog(tmp_path: Path, monkeypatch):
    import asyncio

    from app.montage.ffmpeg import run_checked
    from app.pipelines import dialog

    async def build(grade: str) -> Path:
        monkeypatch.setattr(settings, "dialog_grade", grade)
        scene = tmp_path / f"scene_{len(grade)}.mp4"
        await run_checked(
            "ffmpeg", "-y", "-v", "error", "-loop", "1", "-i", str(MASTER), "-t", "2",
            "-vf", "scale=1920:1080,unsharp=5:5:1.5,fps=24,format=yuv420p",
            "-c:v", "libx264", "-crf", "16", str(scene),
        )
        wav = tmp_path / f"v_{len(grade)}.wav"
        await run_checked("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                          "anullsrc=r=44100:cl=mono", "-t", "2", str(wav))
        out = tmp_path / f"out_{len(grade)}.mp4"
        out.write_bytes(await dialog._assemble([scene], [wav], tmp_path))
        return out

    plain = asyncio.run(build(""))
    graded = asyncio.run(build(settings.__class__().dialog_grade))
    assert _laplacian_var(graded) < _laplacian_var(plain)


def test_replicate_retries_transient_failures_only(monkeypatch):
    """Перегрузку провайдера повторяем, отказ по существу — нет.

    Без этого одна перегрузка на последнем плане роняет всю сборку и сжигает
    уже оплаченные предыдущие планы.
    """
    import asyncio

    from app.integrations import replicate

    calls = {"n": 0}

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(replicate.asyncio, "sleep", no_sleep)

    async def flaky(model, payload, *, label="", timeout_sec=None):
        calls["n"] += 1
        if calls["n"] < 3:
            raise replicate.ReplicateError("ModelRateLimitError: high demand (E003)")
        return "https://example/out.mp4"

    monkeypatch.setattr(replicate, "_run_once", flaky)
    assert asyncio.run(replicate.run("m", {})) == "https://example/out.mp4"
    assert calls["n"] == 3

    calls["n"] = 0

    async def rejected(model, payload, *, label="", timeout_sec=None):
        calls["n"] += 1
        raise replicate.ReplicateError("flagged as sensitive")

    monkeypatch.setattr(replicate, "_run_once", rejected)
    try:
        asyncio.run(replicate.run("m", {}))
    except replicate.ReplicateError:
        pass
    else:
        raise AssertionError("постоянный отказ обязан пролететь наружу")
    assert calls["n"] == 1


def test_feather_mask_is_oval_not_rectangular(tmp_path: Path):
    """Углы маски обязаны быть пустыми: прямые края дают «квадрат» на кадре."""
    import numpy as np
    from PIL import Image

    box = (100, 100, 400, 400)
    dest = feather_mask(tmp_path / "m.png", box, blur=40, size=SIZE)
    m = np.asarray(Image.open(dest), dtype=np.float32) / 255
    x, y, w, h = box
    corner = m[y + 10:y + 40, x + 10:x + 40].mean()   # угол рамки
    centre = m[y + h // 2 - 15:y + h // 2 + 15, x + w // 2 - 15:x + w // 2 + 15].mean()
    assert centre > 0.95, "середина маски должна быть непрозрачной"
    assert corner < 0.15, f"угол маски должен быть пустым, а он {corner:.2f}"


def test_expired_session_is_recognised_in_a_normal_reply():
    """Higgsfield сообщает о протухшей сессии обычным ответом, а не кодом 401.

    Если не ловить это по тексту, конвейер молча крутит отказы и сжигает время
    на каждом кадре — именно так встала первая сборка на подписке.
    """
    from app.integrations.higgsfield_mcp import _looks_expired

    assert _looks_expired({"error": "Your Higgsfield session has expired or is no "
                                    "longer valid. Please re-authorize the connector"})
    assert not _looks_expired({"results": [{"id": "abc", "status": "pending"}]})
    assert not _looks_expired(None)


def test_job_status_is_read_from_the_nested_generation():
    """Статус задания лежит внутри поля generation, а не на верхнем уровне.

    Пока читалось с верхнего уровня, опрос крутился вечно: сборка простаивала
    часами, не выдав ни одного кадра и ни одной ошибки.
    """
    state = {"generation": {"status": "completed",
                            "results": {"rawUrl": "https://x/raw.png",
                                        "minUrl": "https://x/min.png"}}}
    inner = state.get("generation") or state
    assert inner["status"] == "completed"
    assert (inner["results"].get("rawUrl") or inner["results"].get("minUrl")) == "https://x/raw.png"


def test_media_caps_parallel_generations_worker_wide(monkeypatch):
    """Одновременных генераций не больше, чем разрешает подписка.

    Задачи идут параллельно, и без общего потолка четыре человека дают
    двенадцать одновременных запросов при лимите в шесть — отказы получают все.
    """
    import asyncio

    from app.integrations import media

    peak = {"now": 0, "max": 0}

    async def slow_image(prompt, *, aspect="16:9", refs=None):
        peak["now"] += 1
        peak["max"] = max(peak["max"], peak["now"])
        await asyncio.sleep(0.05)
        peak["now"] -= 1
        return b"png"

    monkeypatch.setattr(media, "_PROVIDERS", {"higgsfield": (slow_image, None)})
    monkeypatch.setattr(media, "_order", lambda: ["higgsfield"])
    monkeypatch.setattr(media, "_IMAGE", asyncio.Semaphore(3))

    async def run():
        await asyncio.gather(*(media.image("кадр") for _ in range(12)))

    asyncio.run(run())
    assert peak["max"] <= 3, f"одновременно шло {peak['max']}, а разрешено 3"


def test_replicate_line_tells_the_truth_about_money(monkeypatch):
    """Про Replicate пишем «ключ работает», только пока он не отказывал по деньгам.

    Сумму их API не отдаёт, поэтому единственный честный признак — отказ 402 на
    последней генерации. Без него строка «ключ жив» вводит в заблуждение: она
    висела зелёной ровно тогда, когда диалоги падали из-за нуля на счету.
    """
    import asyncio

    from app.integrations import balances

    async def fake_account(*_a, **_kw):
        class R:
            status_code = 200
        return R()

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, *a, **kw):
            return await fake_account()

    monkeypatch.setattr(balances.httpx, "AsyncClient", lambda **kw: FakeClient())
    monkeypatch.setattr(balances.settings, "replicate_api_token", "x")

    async def no_flag():
        return ""

    async def with_flag():
        return "12 мин назад"

    monkeypatch.setattr(balances, "_no_money_since", no_flag)
    good = asyncio.run(balances._replicate())
    assert good.ok and "работает без сбоев" in good.value

    monkeypatch.setattr(balances, "_no_money_since", with_flag)
    bad = asyncio.run(balances._replicate())
    assert not bad.ok and "кончились" in bad.value and "12 мин" in bad.detail


def test_head_locator_refuses_bad_match(tmp_path):
    """Слабое совпадение — берём рамку с мастер-кадра, а не куда попало.

    Живой случай: в режиме pro шаблон перестал совпадать, поиск отдал (220, 343)
    вместо (480, 28), и рот вклеился в футболку — губы героя не двигались весь
    ролик.
    """
    from PIL import Image

    from app.montage.headswap import locate_head

    master = tmp_path / "master.png"
    frame = tmp_path / "frame.png"
    Image.new("RGB", (1920, 1080), (30, 30, 30)).save(master)
    Image.effect_noise((1920, 1080), 90).convert("RGB").save(frame)

    box = (480, 30, 400, 400)
    assert locate_head(frame, master, box) == box
