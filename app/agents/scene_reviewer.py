"""Scene Reviewer — real-time проверка готовых кадров story-ролика.

Зачем: между «картинка сгенерирована» и «картинка попала в ролик» есть окно,
где можно поймать брак ДО сборки. Если проверка находит проблему — agent
формирует уточнённый промпт и просит pipeline переснять кадр.

Проверяет 5 критериев (20.09.2026):
  · Соответствие сценарию (speech + visual_prompt → объекты в кадре)
  · Бренд В Т О в кадре (если требуется по сцене)
  · Атмосфера / mood (соответствует жанру сцены)
  · Техническое качество (нет артефактов, пересветов, размытия)
  · Пространственная логика (нет «летающих» объектов, нарушений перспективы)

Гибрид моделей:
  · Лёгкие (атмосфера, качество) → Gemini 2.5 Flash (дёшево, быстро)
  · Тяжёлые (соответствие, логика, бренд) → Claude Sonnet 5

Авто-пересъём:
  · Если итоговая оценка ниже порога (default 0.75) — agent формирует
    SceneReviewReport с recommended_nudge (что подкрутить в промпте).
  · Pipeline вызывает scene_reviewer ещё раз после регенерации (max 2 попытки).

Использование:
    report = await review_scene(
        still=still_bytes,
        speech=shot.text,
        visual_prompt=shot.image_prompt,
        genre="премиум-атмосфера",
        requires_brand=True,
    )
    if not report.ok:
        # pipeline переснимает кадр с report.recommended_nudge
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from loguru import logger

from app.agents import llm
from app.config import settings
from app.visual_qc import (
    CheckResult, atmosphere_ok, brand_visible_ok, logic_ok,
    matches_speech, quality_ok,
)


@dataclass
class SceneReviewReport:
    """Итоговая оценка одной сцены после всех проверок."""
    # Взвешенная оценка 0.0 - 1.0. Порог — settings.scene_reviewer_min_score.
    score: float = 1.0
    # Все проверки (passed + comment).
    checks: list[CheckResult] = field(default_factory=list)
    # Сколько попыток уже сделано (1 = первая генерация).
    attempts: int = 1
    # Что подкрутить в промпте при пересъёмке (если ok=False).
    recommended_nudge: str = ""

    @property
    def ok(self) -> bool:
        return self.score >= settings.scene_reviewer_min_score

    @property
    def failed_checks(self) -> list[CheckResult]:
        return [c for c in self.checks if not c.passed]

    def issues(self) -> list[str]:
        return [f"{c.comment or 'fail'} [{c.model}]" for c in self.failed_checks]


# Веса проверок. Соответствие сценарию — самое важное (если объект не в кадре,
# всё остальное не имеет смысла). Бренд — важное (если требуется). Логика —
# среднее (один странный объект можно простить). Атмосфера и качество —
# мягкие штрафы.
_WEIGHTS = {
    "matches_speech": 0.30,
    "brand": 0.25,
    "atmosphere": 0.15,
    "quality": 0.15,
    "logic": 0.15,
}

# Порядок добавления проверок в checks[] внутри review_scene(). Нужен для
# hard-fail правила: по индексу понимаем, какая именно проверка упала.
_CHECK_ORDER = ("matches_speech", "brand", "atmosphere", "quality", "logic")


def _check_name_by_index(i: int) -> str:
    """По индексу в checks[] возвращает машинное имя проверки."""
    return _CHECK_ORDER[i] if i < len(_CHECK_ORDER) else ""


def _score(checks: list[CheckResult]) -> float:
    """Считаем взвешенный score по checks.

    Каждая проверка либо passed=True (1.0), либо False (0.0). Веса — фиксированные.
    Если какая-то проверка пропущена (нет speech/genre/brand_required) — её вес
    распределяется пропорционально между оставшимися.
    """
    if not checks:
        return 1.0
    # Маппинг по порядку вызова в review_scene().
    keys = list(_WEIGHTS.keys())
    weights = list(_WEIGHTS.values())
    # Если проверок меньше чем ключей — нормализуем веса к оставшимся.
    if len(checks) < len(weights):
        weights = weights[: len(checks)]
        s = sum(weights) or 1.0
        weights = [w / s for w in weights]
    total = 0.0
    for k, w, c in zip(keys, weights, checks):
        # Пустые CheckResult (passed=True с пустым комментом из-за пропуска) —
        # не штрафуем.
        if c.passed or not c.comment:
            total += w
        # Иначе — 0.
    return min(1.0, max(0.0, total))


async def review_scene(
    still: bytes,
    *,
    speech: str = "",
    visual_prompt: str = "",
    genre: str = "",
    requires_brand: bool = False,
    brand_name: str = "В Т О",
    attempts: int = 1,
) -> SceneReviewReport:
    """Прогоняет все проверки, возвращает SceneReviewReport.

    Если scene_reviewer_enabled=False — возвращает ok=True без проверок
    (для rollback).
    """
    if not settings.scene_reviewer_enabled:
        return SceneReviewReport(score=1.0, attempts=attempts)

    smart = settings.scene_reviewer_smart_model
    fast = settings.scene_reviewer_flash_model

    checks: list[CheckResult] = []

    # 1. Соответствие сценарию (Sonnet 5 — сложная задача)
    if speech or visual_prompt:
        r = await matches_speech(still, speech, visual_prompt, model=smart)
        checks.append(r)
        logger.info("scene_reviewer.matches_speech: passed={} ({})", r.passed, r.comment)

    # 2. Бренд (Sonnet 5 — нужна аккуратность с искажениями)
    if requires_brand:
        r = await brand_visible_ok(still, brand_name=brand_name, model=smart)
        checks.append(r)
        logger.info("scene_reviewer.brand: passed={} ({})", r.passed, r.comment)

    # 3. Атмосфера (Flash — лёгкая классификация)
    if genre:
        r = await atmosphere_ok(still, genre, model=fast)
        checks.append(r)
        logger.info("scene_reviewer.atmosphere: passed={} ({})", r.passed, r.comment)

    # 4. Техническое качество (Flash)
    r = await quality_ok(still, model=fast)
    checks.append(r)
    logger.info("scene_reviewer.quality: passed={} ({})", r.passed, r.comment)

    # 5. Пространственная логика (Sonnet 5 — нужна spatial reasoning)
    r = await logic_ok(still, visual_prompt or speech, model=smart)
    checks.append(r)
    logger.info("scene_reviewer.logic: passed={} ({})", r.passed, r.comment)

    score = _score(checks)
    failed = [c for c in checks if not c.passed]
    # Hard-fail правило (20.09): если хоть одна критичная проверка упала —
    # кадр автоматически не проходит, даже если общий score в норме.
    # Лучше переснять и потратить кредиты, чем пустить брак в ролик.
    hard_fail_names = set(settings.scene_reviewer_hard_fail)
    hard_failed = [
        c for i, c in enumerate(checks)
        if _check_name_by_index(i) in hard_fail_names and not c.passed
    ]
    meets_score = score >= settings.scene_reviewer_min_score
    is_ok = meets_score and not hard_failed

    # nudge генерируем только если кадр не прошёл — иначе переснимать нечего
    # и pipeline не должен получить «ложный» хвост.
    nudge = (
        _build_nudge(failed, speech=speech, visual_prompt=visual_prompt)
        if not is_ok else ""
    )

    report = SceneReviewReport(
        score=score, checks=checks, attempts=attempts, recommended_nudge=nudge,
    )
    if hard_failed:
        logger.warning(
            "scene_reviewer: hard-fail сработал ({}) — кадр брак независимо от score",
            [c.comment for c in hard_failed],
        )
    logger.info(
        "scene_reviewer: score={:.2f} (порог={:.2f}), ok={}, issues={}",
        score, settings.scene_reviewer_min_score, report.ok, report.issues(),
    )
    return report


def _build_nudge(failed: list[CheckResult], *, speech: str, visual_prompt: str) -> str:
    """Собираем хвост для промпта, который подскажет модели что исправить."""
    parts: list[str] = []
    for c in failed:
        cmt = (c.comment or "").strip().rstrip(".")
        if not cmt:
            continue
        parts.append(f"— {cmt}")
    if not parts:
        return ""
    header = "ВАЖНО: предыдущий кадр не прошёл проверку. Исправь:"
    return f"\n{header}\n" + "\n".join(parts)


# === Хелперы для pipeline ====================================================

async def review_and_maybe_nudge(
    still: bytes,
    *,
    speech: str = "",
    visual_prompt: str = "",
    genre: str = "",
    requires_brand: bool = False,
    attempts: int = 1,
) -> tuple[bool, str]:
    """Удобная обёртка для pipeline: вернёт (ok, nudge).

    ok=True — кадр ок, можно использовать.
    ok=False — нужно переснять. nudge — что добавить в промпт.
    """
    report = await review_scene(
        still,
        speech=speech,
        visual_prompt=visual_prompt,
        genre=genre,
        requires_brand=requires_brand,
        attempts=attempts,
    )
    return report.ok, report.recommended_nudge


# === Best-of-N (20.09 v4) ====================================================

@dataclass
class CandidateResult:
    """Результат review одного кандидата из N параллельных генераций."""
    still: bytes
    report: SceneReviewReport

    @property
    def score(self) -> float:
        return self.report.score

    @property
    def ok(self) -> bool:
        return self.report.ok


async def review_candidates(
    candidates: list[bytes],
    *,
    speech: str = "",
    visual_prompt: str = "",
    genre: str = "",
    requires_brand: bool = False,
    attempts: int = 1,
) -> list[CandidateResult]:
    """Параллельно прогоняет scene_reviewer по каждому кандидату.

    Возвращает список CandidateResult в том же порядке, что и candidates.
    Pipeline сам выбирает лучший (или первый ok) через select_best_candidate.
    """
    if not candidates:
        return []

    # Прогоняем все проверки параллельно — экономит время, VLM-запросы
    # независимы.
    reports = await asyncio.gather(*[
        review_scene(
            cand,
            speech=speech,
            visual_prompt=visual_prompt,
            genre=genre,
            requires_brand=requires_brand,
            attempts=attempts,
        )
        for cand in candidates
    ])
    return [
        CandidateResult(still=cand, report=rep)
        for cand, rep in zip(candidates, reports)
    ]


def select_best_candidate(
    candidates: list[CandidateResult],
) -> CandidateResult | None:
    """Выбирает лучший кандидат из results.

    Логика:
      1. Если есть хоть один ok=True — берём первый из них (детерминированно,
         чтобы не было «прыгающего» выбора между запусками).
      2. Если все провалились — берём тот, у которого максимальный score
         (наименее плохой).
      3. Если candidates пуст — None.
    """
    if not candidates:
        return None
    ok_ones = [c for c in candidates if c.ok]
    if ok_ones:
        return ok_ones[0]
    return max(candidates, key=lambda c: c.score)