"""Подготовка текста и поиск брака в озвучке.

Каждый случай — из разбора ролика задачи 14: заказчик назвал секунды, мы нашли
причину. Тесты держат эти причины закрытыми.
"""
from __future__ import annotations

from app.voice_text import for_speech


# Структурные проверки (тире, кавычки, жаргон) не зависят от меток ударений —
# снимаем их перед сравнением. Метки проверяет tests/test_stress.py.
def _plain(text: str) -> str:
    return text.replace("́", "")


def test_jargon_replaced() -> None:
    """«Прокур» синтез коверкает — заказчик услышал это на 0:14 и 1:12."""
    got = _plain(for_speech("Либо прокур, и ты фиксируешь дату.")).lower()
    assert "прокур" not in got
    assert "пробный вечер" in got


def test_stress_added_to_margin() -> None:
    """Без пометки ударения читается «мОржа» — животное вместо прибыли."""
    assert "ма\u0301ржа" in for_speech("Вторая — это маржа в рублях.")


def test_dash_before_eto_becomes_sentence() -> None:
    """На тире синтез делает обрыв: 0:41 и 1:22 — ровно такие места."""
    got = _plain(for_speech("Вторая — это маржа в рублях."))
    assert "—" not in got
    assert "Вторая. Это" in got


def test_quotes_around_word_removed() -> None:
    """В кавычках синтез запнулся и повторил слово: «дорого» на 0:50 и 0:51."""
    got = _plain(for_speech('Главное возражение — «дорого».'))
    assert "«" not in got and "»" not in got
    assert "дорого" in got


def test_hyphen_inside_word_kept() -> None:
    """Дефис в слове — не тире, трогать нельзя."""
    assert "Три-четыре" in _plain(for_speech("Три-четыре чаши для постоянных гостей."))


def test_plain_text_gets_only_stress_marks() -> None:
    """Чистый текст не ломается: единственная правка — метки ударений U+0301
    от app/stress.py (заказчик 20.08: «нужно поработать с ударениями»)."""
    clean = "Покажи одну банку. Открой её. Дай понюхать."
    got = for_speech(clean)
    assert got == "Покажи́ одну́ ба́нку. Откро́й её. Дай поню́хать."
    # Сняв метки, получаем ровно исходный текст — буквы не тронуты.
    assert got.replace("́", "") == clean


def test_product_scale_is_added_to_product_shots() -> None:
    """Банка выходила «большой» — заказчик указал на это по ролику 17.08.

    Правило есть в задании сценаристу, но модель про него забывает, поэтому
    масштаб дописывается в код и применяется всегда.
    """
    from app.pipelines.story import _SCALE

    assert "20-gram" in _SCALE
    # Предмет для масштаба обязателен, а сама банка «между двух пальцев»:
    # формулировку уточнили 19.08 по реальной съёмке — раньше было «в ладони».
    assert "between two fingers" in _SCALE
    assert "for scale" in _SCALE.lower()


def test_wrong_packing_is_caught() -> None:
    """«Вбивает табак в стакан» — вторая ошибка из того же разбора."""
    from app.pipelines.story import _WRONG_PACKING

    for bad in ("hands pack the bowl", "fingers tamping the mix",
                "pressing tobacco into the bowl", "stuffing the bowl"):
        assert _WRONG_PACKING.search(bad), bad


def test_normal_motion_is_left_alone() -> None:
    """Обычное движение камеры правкой не трогаем."""
    from app.pipelines.story import _WRONG_PACKING

    for good in ("slow push-in on the tin", "handheld drift right, smoke curls",
                 "a hand lifts the glass"):
        assert not _WRONG_PACKING.search(good), good


def test_marginality_gets_its_stress() -> None:
    """Заказчик 20.08: «нужно поработать с ударениями, например маржинальность».

    Без пометки синтез уводит ударение, и слово звучит чужим — как «мОржа» у
    родственного «маржа», которое лечили тем же способом 18.08.
    """
    from app.voice_text import for_speech

    # Остальные слова тоже получают метки — их ставит app/stress.py по словарю.
    assert for_speech("Считаем маржинальность стола.") == "Счита́ем маржина́льность стола́."
    assert "маржина́льности" in for_speech("Дело в маржинальности, а не в цене.")
    assert for_speech("Маржинальность важна.").startswith("Маржина́льность")
