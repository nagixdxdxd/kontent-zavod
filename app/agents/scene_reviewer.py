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
    BRAND_ON_PACK, CheckResult, atmosphere_ok, brand_visible_ok, jar_authentic_ok, logic_ok,
    matches_speech, numbers_shown_ok, quality_ok,
)


class FrameNotClean(RuntimeError):
    """Кадр не прошёл проверки за отведённые попытки — в strict-режиме.

    Отдельное исключение, а не общий RuntimeError: вызывающий должен отличать
    «кадр не вышел» от «упал API генерации» и решать сам — дать ещё попыток,
    поправить визуальный промпт или позвать человека.
    """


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

    @property
    def errored_only(self) -> bool:
        """Кадр не прошёл ТОЛЬКО потому, что проверки не отработали.

        Разница важна для пересъёма: если к кадру есть настоящие замечания —
        картинку надо генерировать заново. А если все падения это «ответ без
        JSON» или «упала модель», то плохой не кадр, а проверка: перегенерация
        сожжёт кредиты и ничего не изменит, повторять надо саму проверку.
        """
        bad = [c for c in self.checks if not c.passed and (c.comment or c.errored)]
        return bool(bad) and all(c.errored for c in bad)


# Веса проверок. ВАЖНО про их настоящую роль: при
# `scene_reviewer_min_score = 1.0` вердикт по кадру они не решают — любая
# проваленная проверка роняет score ниже порога, и кадр брак независимо от
# веса. Веса работают в другом месте: `select_best_candidate` ранжирует по
# score кандидатов best-of-N, то есть выбирает, какой из бракованных кадров
# переснимать с nudge и какой брать при `visual_strict=False`. Плюс логи.
# Настраивать их как «строгость» бессмысленно — строгость задаёт порог.
#
# Соответствие сценарию — самое важное (если объект не в кадре, всё остальное
# не имеет смысла). Бренд — важное (если требуется). Логика — среднее (один
# странный объект можно простить). Атмосфера и качество — мягкие штрафы.
_WEIGHTS = {
    "matches_speech": 0.24,
    "brand": 0.18,
    # Подлинность банки — требование заказчика 28.09 («точь-в-точь как
    # оригинал») и Alexey 16.09 («не должны искажать названия»). Вес как у
    # бренда: чужой логотип на банке хуже, чем банки в кадре нет вовсе.
    "jar_authentic": 0.18,
    # Дублирование цифр — требование Alexey 16.09. Зритель слышит число, но
    # не успевает схватить, если оно не написано в кадре.
    "numbers": 0.12,
    "atmosphere": 0.10,
    "quality": 0.10,
    "logic": 0.08,
}

# ЗАМЕТКА на будущее: сопоставления «проверка → её место в списке» здесь
# больше нет. Имя ставит вызывающий (`CheckResult.name`), а `_score` берёт вес
# по имени. Прежние `_CHECK_ORDER` и `_check_name_by_index` удалены 28.09: они
# не вызывались и перечисляли пять проверок из семи, то есть врали читателю.


def _numbers_in(speech: str) -> list[str]:
    """Числа из речи, которые должны быть написаны в кадре.

    В сценарии числа стоят словами («двести девяносто девять»), а в кадре
    появляются цифрами — поэтому переводим в значения через уже готовый разбор
    числительных из `voice_qc.numbers`, он для этого и писался.
    """
    from app.voice_qc import numbers
    return [str(n) for n in numbers(speech or "")]


def _score(checks: list[CheckResult]) -> float:
    """Считаем взвешенный score по checks.

    Каждая проверка либо passed=True (1.0), либо False (0.0). Веса — фиксированные.
    Если какая-то проверка пропущена (нет speech/genre/brand_required) — её вес
    распределяется пропорционально между оставшимися.
    """
    if not checks:
        return 1.0
    # Вес берём по ИМЕНИ проверки. По позиции было нельзя: проверки
    # добавляются условно, и при отсутствии первой все веса съезжали на одну.
    present = [c for c in checks if c.name in _WEIGHTS]
    total_weight = sum(_WEIGHTS[c.name] for c in present) or 1.0
    pairs = [(c.name, _WEIGHTS[c.name] / total_weight, c) for c in present]
    total = 0.0
    for k, w, c in pairs:
        # Несостоявшаяся проверка (упала модель, обрезанный ответ) — это НЕ
        # «прошло»: вес не зачисляем. Иначе сбой инфраструктуры повышал бы
        # оценку кадра.
        if c.errored:
            continue
        # Пропущенная проверка приходит как passed=True с пустым комментом —
        # её первое условие и покрывает. А вот провал с пустым комментом вес
        # НЕ получает: раньше `or not c.comment` его прощал, и ответ модели
        # `{"passed": false, "comment": ""}` давал score=1.0. Если такая
        # проверка не в `scene_reviewer_hard_fail` (атмосфера, качество,
        # логика, числа), кадр проходил ворота с проваленной проверкой.
        if c.passed:
            total += w
        # Иначе — 0.
    # Округление обязательно: веса нормализуются делением, и сумма долей
    # чистого кадра выходит 0.9999999999999999. При пороге 1.0 сравнение
    # `score >= min_score` такой кадр отвергает, pipeline переснимает годную
    # картинку и жжёт кредиты, пока не упрётся в лимит попыток.
    return min(1.0, max(0.0, round(total, 6)))


async def review_scene(
    still: bytes,
    *,
    speech: str = "",
    visual_prompt: str = "",
    genre: str = "",
    requires_brand: bool = False,
    # Маркировка на упаковке латинская — см. `visual_qc.BRAND_ON_PACK`.
    # Кириллическое «В Т О» это произношение для закадрового голоса, а не
    # надпись на банке; требовать его в кадре было ошибкой.
    brand_name: str = BRAND_ON_PACK,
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
        r.name = "matches_speech"
        checks.append(r)
        logger.info("scene_reviewer.matches_speech: passed={} ({})", r.passed, r.comment)

    # 2. Бренд (Sonnet 5 — нужна аккуратность с искажениями)
    if requires_brand:
        r = await brand_visible_ok(still, brand_name=brand_name, model=smart)
        r.name = "brand"
        checks.append(r)
        logger.info("scene_reviewer.brand: passed={} ({})", r.passed, r.comment)

    # 3. Атмосфера (Flash — лёгкая классификация)
    if genre:
        r = await atmosphere_ok(still, genre, model=fast)
        r.name = "atmosphere"
        checks.append(r)
        logger.info("scene_reviewer.atmosphere: passed={} ({})", r.passed, r.comment)

    # 4. Техническое качество (Flash)
    # Подлинность банки/чаши. Присутствия НЕ требуем: кадр без банки проходит.
    # Спрашиваем другое — если предмет есть, наш ли он и не искажено ли
    # название. Поэтому вызывается всегда, а не только на продуктовых сценах.
    r = await jar_authentic_ok(still)
    r.name = "jar_authentic"
    checks.append(r)
    logger.info("scene_reviewer.jar_authentic: passed={} ({})", r.passed, r.comment)

    # Числа из речи должны быть продублированы надписью в кадре — но только
    # там, где надписи вообще разрешены. В товарном плане (банка в кадре)
    # `story.md` запрещает реквизит с текстом: модель пишет на табличках
    # по-английски и с ошибками рядом с нашей же этикеткой. Требовать там
    # цифру значило требовать нарушения собственного правила — кадры 2 и 6
    # замеров 28–29.09 падали именно на этом. Решение заказчика 29.09: цифры
    # вне товарных планов, а банку и цифру разводить по разным планам.
    # Со слоем надписей (30.09) числа рисует код поверх картинки, а из
    # промпта требование убрано — спрашивать за него кадр больше нельзя.
    _nums = ([] if requires_brand or settings.story_titles
             else _numbers_in(speech))
    if _nums:
        r = await numbers_shown_ok(still, _nums)
        r.name = "numbers"
        checks.append(r)
        logger.info("scene_reviewer.numbers: passed={} ({})", r.passed, r.comment)

    r = await quality_ok(still, model=fast)
    r.name = "quality"
    checks.append(r)
    logger.info("scene_reviewer.quality: passed={} ({})", r.passed, r.comment)

    # 5. Пространственная логика (Sonnet 5 — нужна spatial reasoning)
    r = await logic_ok(still, visual_prompt or speech, model=smart)
    r.name = "logic"
    checks.append(r)
    logger.info("scene_reviewer.logic: passed={} ({})", r.passed, r.comment)

    score = _score(checks)
    failed = [c for c in checks if not c.passed]
    # Hard-fail правило (20.09): если хоть одна критичная проверка упала —
    # кадр автоматически не проходит, даже если общий score в норме.
    # Лучше переснять и потратить кредиты, чем пустить брак в ролик.
    hard_fail_names = set(settings.scene_reviewer_hard_fail)
    hard_failed = [c for c in checks if c.name in hard_fail_names and not c.passed]
    # Несостоявшиеся проверки блокируют кадр отдельно от score: мы попросту
    # не знаем, годный он или нет, а «не знаем» — не повод пускать в ролик.
    # Это разные вещи в логах: «кадр плохой» требует пересъёма, «проверка не
    # отработала» — починки инфраструктуры, и путать их нельзя.
    errored = [c for c in checks if c.errored]
    meets_score = score >= settings.scene_reviewer_min_score
    is_ok = meets_score and not hard_failed and not errored

    # nudge генерируем только если кадр не прошёл — иначе переснимать нечего
    # и pipeline не должен получить «ложный» хвост.
    # В nudge идут только настоящие замечания по кадру. «Проверка не
    # отработала» модели ничего не говорит — она не умеет починить наш JSON.
    real_issues = [c for c in failed if not c.errored]
    nudge = (
        _build_nudge(real_issues, speech=speech, visual_prompt=visual_prompt)
        if not is_ok and real_issues else ""
    )

    report = SceneReviewReport(
        score=score, checks=checks, attempts=attempts, recommended_nudge=nudge,
    )
    if hard_failed:
        logger.warning(
            "scene_reviewer: hard-fail сработал ({}) — кадр брак независимо от score",
            [c.comment for c in hard_failed],
        )
    if errored:
        logger.error(
            "scene_reviewer: {} из {} проверок НЕ ОТРАБОТАЛИ ({}) — кадр не "
            "пропускаем, но причина в проверке, а не в кадре: смотри модель и "
            "формат ответа",
            len(errored), len(checks), [c.comment[:80] for c in errored],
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