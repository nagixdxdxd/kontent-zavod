"""Проверки storyboard_lint — структурный линтер раскадровки.

Каждый тест от реального брака из приёмки (или соседнего модуля, который
этот брак уже закрыл). Если правило сработает в обратную сторону — тест
пойман, и линтер либо шумит (поправить правило), либо молчит (дополнить).
"""
from __future__ import annotations

import pytest

from app.storyboard_lint import Issue, Report, lint


# --- Базовые правила полей --------------------------------------------------

def test_clean_storyboard_passes() -> None:
    scenes = [
        {
            "idx": 0, "type": "avatar",
            "speech": "Баночка двадцать грамм стоит шестьсот двадцать шесть рублей.",
            "visual_prompt": "wide shot of a premium lounge interior at evening",
            "duration_sec": 12.0,
            "speaker": "ambassador", "role_label": "Амбассадор",
            "location": "premium_lounge",
        },
        # Титр, в котором продублирована цифра из speech
        {
            "idx": 1, "type": "titre",
            "speech": "626 ₽",
            "visual_prompt": "flip chart with handwritten number 626",
            "duration_sec": 4.0,
            "speaker": "ambassador", "role_label": "Амбассадор",
            "location": "premium_lounge",
        },
        {
            "idx": 2, "type": "avatar",
            "speech": "Ну и что?",
            "visual_prompt": "medium shot, lounge background",
            "duration_sec": 4.0,
            "speaker": "partner", "role_label": "Партнёр",
            "location": "premium_lounge",
        },
    ]
    report = lint(scenes)
    assert report.ok, report.human()


def test_e001_missing_field() -> None:
    scenes = [{"idx": 0, "type": "avatar"}]
    report = lint(scenes)
    assert any(i.code == "E001" for i in report.errors)


def test_e002_duration_too_short() -> None:
    scenes = [{
        "idx": 0, "type": "avatar", "speech": "Хм.",
        "visual_prompt": "wide lounge", "duration_sec": 1.0,
        "speaker": "partner", "role_label": "Партнёр", "location": "premium_lounge",
    }]
    report = lint(scenes)
    assert any(i.code == "E002" for i in report.errors)


def test_e002_duration_too_long() -> None:
    scenes = [{
        "idx": 0, "type": "avatar", "speech": "Хм.",
        "visual_prompt": "wide lounge", "duration_sec": 40.0,
        "speaker": "partner", "role_label": "Партнёр", "location": "premium_lounge",
    }]
    report = lint(scenes)
    assert any(i.code == "E002" for i in report.errors)


def test_w001_duration_mismatch() -> None:
    # 30 слов, но 2 секунды — будет обрыв анимации
    scenes = [{
        "idx": 0, "type": "avatar",
        "speech": " ".join(["слово"] * 30),
        "visual_prompt": "wide lounge", "duration_sec": 5.0,
        "speaker": "ambassador", "role_label": "А", "location": "premium_lounge",
    }]
    report = lint(scenes)
    assert any(i.code == "W001" for i in report.warnings)


# --- location ↔ speaker ------------------------------------------------------

def test_e003_trainer_must_be_in_studio() -> None:
    scenes = [{
        "idx": 0, "type": "avatar",
        "speech": "Обратите внимание.", "visual_prompt": "wide lounge",
        "duration_sec": 12.0,
        "speaker": "trainer", "role_label": "Тренер", "location": "premium_lounge",
    }]
    report = lint(scenes)
    assert any(i.code == "E003" for i in report.errors)


def test_e003_ambassador_not_in_studio() -> None:
    scenes = [{
        "idx": 0, "type": "avatar",
        "speech": "Хм.", "visual_prompt": "wide",
        "duration_sec": 4.0,
        "speaker": "ambassador", "role_label": "А", "location": "trainer_studio",
    }]
    report = lint(scenes)
    assert any(i.code == "E003" for i in report.errors)


# --- Крупный план лица -------------------------------------------------------

def test_e004_face_closeup_blocked() -> None:
    scenes = [{
        "idx": 0, "type": "avatar", "speech": "Хм.",
        "visual_prompt": "extreme close-up of face, dramatic lighting",
        "duration_sec": 4.0,
        "speaker": "ambassador", "role_label": "А", "location": "premium_lounge",
    }]
    report = lint(scenes)
    assert any(i.code == "E004" for i in report.errors)


def test_e004_closeup_word_blocked() -> None:
    scenes = [{
        "idx": 0, "type": "avatar", "speech": "Хм.",
        "visual_prompt": "tight shot of the hookah bowl",
        "duration_sec": 4.0,
        "speaker": "ambassador", "role_label": "А", "location": "premium_lounge",
    }]
    report = lint(scenes)
    assert any(i.code == "E004" for i in report.errors)


def test_medium_shot_ok() -> None:
    scenes = [{
        "idx": 0, "type": "avatar", "speech": "Хм.",
        "visual_prompt": "medium shot of lounge interior",
        "duration_sec": 4.0,
        "speaker": "ambassador", "role_label": "А", "location": "premium_lounge",
    }]
    report = lint(scenes)
    assert not any(i.code == "E004" for i in report.errors)


# --- Дублирование цифр -------------------------------------------------------

def test_e005_number_not_doubled() -> None:
    """Число 626 в speech есть, но сцены-титра с ним нет.

    В диалоге type='avatar' + type='titre'. Без type='titre' (story-формат)
    правило не срабатывает — там визуальное дублирование идёт через image.
    """
    scenes = [
        {
            "idx": 0, "type": "avatar",
            "speech": "Баночка стоит 626 рублей.",
            "visual_prompt": "wide lounge", "duration_sec": 5.0,
            "speaker": "ambassador", "role_label": "А", "location": "premium_lounge",
        },
        {
            "idx": 1, "type": "titre",
            "speech": "Цена", "visual_prompt": "title card",
            "duration_sec": 3.0,
            "speaker": "ambassador", "role_label": "А", "location": "premium_lounge",
        },
    ]
    report = lint(scenes)
    assert any(i.code == "E005" for i in report.errors)


def test_e005_skipped_for_story_format() -> None:
    """В story-формате (нет type='titre') правило E005 молчит —
    визуальное дублирование проверяется через visual_qc после генерации."""
    scenes = [
        {
            "idx": 0, "type": "avatar",
            "speech": "Баночка стоит 626 рублей.",
            "visual_prompt": "wide lounge", "duration_sec": 5.0,
            "speaker": "ambassador", "role_label": "А", "location": "premium_lounge",
        },
    ]
    report = lint(scenes)
    assert not any(i.code == "E005" for i in report.errors)


def test_e005_number_doubled_by_titre() -> None:
    """Число 626 в speech, и в титре тоже есть — ok."""
    scenes = [
        {
            "idx": 0, "type": "avatar",
            "speech": "Баночка стоит 626 рублей.",
            "visual_prompt": "wide lounge", "duration_sec": 5.0,
            "speaker": "ambassador", "role_label": "А", "location": "premium_lounge",
        },
        {
            "idx": 1, "type": "titre",
            "speech": "626 ₽", "visual_prompt": "price tag",
            "duration_sec": 3.0,
            "speaker": "ambassador", "role_label": "А", "location": "premium_lounge",
        },
    ]
    report = lint(scenes)
    assert not any(i.code == "E005" for i in report.errors)


def test_e005_spellout_number_not_required() -> None:
    """Прописное число «шестьсот двадцать шесть» не требует титра."""
    scenes = [{
        "idx": 0, "type": "avatar",
        "speech": "Баночка стоит шестьсот двадцать шесть рублей.",
        "visual_prompt": "wide lounge", "duration_sec": 8.0,
        "speaker": "ambassador", "role_label": "А", "location": "premium_lounge",
    }]
    report = lint(scenes)
    assert not any(i.code == "E005" for i in report.errors)


def test_e005_no_numbers_no_problem() -> None:
    scenes = [{
        "idx": 0, "type": "avatar", "speech": "Хм.",
        "visual_prompt": "wide", "duration_sec": 3.0,
        "speaker": "ambassador", "role_label": "А", "location": "premium_lounge",
    }]
    report = lint(scenes)
    assert not any(i.code == "E005" for i in report.errors)


# --- W004 — сравнение в реплике без визуального дублёра ---------------------
# 21.09 после фидбэка заказчика по v13: «логика видео не видна — нет
# демонстрации сравнения». Правило мягкое (warning), чтобы не валить pipeline,
# но давать сценаристу видимый сигнал в отчёте.

def test_w004_comparison_without_pair_warns() -> None:
    """Текст про «втрое меньше», в визуале только одна чаша → warning."""
    scenes = [{
        "idx": 0, "text": "Расход втрое меньше.",
        "image": "A single dark ceramic hookah bowl with golden rim, "
                  "topped with a thin layer of tobacco.",
        "motion": "static camera, slow zoom in",
        "duration_sec": 5.0,
    }]
    report = lint(scenes)
    w004 = [i for i in report.warnings if i.code == "W004"]
    assert len(w004) == 1
    assert w004[0].scene_idx == 0
    assert "втрое меньше" in w004[0].message


def test_w004_comparison_with_pair_passes() -> None:
    """Тот же текст, но в визуале есть 'two bowls side by side' → ok."""
    scenes = [{
        "idx": 0, "text": "Расход втрое меньше.",
        "image": "Two ceramic hookah bowls side by side on a balance: "
                  "left bowl has a thin 8-gram layer of WTO, right bowl is "
                  "piled high with 23 grams of ordinary tobacco.",
        "motion": "static camera, slow zoom in",
        "duration_sec": 5.0,
    }]
    report = lint(scenes)
    w004 = [i for i in report.warnings if i.code == "W004"]
    assert w004 == []


def test_w004_no_comparison_no_warning() -> None:
    """Текст без сравнения — правило не срабатывает, даже если визуал скучный."""
    scenes = [{
        "idx": 0, "text": "Владелец кальянной смотрит на полку.",
        "image": "A hookah lounge owner standing by a wooden shelf.",
        "motion": "static camera, slow pan",
        "duration_sec": 4.0,
    }]
    report = lint(scenes)
    w004 = [i for i in report.warnings if i.code == "W004"]
    assert w004 == []


def test_w004_empty_image_warns() -> None:
    """Текст со сравнением, но image пустое → warning."""
    scenes = [{
        "idx": 0, "text": "Дешевле за чашу.",
        "image": "",
        "motion": "static camera",
        "duration_sec": 4.0,
    }]
    report = lint(scenes)
    w004 = [i for i in report.warnings if i.code == "W004"]
    assert len(w004) == 1
    assert "пустой" in w004[0].message


def test_w004_dialogue_format_also_works() -> None:
    """Правило работает и для диалогового формата (speech + visual_prompt)."""
    scenes = [{
        "idx": 0, "type": "avatar", "speaker": "ambassador",
        "role_label": "А", "location": "premium_lounge",
        "speech": "Килограмм дороже, но чаша дешевле.",
        "visual_prompt": "A glass jar of WTO on a dark wooden table.",
        "duration_sec": 4.0,
    }]
    report = lint(scenes)
    w004 = [i for i in report.warnings if i.code == "W004"]
    assert len(w004) == 1


def test_w004_does_not_make_report_unsuccessful() -> None:
    """W004 — warning, не error: report.ok может быть True даже при warnings."""
    from app.storyboard_lint import lint as lint_fn
    scenes = [{
        "idx": 0, "text": "Расход втрое меньше.",
        "image": "A single bowl.",
        "motion": "static",
        "duration_sec": 5.0,
    }]
    report = lint_fn(scenes)
    # warnings не блокируют — ok=True если нет errors
    assert report.ok is True


def test_w004_triggers_various_words() -> None:
    """Триггеры: вчетверо, дешевле, дороже, против, vs, рядом с."""
    triggers = [
        "Прибыль вчетверо выше.",
        "Чаша дешевле.",
        "Килограмм дороже, но чаша — дешевле.",
        "WTO против обычного табака.",
        "Чаша WTO vs обычная чаша.",
        "Килограмм рядом с другим.",
    ]
    for t in triggers:
        scenes = [{"idx": 0, "text": t, "image": "single hookah bowl.",
                   "motion": "static", "duration_sec": 4.0}]
        report = lint(scenes)
        assert any(i.code == "W004" for i in report.warnings), \
            f"Триггер не сработал для текста: {t!r}"


# --- Количество сцен и длина ролика -----------------------------------------

def test_e006_too_many_scenes() -> None:
    scenes = []
    for i in range(9):
        scenes.append({
            "idx": i, "type": "avatar", "speech": "Хм.",
            "visual_prompt": "wide", "duration_sec": 3.0,
            "speaker": "ambassador", "role_label": "А", "location": "premium_lounge",
        })
    report = lint(scenes)
    assert any(i.code == "E006" for i in report.errors)


def test_w002_total_too_short() -> None:
    scenes = [{
        "idx": 0, "type": "avatar", "speech": "Хм.",
        "visual_prompt": "wide", "duration_sec": 3.0,
        "speaker": "ambassador", "role_label": "А", "location": "premium_lounge",
    }]
    report = lint(scenes)
    assert any(i.code == "W002" for i in report.warnings)


def test_e007_total_too_long() -> None:
    scenes = [{
        "idx": 0, "type": "avatar", "speech": "Хм.",
        "visual_prompt": "wide", "duration_sec": 400.0,
        "speaker": "ambassador", "role_label": "А", "location": "premium_lounge",
    }]
    report = lint(scenes)
    assert any(i.code == "E007" for i in report.errors)


# --- Report API --------------------------------------------------------------

def test_ok_property() -> None:
    """Report.ok == True когда нет errors (warnings допустимы)."""
    scenes = [{
        "idx": 0, "type": "avatar", "speech": "Хм.",
        "visual_prompt": "wide", "duration_sec": 3.0,
        "speaker": "ambassador", "role_label": "А", "location": "premium_lounge",
    }]
    report = lint(scenes)
    assert report.ok  # W002 (короткий ролик) не блокирует


def test_issues_for_specific_scene() -> None:
    scenes = [
        {"idx": 0, "type": "avatar", "speech": "Хм.",
         "visual_prompt": "wide lounge", "duration_sec": 4.0,
         "speaker": "ambassador", "role_label": "А", "location": "premium_lounge"},
        {"idx": 1, "type": "avatar", "speech": "Хм.",
         "visual_prompt": "extreme close-up of face", "duration_sec": 4.0,
         "speaker": "ambassador", "role_label": "А", "location": "premium_lounge"},
    ]
    report = lint(scenes)
    issues_1 = report.issues_for(1)
    assert any(i.code == "E004" for i in issues_1)


def test_lint_rejects_non_list() -> None:
    with pytest.raises(TypeError):
        lint({"idx": 0})  # type: ignore[arg-type]


# --- Story-формат (Shot из agents/story.py) ---------------------------------
# Поля: idx, text, image, motion, product. Должны нормализоваться внутри
# lint и проходить все правила, кроме тех, что неприменимы (E005 — нет
# type='titre' в story).

def test_story_format_clean_passes() -> None:
    """Минимальный story-ролик: 3 шота с motion и без крупных планов лиц."""
    scenes = [
        {
            "idx": 0, "text": "Первый клиент, самый важный.",
            "image": "Wide cinematic lounge interior at evening, warm amber lighting",
            "motion": "Slow push-in over 7 seconds, slight camera drift to the right",
        },
        {
            "idx": 1, "text": "Спросите, что он любит.",
            "image": "Medium shot, master silhouette in soft backlight, no face visible",
            "motion": "Gentle dolly-in 7 seconds, rack focus to background",
        },
        {
            "idx": 2, "text": "Не торопитесь.",
            "image": "Wide shot lounge interior with staff in deep background",
            "motion": "Static wide shot with subtle atmospheric smoke drift",
        },
    ]
    report = lint(scenes)
    assert report.ok, report.human()


def test_story_format_face_closeup_blocked() -> None:
    """Крупный план лица в image (story-формат) → E004."""
    scenes = [
        {
            "idx": 0, "text": "Хм.",
            "image": "extreme close-up of face, dramatic lighting",
            "motion": "Slow motion",
        },
    ]
    report = lint(scenes)
    assert any(i.code == "E004" for i in report.errors)


def test_story_format_empty_motion_warns() -> None:
    """Пустой motion в story-формате → E008 (warning, кадр будет статичным)."""
    scenes = [
        {
            "idx": 0, "text": "Хм.",
            "image": "Wide lounge",
            "motion": "",
        },
    ]
    report = lint(scenes)
    assert any(i.code == "E008" for i in report.warnings)


def test_story_format_missing_motion_warns() -> None:
    """motion отсутствует → E008 (warning, для story-формата motion обязателен)."""
    scenes = [
        {
            "idx": 0, "text": "Хм.",
            "image": "Wide lounge",
        },
    ]
    report = lint(scenes)
    assert any(i.code == "E008" for i in report.warnings)


def test_story_format_short_motion_warns() -> None:
    """motion короче 20 символов → W003."""
    scenes = [
        {
            "idx": 0, "text": "Хм.",
            "image": "Wide lounge",
            "motion": "Push-in",
        },  # всего 7 символов
    ]
    report = lint(scenes)
    assert any(i.code == "W003" for i in report.warnings)


def test_story_format_long_motion_ok() -> None:
    """motion нормальной длины — ok."""
    scenes = [
        {
            "idx": 0, "text": "Хм.",
            "image": "Wide lounge",
            "motion": "Slow push-in over 7 seconds, slight camera drift to the right",
        },
    ]
    report = lint(scenes)
    assert not any(i.code == "W003" for i in report.warnings)


def test_story_format_skips_e005() -> None:
    """Story-формат: число в speech есть, но нет type='titre' → E005 не срабатывает."""
    scenes = [
        {
            "idx": 0, "text": "Баночка стоит 626 рублей.",
            "image": "Wide lounge with price tag 626 in soft focus",
            "motion": "Slow push-in over 7 seconds",
        },
    ]
    report = lint(scenes)
    assert not any(i.code == "E005" for i in report.errors)


def test_story_format_skips_required_dialog_fields() -> None:
    """Story-ролик не должен требовать speaker=ambassador/partner или
    location=trainer_studio. После нормализации он narrator/story."""
    scenes = [
        {
            "idx": 0, "text": "Хм.",
            "image": "Wide lounge",
            "motion": "Slow push-in over 7 seconds",
        },
    ]
    report = lint(scenes)
    # E001 (нет обязательного поля) не должен срабатывать, т.к. _normalize
    # заполняет все нужные поля дефолтами.
    assert not any(i.code == "E001" for i in report.errors)
    # E003 (тренер в не trainer_studio) не должен срабатывать.
    assert not any(i.code == "E003" for i in report.errors)
