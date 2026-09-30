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
    """Подменяет все проверки visual_qc на заранее заданные CheckResult.

    results: dict с ключами matches_speech/brand/atmosphere/jar_authentic/
    numbers/quality/logic.

    `jar_authentic` и `numbers` (28.09) мокаются как прошедшие, даже если тест
    их не упомянул. Обе уходят в сеть, а `jar_authentic` ещё и стоит в
    `scene_reviewer_hard_fail`: незамоканная, она падает на разборе фейковых
    байтов кадра и валит тест не на том, что тот проверяет.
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
    monkeypatch.setattr(
        scene_reviewer, "jar_authentic_ok",
        _make_async(results.get("jar_authentic") or _ok("jar ok")),
    )
    monkeypatch.setattr(
        scene_reviewer, "numbers_shown_ok",
        _make_async(results.get("numbers") or _ok("numbers ok")),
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
    """Все проверки прошли → score=1.0, ok=True."""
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
async def test_one_fail_lowers_score_below_threshold(monkeypatch):
    """Только atmosphere fail → score=0.89 < порога 1.0 → ok=False.

    20.09 v3: при пороге 1.0 один любой fail = reshoot. Раньше (0.85)
    этот случай проходил на грани — теперь ужесточено.

    28.09: вес atmosphere 0.15 → 0.10, а сумма весов присутствующих проверок
    0.88 (без `numbers` — в речи нет чисел), поэтому потеря 0.10/0.88 = 0.11.
    """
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
    assert report.score == pytest.approx(0.89, abs=0.02)
    assert report.ok is False  # 0.89 < 1.0
    assert len(report.failed_checks) == 1
    assert report.recommended_nudge != ""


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
    # Потеряли (0.24 + 0.18) / 0.88 = 0.48 → score ≈ 0.52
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
    called = {
        "matches_speech": 0, "atmosphere": 0, "brand": 0, "quality": 0,
        "logic": 0, "jar_authentic": 0, "numbers": 0,
    }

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
    monkeypatch.setattr(scene_reviewer, "jar_authentic_ok", await _track("jar_authentic"))
    monkeypatch.setattr(scene_reviewer, "numbers_shown_ok", await _track("numbers"))

    report = await scene_reviewer.review_scene(
        b"\x00",  # нет speech, нет visual_prompt, нет genre, нет requires_brand
    )
    assert called["matches_speech"] == 0  # пропущен
    assert called["brand"] == 0          # пропущен
    assert called["atmosphere"] == 0     # пропущен
    assert called["quality"] == 1        # всегда
    assert called["logic"] == 1          # всегда (использует visual_prompt или speech)
    assert called["jar_authentic"] == 1  # всегда: спрашивает «если банка есть, наша ли»
    assert called["numbers"] == 0        # пропущен: в речи нет чисел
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
    """Обёртка возвращает (ok, nudge) — удобно для pipeline.

    20.09 v3: при пороге 1.0 один минорный fail → ok=False, nudge заполнен.
    """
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
    assert ok is False
    assert "mood mismatch" in nudge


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
    """Только quality fail → score=0.89, порог 1.0 → ok=False.

    20.09 v3: порог 1.0 ловит любой одиночный fail.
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
    assert report.score == pytest.approx(0.89, abs=0.02)
    assert report.ok is False  # 0.89 < 1.0


@pytest.mark.asyncio
async def test_two_minor_fails_below_threshold(monkeypatch):
    """Два минорных fail → score ≈ 0.77 → ниже порога 1.0."""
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


# ---------------------------------------------------------------------------
# Best-of-N (20.09 v4)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_review_candidates_returns_all(monkeypatch):
    """review_candidates возвращает отчёт для каждого кандидата."""
    _patch_all_checks(monkeypatch, {
        "matches_speech": _ok(),
        "brand": _ok(),
        "atmosphere": _ok(),
        "quality": _ok(),
        "logic": _ok(),
    })
    candidates = [b"\x00\x01", b"\x00\x02", b"\x00\x03"]
    results = await scene_reviewer.review_candidates(
        candidates, speech="x", visual_prompt="y",
        genre="премиум", requires_brand=True,
    )
    assert len(results) == 3
    for cand, res in zip(candidates, results):
        assert res.still == cand
        assert res.ok


@pytest.mark.asyncio
async def test_review_candidates_empty(monkeypatch):
    """Пустой список → пустой результат."""
    results = await scene_reviewer.review_candidates([])
    assert results == []


def test_select_best_candidate_picks_first_ok():
    """Если есть ok=True — берём первый детерминированно."""
    from app.agents.scene_reviewer import CandidateResult

    cands = [
        CandidateResult(still=b"\x01", report=scene_reviewer.SceneReviewReport(score=0.5)),
        CandidateResult(still=b"\x02", report=scene_reviewer.SceneReviewReport(score=1.0)),
        CandidateResult(still=b"\x03", report=scene_reviewer.SceneReviewReport(score=0.9)),
    ]
    best = scene_reviewer.select_best_candidate(cands)
    assert best.still == b"\x02"  # первый ok, не третий


def test_select_best_candidate_picks_highest_score_when_all_fail():
    """Все fail — берём с максимальным score."""
    from app.agents.scene_reviewer import CandidateResult

    cands = [
        CandidateResult(still=b"\x01", report=scene_reviewer.SceneReviewReport(score=0.3)),
        CandidateResult(still=b"\x02", report=scene_reviewer.SceneReviewReport(score=0.7)),
        CandidateResult(still=b"\x03", report=scene_reviewer.SceneReviewReport(score=0.5)),
    ]
    best = scene_reviewer.select_best_candidate(cands)
    assert best.still == b"\x02"  # максимальный score


def test_select_best_candidate_empty():
    """Пустой список → None."""
    assert scene_reviewer.select_best_candidate([]) is None


@pytest.mark.asyncio
async def test_best_of_n_one_ok_one_fail(monkeypatch):
    """Симуляция Best-of-N: один кандидат ok, другой fail — выбираем ok."""
    # Различаем кандидатов по самому кадру: он первый позиционный аргумент у
    # каждой проверки. По счётчику вызовов было нельзя — review_candidates
    # делает gather по всем кандидатам, и порядок вызовов не гарантирован.
    async def _dispatched(still, *args, **kwargs):
        passed = still == b"\x02"
        return CheckResult(
            passed=passed, comment="ok-2" if passed else "fail-1", model="mock",
        )

    monkeypatch.setattr(scene_reviewer, "matches_speech", _dispatched)
    monkeypatch.setattr(scene_reviewer, "brand_visible_ok", _dispatched)
    monkeypatch.setattr(scene_reviewer, "atmosphere_ok", _dispatched)
    monkeypatch.setattr(scene_reviewer, "jar_authentic_ok", _dispatched)
    monkeypatch.setattr(scene_reviewer, "numbers_shown_ok", _dispatched)
    monkeypatch.setattr(scene_reviewer, "quality_ok", _dispatched)
    monkeypatch.setattr(scene_reviewer, "logic_ok", _dispatched)

    candidates = [b"\x01", b"\x02"]
    results = await scene_reviewer.review_candidates(
        candidates, speech="x", visual_prompt="y",
        genre="премиум", requires_brand=True,
    )
    # candidates[0] — все проверки fail → ok=False
    # candidates[1] — все проверки ok → ok=True
    assert results[0].ok is False
    assert results[1].ok is True
    best = scene_reviewer.select_best_candidate(results)
    assert best.still == b"\x02"
    assert best.ok