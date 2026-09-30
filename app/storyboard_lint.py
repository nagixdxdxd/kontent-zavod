"""Линтер раскадровки — проверка JSON-сцен ДО генерации кадров.

Зачем: даже при правильных промптах (слой 1 в `illustrator.md`) LLM-агент
`storyboard` может выдать раскадровку с проблемами, которые слой 1 не
поймает — не потому что промпт плохой, а потому что LLM забыл правило или
срезал детали. Этот линтер ловит структурные нарушения ДО того, как сжечь
кредиты на генерацию кадров и анимации.

Что ловит:
  · обязательные поля каждой сцены (idx, type, speech, visual_prompt,
    duration_sec, speaker, role_label, location);
  · duration_sec реалистичен относительно длины реплики (~0.35 с/слово +1.5 с
    запас на дыхание);
  · location соответствует speaker (тренер → trainer_studio);
  · в visual_prompt нет запрещённых крупных планов лиц (face close-up и т.п.);
  · каждая цифра в speech продублирована в отдельной сцене-титре;
  · не больше 8 сцен на ролик;
  · общая длительность ролика в допустимых пределах.

Errors блокируют генерацию, warnings — логируются, но не блокируют.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable

# Запрещённые слова для visual_prompt — крупный план лица. Это конкретно то,
# на что жаловался Alexey 16.09: «не показывать лица крупным планом».
_FORBIDDEN_FACE_TERMS = (
    "close-up", "closeup", "close up",
    "extreme close", "tight shot",
    "face close",
)

# Минимальная длительность сцены: даже короткий «Хм.» должен длиться ≥3 с.
_MIN_DURATION_SEC = 3.0
# Потолок одной сцены — аппаратный лимит анимации. Из storyboard.md.
_MAX_DURATION_SEC = 25.0
# Максимум сцен на ролик — потолок ANIMATED-формата, он же значение по
# умолчанию. У story-формата свой потолок (`settings.story_max_shots`), и он
# выше: 30.09 темп подняли до плана на каждые пять секунд речи, сценарист стал
# писать по двадцать с лишним планов на минуту, и общий потолок в восемь начал
# рубить исправные раскадровки. Поэтому значение приходит параметром, а не
# берётся из константы всеми подряд.
_MAX_SCENES = 8
# Базовая формула длительности (из storyboard.md): ~0.35 с/слово +1.5 с запас.
_SEC_PER_WORD = 0.35
_SEC_PADDING = 1.5
# Допустимая длительность ролика в секундах.
_MIN_TOTAL_SEC = 30.0
_MAX_TOTAL_SEC = 360.0

_NUMERIC_RE = re.compile(r"\b\d[\d ]*[,.]?\d*\b")
_TYPE_TITRE = "titre"
_TYPE_AVATAR = "avatar"


# ---- Нормализация формата ----------------------------------------------------
# Поддерживаем оба формата раскадровки:
#   · Диалог (storyboard.py) — поля: speech, visual_prompt, duration_sec,
#     speaker, role_label, location, type, idx. Это «большой» формат.
#   · Story (agents/story.py → Shot) — поля: idx, text, image, motion, product.
#     duration фиксированная (5/10 с из настроек), нет speaker/location.
# Для проверок мы маппим Shot → диалоговый формат внутри lint, чтобы не
# дублировать правила.


def _normalize(scene: dict) -> dict:
    """Shot → диалоговый формат. Если уже диалоговый — возвращает как есть."""
    if "speech" in scene and "visual_prompt" in scene:
        return scene  # уже диалоговый
    if "text" in scene and "image" in scene:
        return {
            "idx": scene.get("idx", 0),
            "type": "avatar",
            "speech": scene.get("text", ""),
            "visual_prompt": scene.get("image", ""),
            "duration_sec": scene.get("duration_sec"),
            "speaker": "narrator",   # story — это всегда narrator
            "role_label": "Закадровый голос",
            "location": "story",
            "motion": scene.get("motion", ""),
            "product": scene.get("product", False),
        }
    return scene  # неизвестный формат — пусть правила ругаются на required fields


@dataclass(frozen=True)
class Issue:
    code: str
    severity: str          # "error" | "warning"
    message: str
    scene_idx: int | None  # None = общая проверка всего ролика
    span: tuple[int, int] | None = None


@dataclass
class Report:
    scenes: list[dict]
    issues: list[Issue] = field(default_factory=list)

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "warning"]

    @property
    def ok(self) -> bool:
        return not self.errors

    def issues_for(self, scene_idx: int) -> list[Issue]:
        return [i for i in self.issues if i.scene_idx == scene_idx]

    def human(self) -> str:
        if self.ok and not self.warnings:
            return "✓ раскадровка чистая"
        head = "ошибки:" if self.errors else "только предупреждения:"
        lines = [head]
        for issue in self.issues:
            where = f" сцена {issue.scene_idx}" if issue.scene_idx is not None else ""
            mark = "✗" if issue.severity == "error" else "!"
            lines.append(f"  {mark} {issue.code}{where} {issue.message}")
        return "\n".join(lines)


# --- Обязательные поля -------------------------------------------------------

_REQUIRED_FIELDS = (
    "idx", "type", "speech", "visual_prompt",
    "duration_sec", "speaker", "role_label", "location",
)


def _check_required_fields(scene: dict) -> list[Issue]:
    issues: list[Issue] = []
    for field_name in _REQUIRED_FIELDS:
        if field_name not in scene:
            issues.append(Issue(
                code="E001",
                severity="error",
                message=f"нет обязательного поля «{field_name}»",
                scene_idx=scene.get("idx"),
            ))
    return issues


# --- Длительность сцены ------------------------------------------------------

def _check_duration(scene: dict) -> list[Issue]:
    issues: list[Issue] = []
    dur = scene.get("duration_sec")
    speech = scene.get("speech", "")
    idx = scene.get("idx")

    if dur is None:
        return issues  # уже поймано в required
    if not isinstance(dur, (int, float)):
        issues.append(Issue(
            code="E002", severity="error",
            message=f"duration_sec={dur!r} не число",
            scene_idx=idx,
        ))
        return issues

    if dur < _MIN_DURATION_SEC:
        issues.append(Issue(
            code="E002", severity="error",
            message=f"duration_sec={dur} < {_MIN_DURATION_SEC} (нечитаемо)",
            scene_idx=idx,
        ))
    if dur > _MAX_DURATION_SEC:
        issues.append(Issue(
            code="E002", severity="error",
            message=f"duration_sec={dur} > {_MAX_DURATION_SEC} (аппаратный лимит)",
            scene_idx=idx,
        ))

    # Сверим с длиной реплики. Если сцена слишком короткая для реплики — обрыв
    # анимации; если слишком длинная — паузы, скучно.
    if speech:
        word_count = len(speech.split())
        expected = word_count * _SEC_PER_WORD + _SEC_PADDING
        if dur < expected * 0.7:
            issues.append(Issue(
                code="W001", severity="warning",
                message=f"duration_sec={dur} мало для {word_count} слов "
                         f"(рекомендуется ≥{expected:.1f})",
                scene_idx=idx,
            ))
        elif dur > expected * 1.6 + 3:
            issues.append(Issue(
                code="W001", severity="warning",
                message=f"duration_sec={dur} много для {word_count} слов "
                         f"(рекомендуется ≤{expected:.1f})",
                scene_idx=idx,
            ))
    return issues


# --- location ↔ speaker ------------------------------------------------------

def _check_location_matches_speaker(scene: dict) -> list[Issue]:
    issues: list[Issue] = []
    speaker = scene.get("speaker")
    location = scene.get("location")
    idx = scene.get("idx")
    if speaker == "trainer" and location != "trainer_studio":
        issues.append(Issue(
            code="E003", severity="error",
            message=f"тренер-сцена должна быть в trainer_studio, "
                     f"а указан {location!r}",
            scene_idx=idx,
        ))
    if speaker in ("ambassador", "partner") and location == "trainer_studio":
        issues.append(Issue(
            code="E003", severity="error",
            message=f"амбассадор/партнёр не должны быть в trainer_studio",
            scene_idx=idx,
        ))
    return issues


# --- Крупные планы лиц в visual_prompt --------------------------------------

def _check_no_face_closeup(scene: dict) -> list[Issue]:
    issues: list[Issue] = []
    visual = (scene.get("visual_prompt") or "").lower()
    idx = scene.get("idx")
    if not visual:
        return issues
    for term in _FORBIDDEN_FACE_TERMS:
        if term in visual:
            issues.append(Issue(
                code="E004", severity="error",
                message=f"visual_prompt содержит «{term}» — "
                         f"запрет крупного плана лица (Alexey 16.09)",
                scene_idx=idx,
            ))
            break
    return issues


# --- Дублирование цифр -------------------------------------------------------

def _numbers_in(s: str) -> set[str]:
    """'за 626 рублей' → {'626'}; 'шестьсот двадцать шесть' → {} (прописные).

    Прописные числа не ловим — они и так понятны на слух, без визуального
    дублирования можно жить. Арабские — главный кейс для дублирования.
    """
    return {m.group(0).replace(" ", "") for m in _NUMERIC_RE.finditer(s or "")}


def _check_numbers_doubled(scenes: list[dict]) -> list[Issue]:
    """Каждая арабская цифра в speech должна появиться в speech хотя бы
    одной сцены-титра (type='titre') с этим числом. Иначе — error.

    Применяется только если в раскадровке есть хотя бы один type='titre'.
    Story-формат титров не имеет — там визуальное дублирование цифр идёт
    через image-промпт (правило 6 промпта illustrator) и проверяется только
    visual_qc'ом после генерации кадра, а не структурным линтером.
    """
    issues: list[Issue] = []
    has_titre = any(s.get("type") == _TYPE_TITRE for s in scenes)
    if not has_titre:
        return issues  # не диалоговый формат — пропускаем

    titles_numbers: set[str] = set()
    speech_numbers: set[tuple[int, str]] = set()  # (idx, number)
    for scene in scenes:
        if scene.get("type") == _TYPE_TITRE:
            titles_numbers |= _numbers_in(scene.get("speech", ""))
        else:
            for n in _numbers_in(scene.get("speech", "")):
                speech_numbers.add((scene.get("idx"), n))

    for idx, number in sorted(speech_numbers):
        if number not in titles_numbers:
            issues.append(Issue(
                code="E005", severity="error",
                message=f"число «{number}» в speech не продублировано в сцене-титре "
                         f"(правило 6 промпта illustrator)",
                scene_idx=idx,
            ))
    return issues


# --- Сравнения в text: должны иметь визуальный дублёр в image ---------------

# Триггеры в русском тексте, которые обещают визуальное сравнение. Если
# заказчик слышит «втрое меньше», «дешевле за», «против обычного» — в кадре
# должны быть оба объекта рядом, иначе утверждение голословно. Заказчик 21.09
# после v13: «логика не видно... пусть покажет демонстрация».
_COMPARISON_TRIGGERS = re.compile(
    r"\b("
    r"втро[её]|вчетверо|впятеро|вшестеро|в-?раз(?:ы)?|"
    r"меньше|больше|дешевле|дороже|"
    r"против|vs\.?|versus|"
    r"по сравнению|в сравнении|сравним|"
    r"рядом с|бок о бок|"
    r"с одного|с одной.*с другой"
    r")\b",
    re.IGNORECASE,
)
# Маркеры того, что визуал действительно показывает ОБЪЕКТА. Два объекта
# в одном кадре на английском — это параллельная композиция.
_PAIR_MARKERS = re.compile(
    r"\b("
    r"pair|two|both|side[\s-]?by[\s-]?side|"
    r"compare|comparison|versus|vs\.?|"
    r"between|parallel|adjacent|alongside|next to each other|"
    r"left.*right|right.*left"
    r")\b",
    re.IGNORECASE,
)


def _check_comparison_visualized(scenes: list[dict]) -> list[Issue]:
    """Если в speech/text есть сравнение — в визуале должна быть пара объектов.

    Severity=warning (не error): правило ввели 21.09 после фидбэка заказчика
    «нет логики видео — не показано сравнение». Пока это мягкий сигнал
    сценаристу — раньше срабатывания нет, теперь видно в отчёте.
    """
    issues: list[Issue] = []
    for scene in scenes:
        text = (scene.get("speech") or scene.get("text") or "").strip()
        if not text or not _COMPARISON_TRIGGERS.search(text):
            continue
        visual = (scene.get("visual_prompt") or scene.get("image") or "").strip()
        if not visual:
            issues.append(Issue(
                code="W004", severity="warning",
                message=f"в реплике сравнение, но visual_prompt пустой — "
                         f"зрителю не показано «что с чем сравнивается»: «{text[:60]}»",
                scene_idx=scene.get("idx"),
            ))
            continue
        if not _PAIR_MARKERS.search(visual):
            issues.append(Issue(
                code="W004", severity="warning",
                message=f"в реплике сравнение («{text[:60]}»), но в "
                         f"visual_prompt нет двух объектов рядом — нужно "
                         f"показать оба (весы/две стопки/два ценника и т.п.)",
                scene_idx=scene.get("idx"),
            ))
    return issues


# --- Количество сцен ---------------------------------------------------------

def _check_scene_count(scenes: list[dict], max_scenes: int = _MAX_SCENES) -> list[Issue]:
    issues: list[Issue] = []
    n = len(scenes)
    if n > max_scenes:
        issues.append(Issue(
            code="E006", severity="error",
            message=f"сцен {n} > {max_scenes}",
            scene_idx=None,
        ))
    return issues


# --- Длительность ролика -----------------------------------------------------

def _check_total_duration(scenes: list[dict]) -> list[Issue]:
    issues: list[Issue] = []
    total = sum(float(s.get("duration_sec") or 0) for s in scenes)
    if total < _MIN_TOTAL_SEC:
        issues.append(Issue(
            code="W002", severity="warning",
            message=f"ролик {total:.1f}с < {_MIN_TOTAL_SEC}с — слишком короткий",
            scene_idx=None,
        ))
    if total > _MAX_TOTAL_SEC:
        issues.append(Issue(
            code="E007", severity="error",
            message=f"ролик {total:.1f}с > {_MAX_TOTAL_SEC}с — слишком длинный",
            scene_idx=None,
        ))
    return issues


# --- motion для story-формата ------------------------------------------------
# В story-формате `motion` обязателен и не должен быть пустым, иначе кадр
# «застынет». Это специфика Shot из agents/story.py — у диалоговых сцен
# motion нет.


def _check_motion(scene: dict) -> list[Issue]:
    issues: list[Issue] = []
    motion = scene.get("motion")
    if motion is None:
        return issues  # не story-формат
    idx = scene.get("idx")
    if not motion.strip():
        issues.append(Issue(
            code="E008", severity="warning",
            message="motion пустой — кадр будет статичным",
            scene_idx=idx,
        ))
    elif len(motion) < 20:
        issues.append(Issue(
            code="W003", severity="warning",
            message=f"motion слишком короткий ({len(motion)} символов) — "
                     f"модель оживления плохо отработает",
            scene_idx=idx,
        ))
    return issues


# --- Точка входа -------------------------------------------------------------

_CHECKS_PER_SCENE = (
    _check_required_fields,
    _check_duration,
    _check_location_matches_speaker,
    _check_no_face_closeup,
    _check_motion,
)

_CHECKS_GLOBAL = (
    _check_numbers_doubled,
    _check_scene_count,
    _check_total_duration,
    _check_comparison_visualized,
)


def lint(scenes: Iterable[dict], *, max_scenes: int = _MAX_SCENES) -> Report:
    """Полная проверка раскадровки. Без сетевых вызовов и LLM.

    Поддерживает два формата:
      · Диалоговый storyboard (speech, visual_prompt, duration_sec, speaker,
        role_label, location, type, idx).
      · Story-формат (text, image, motion, product, idx) — нормализуется
        внутри, правила применяются те же.
    """
    if not isinstance(scenes, (list, tuple)):
        raise TypeError(f"lint ждёт list[dict], получил {type(scenes).__name__}")
    scenes = list(scenes)
    report = Report(scenes=scenes)
    for raw in scenes:
        scene = _normalize(raw)
        for rule in _CHECKS_PER_SCENE:
            try:
                report.issues.extend(rule(scene))
            except Exception as exc:  # noqa: BLE001
                report.issues.append(Issue(
                    code="E000", severity="error",
                    message=f"правило {rule.__name__} упало: {exc}",
                    scene_idx=scene.get("idx"),
                ))
    # Для глобальных правил тоже нормализуем — но они работают по `speech` и
    # `idx`, которые есть в обоих форматах.
    normalized = [_normalize(s) for s in scenes]
    for rule in _CHECKS_GLOBAL:
        try:
            report.issues.extend(
                rule(normalized, max_scenes) if rule is _check_scene_count
                else rule(normalized))
        except Exception as exc:  # noqa: BLE001
            report.issues.append(Issue(
                code="E000", severity="error",
                message=f"правило {rule.__name__} упало: {exc}",
                scene_idx=None,
            ))
    return report
