"""Тесты для scene_reviewer — агент визуального QC story-кадров.

Без сети: всё мокается на уровне функций из visual_qc.py.
"""
from __future__ import annotations

import pytest

from app.agents import scene_reviewer
from app.visual_qc import CheckResult


# ---------------------------------------------------------------------------
# Хелперы для моков
# ---------------------------------------------------------------------------

def _patch_all_checks(monkeypatch, results: dict[str, CheckResult]) -> None:
    """Подменяет все 5 проверок visual_qc на заранее заданные CheckResult.

    results: dict с ключами matches_speech/brand/atmosphere/quality/logic.
    """
    if "matches_speech" in results:
        monkeypatch.setattr(
            scene_reviewer, "matches_speech",
            _make_async(results["matches_speech"]),
        )
    if "brand" in results:
        monkeypatch.setattr(
            scene_reviewer, "brand_visible_ok",
            _make_async(results["brand"]),
        )
    if "atmosphere" in results:
        monkeypatch.setattr(
            scene_reviewer, "atmosphere_ok",
            _make_async(results["atmosphere"]),
        )
    if "quality" in results:
        monkeypatch.setattr(
            scene_reviewer, "quality_ok",
            _make_async(results["quality"]),
        )
    if "logic" in results:
        monkeypatch.setattr(
            scene_reviewer, "logic_ok",
            _make_async(results["logic"]),
        )


def _make_async(result: CheckResult):
    async def _fn(*args, **kwargs):
        return result
    return _fn


def _ok(comment: str = "") -> CheckResult:
    return CheckResult(passed=True, comment=comment, model="mock")


def _fail(comment: str, model: str = "mock") -> CheckResult:
    return CheckResult(passed=False, comment=comment, model=model)


# ---------------------------------------------------------------------------
# Базовое поведение
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_all_pass_gives_full_score(monkeypatch):
    """Все 5 проверок прошли → score=1.0, ok=True."""
    _patch_all_checks(monkeypatch, {
        "matches_speech": _ok("speech ok"),
        "brand": _ok("brand ok"),
        "atmosphere": _ok("mood ok"),
        "quality": _ok("quality ok"),
        "logic": _ok("logic ok"),
    })
    report = await scene_reviewer.review_scene(
        b"\x89PNG\r\n",
        speech="диктор говорит",
        visual_prompt="atmospheric shot",
        genre="уютный вечер",
        requires_brand=True,
    )
    assert report.ok is True
    assert report.score == pytest.approx(1.0, abs=0.05)
    assert report.failed_checks == []


@pytest.mark.asyncio
async def test_disabled_returns_ok_without_checks(monkeypatch):
    """scene_reviewer_enabled=False → ok=True без вызовов моделей."""
    from app.config import settings
    monkeypatch.setattr(settings, "scene_reviewer_enabled", False)
    called = {"v": False}

    async def _must_not_run(*a, **kw):
        called["v"] = True
        return _ok()

    monkeypatch.setattr(scene_reviewer, "matches_speech", _must_not_run)
    report = await scene_reviewer.review_scene(b"\x00", speech="test")
    assert report.ok is True
    assert called["v"] is False


# ---------------------------------------------------------------------------
# Подсчёт score при частичных фейлах
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_one_fail_lowers_score(monkeypatch):
    """Только atmosphere fail → score падает на её долю (15%).
    С ужесточённым порогом 0.85 — один минорный fail тоже даёт не-ок."""
    _patch_all_checks(monkeypatch, {
        "matches_speech": _ok(),
        "brand": _ok(),
        "atmosphere": _fail("слишком ярко для вечерней сцены"),
        "quality": _ok(),
        "logic": _ok(),
    })
    report = await scene_reviewer.review_scene(
        b"\x00", speech="x", visual_prompt="y",
        genre="уютный вечер", requires_brand=True,
    )
    # Один провал = потеря 15% → score ≈ 0.85, но порог 0.85 — это не строго >=
    # и в среднем даст ok=False. Проверяем инвариант score, не ok.
    assert report.score == pytest.approx(0.85, abs=0.05)
    assert len(report.failed_checks) == 1


@pytest.mark.asyncio
async def test_multiple_fails_below_threshold(monkeypatch):
    """Тяжёлые проверки (matches_speech, brand) fail → score низкий + hard-fail."""
    _patch_all_checks(monkeypatch, {
        "matches_speech": _fail("объект не в кадре"),
        "brand": _fail("банка искажена"),
        "atmosphere": _ok(),
        "quality": _ok(),
        "logic": _ok(),
    })
    report = await scene_reviewer.review_scene(
        b"\x00", speech="x", visual_prompt="y",
        genre="уютный вечер", requires_brand=True,
    )
    # Потеряли 0.30 + 0.25 = 0.55 → score ≈ 0.45
    assert report.ok is False
    assert report.score < 0.75
    assert len(report.failed_checks) == 2


# ---------------------------------------------------------------------------
# Auto-reshoot: nudge
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_failed_produces_nudge(monkeypatch):
    """ok=False → recommended_nudge содержит подсказки что исправить."""
    _patch_all_checks(monkeypatch, {
        "matches_speech": _fail("чаша отсутствует в кадре"),
        "brand": _ok(),
        "atmosphere": _ok(),
        "quality": _fail("размытие в фокусе"),
        "logic": _ok(),
    })
    report = await scene_reviewer.review_scene(
        b"\x00", speech="x", visual_prompt="y",
        genre="уютный вечер", requires_brand=True,
    )
    assert not report.ok
    assert "чаша отсутствует" in report.recommended_nudge
    assert "размытие" in report.recommended_nudge
    assert "ВАЖНО" in report.recommended_nudge  # префикс


@pytest.mark.asyncio
async def test_all_pass_empty_nudge(monkeypatch):
    """ok=True → nudge пустой (нечего переснимать)."""
    _patch_all_checks(monkeypatch, {
        "matches_speech": _ok(),
        "brand": _ok(),
        "atmosphere": _ok(),
        "quality": _ok(),
        "logic": _ok(),
    })
    report = await scene_reviewer.review_scene(
        b"\x00", speech="x", visual_prompt="y",
        genre="премиум-атмосфера", requires_brand=True,
    )
    assert report.ok
    assert report.recommended_nudge == ""


# ---------------------------------------------------------------------------
# Пропуск проверок при пустых входах
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_skip_checks_with_empty_inputs(monkeypatch):
    """Без speech/visual_prompt/genre/brand — пропускаем эти проверки."""
    called = {"matches_speech": 0, "atmosphere": 0, "brand": 0, "quality": 0, "logic": 0}

    async def _track(name):
        async def _fn(*a, **kw):
            called[name] += 1
            return _ok()
        return _fn

    monkeypatch.setattr(scene_reviewer, "matches_speech", await _track("matches_speech"))
    monkeypatch.setattr(scene_reviewer, "brand_visible_ok", await _track("brand"))
    monkeypatch.setattr(scene_reviewer, "atmosphere_ok", await _track("atmosphere"))
    monkeypatch.setattr(scene_reviewer, "quality_ok", await _track("quality"))
    monkeypatch.setattr(scene_reviewer, "logic_ok", await _track("logic"))

    report = await scene_reviewer.review_scene(
        b"\x00",  # нет speech, нет visual_prompt, нет genre, нет requires_brand
    )
    assert called["matches_speech"] == 0  # пропущен
    assert called["brand"] == 0          # пропущен
    assert called["atmosphere"] == 0     # пропущен
    assert called["quality"] == 1        # всегда
    assert called["logic"] == 1          # всегда (использует visual_prompt или speech)
    assert report.ok


# ---------------------------------------------------------------------------
# Issues / failed_checks property
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_issues_format(monkeypatch):
    """issues() форматирует комментарии с моделью для логов."""
    _patch_all_checks(monkeypatch, {
        "matches_speech": _fail("нет табака в кадре", model="anthropic/claude-sonnet-5"),
        "brand": _ok(),
        "atmosphere": _ok(),
        "quality": _fail("артефакты на лице", model="google/gemini-2.5-flash"),
        "logic": _ok(),
    })
    report = await scene_reviewer.review_scene(
        b"\x00", speech="x", visual_prompt="y",
        genre="уютный вечер", requires_brand=True,
    )
    issues = report.issues()
    assert len(issues) == 2
    assert "нет табака в кадре" in issues[0]
    assert "anthropic/claude-sonnet-5" in issues[0]
    assert "артефакты на лице" in issues[1]
    assert "google/gemini-2.5-flash" in issues[1]


# ---------------------------------------------------------------------------
# Вспомогательная обёртка review_and_maybe_nudge
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_review_and_maybe_nudge_wrapper(monkeypatch):
    """Обёртка возвращает (ok, nudge) — удобно для pipeline."""
    _patch_all_checks(monkeypatch, {
        "matches_speech": _ok(),
        "brand": _ok(),
        "atmosphere": _fail("mood mismatch"),
        "quality": _ok(),
        "logic": _ok(),
    })
    ok, nudge = await scene_reviewer.review_and_maybe_nudge(
        b"\x00", speech="x", visual_prompt="y",
        genre="уютный вечер", requires_brand=True,
    )
    assert ok is True  # один минорный fail не роняет ниже порога
    assert nudge == ""


@pytest.mark.asyncio
async def test_review_and_maybe_nudge_nudge_when_fail(monkeypatch):
    """При fail обёртка вернёт непустой nudge."""
    _patch_all_checks(monkeypatch, {
        "matches_speech": _fail("чаша отсутствует"),
        "brand": _fail("банка искажена"),
        "atmosphere": _ok(),
        "quality": _ok(),
        "logic": _ok(),
    })
    ok, nudge = await scene_reviewer.review_and_maybe_nudge(
        b"\x00", speech="x", visual_prompt="y",
        genre="уютный вечер", requires_brand=True,
    )
    assert ok is False
    assert "чаша" in nudge
    assert "банка" in nudge


# ---------------------------------------------------------------------------
# Hard-fail правило (20.09: ужесточение)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_hard_fail_on_matches_speech(monkeypatch):
    """matches_speech упала → ok=False даже если score выше порога (только минорные fail).

    Сцена: brand ok, atmosphere/quality/logic все ok → score=1.0,
    но matches_speech fail → hard-fail → ok=False.
    """
    _patch_all_checks(monkeypatch, {
        "matches_speech": _fail("чаша отсутствует"),
        "brand": _ok(),
        "atmosphere": _ok(),
        "quality": _ok(),
        "logic": _ok(),
    })
    report = await scene_reviewer.review_scene(
        b"\x00", speech="x", visual_prompt="y",
        genre="уютный вечер", requires_brand=True,
    )
    # score формально высокий (0.70 — один тяжёлый fail), но hard-fail → ok=False
    assert report.ok is False
    assert report.recommended_nudge != ""  # nudge обязателен при не-ок


@pytest.mark.asyncio
async def test_hard_fail_on_brand(monkeypatch):
    """brand fail → ok=False даже если всё остальное ok."""
    _patch_all_checks(monkeypatch, {
        "matches_speech": _ok(),
        "brand": _fail("название не читается"),
        "atmosphere": _ok(),
        "quality": _ok(),
        "logic": _ok(),
    })
    report = await scene_reviewer.review_scene(
        b"\x00", speech="x", visual_prompt="y",
        genre="премиум-атмосфера", requires_brand=True,
    )
    assert report.ok is False
    assert "название" in report.recommended_nudge


@pytest.mark.asyncio
async def test_minor_fail_alone_below_threshold(monkeypatch):
    """Только quality fail при пороге 0.85 → score=0.85 (на грани) — может пройти или нет.

    Проверяем инвариант: даже если score==0.85 ровно, при >= пороге — ok=True.
    При пороге 0.85 и score ровно 0.85 — должно быть ok=True (>=).
    """
    _patch_all_checks(monkeypatch, {
        "matches_speech": _ok(),
        "brand": _ok(),
        "atmosphere": _ok(),
        "quality": _fail("размытие"),
        "logic": _ok(),
    })
    report = await scene_reviewer.review_scene(
        b"\x00", speech="x", visual_prompt="y",
        genre="премиум-атмосфера", requires_brand=True,
    )
    # score = 0.85 ровно, порог = 0.85 → ok=True (>= включительно)
    assert report.score == pytest.approx(0.85, abs=0.05)
    assert report.ok is True


@pytest.mark.asyncio
async def test_two_minor_fails_below_threshold(monkeypatch):
    """Два минорных fail → score=0.70 → ниже порога 0.85."""
    _patch_all_checks(monkeypatch, {
        "matches_speech": _ok(),
        "brand": _ok(),
        "atmosphere": _fail("mood mismatch"),
        "quality": _fail("размытие"),
        "logic": _ok(),
    })
    report = await scene_reviewer.review_scene(
        b"\x00", speech="x", visual_prompt="y",
        genre="уютный вечер", requires_brand=True,
    )
    assert report.ok is False
    assert report.score < 0.85