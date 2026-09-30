"""Слой надписей поверх ролика — номер раздела и цифра из речи.

Заказчик 30.09: «темы нужно всегда нумеровать, и где идёт речь о цифрах,
обязательно должно быть поле с текстовой строкой». До этого числа рисовала
сама модель внутри кадра — мел на доске, «244000» дважды в блокноте.
"""
from __future__ import annotations

import pytest

from app.montage import titles


@pytest.mark.parametrize("text, expect", [
    # Единица вешается к своему числу, а не ко всем в плане.
    ("Обычный табак: двадцать три грамма на чашу, обойдётся в двести "
     "девяносто девять рублей сырья.", ["23 г", "299 ₽"]),
    ("Вэ-Тэ-О: восемь грамм на чашу, обойдётся в двести сорок восемь рублей.",
     ["8 г", "248 ₽"]),
    # Тысячи разряжаются пробелом.
    ("С килограмма обычного табака заведение зарабатывает восемьдесят одну "
     "тысячу шестьсот рублей чистой прибыли.", ["81 600 ₽"]),
    # «Рублей» осталось в прошлом предложении — число выносим голым.
    ("С килограмма Вэ-Тэ-О — двести сорок четыре тысячи.", ["244 000"]),
    ("закрывать потребности десяти, пятнадцати процентов аудитории",
     ["10 %", "15 %"]),
    ("С баночки вы зарабатываете от четырёх тысяч четырёхсот до шести тысяч "
     "шестисот рублей выручки.", ["4 400 ₽", "6 600 ₽"]),
    # Чисел нет вовсе — плашки быть не должно.
    ("Килограмм дороже. Но чаша дешевле, а прибыль втрое выше.", []),
])
def test_values_for(text: str, expect: list[str]) -> None:
    assert titles.values_for(text) == expect


def test_unit_does_not_leak_to_a_neighbour_number() -> None:
    """«две, иногда три чаши» не должно стать «2 г».

    Слово «грамм» в плане есть, но относится к другому числу. Пока единица
    вешалась по наличию слова в тексте, на экран выходило «2 г».
    """
    vals = titles.values_for("Из баночки двадцать грамм выходит две, иногда три чаши.")
    assert vals == ["20 г"]


def test_chain_numbers_every_shot() -> None:
    chain = titles.build(["первый план", "второй план", "третий план"], [4.0, 4.0, 4.0])
    for n in ("01/03", "02/03", "03/03"):
        assert f"text='{n}'" in chain


def test_chain_disables_format_expansion() -> None:
    """Без expansion=none drawtext съедает строку со знаком процента целиком."""
    chain = titles.build(["десяти, пятнадцати процентов аудитории"], [6.0])
    assert "text='15 %'" in chain
    assert chain.count("expansion=none") == chain.count("drawtext=")


def test_titles_can_be_switched_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(titles.settings, "story_titles", False)
    assert titles.build(["двести девяносто девять рублей"], [5.0]) == ""


def test_story_uses_its_own_scene_ceiling() -> None:
    """Потолок сцен у story свой, а не восемь от animated-формата.

    30.09 темп подняли до плана на каждые пять секунд речи — сценарист стал
    писать по двадцать с лишним планов на минуту, и общий потолок рубил
    исправную раскадровку: «E006: сцен 22 > 8».
    """
    from app import storyboard_lint

    scenes = [{"text": f"реплика {i}", "image": "вид", "motion": "камера ровная",
               "idx": i} for i in range(22)]
    assert any(i.code == "E006" for i in storyboard_lint.lint(scenes).issues)
    ok = storyboard_lint.lint(scenes, max_scenes=24)
    assert not any(i.code == "E006" for i in ok.issues)


def test_measurable_rule_softens_with_the_titles_layer(monkeypatch: pytest.MonkeyPatch) -> None:
    """Со слоем надписей кадр не обязан рисовать само число.

    Правило проверки требовало показать измеримый довод «двумя предметами,
    весами или написанным числом». С 30.09 писать числа в кадре сценаристу
    запрещено, а рецензент судит голый кадр и про плашку поверх не знает —
    кадр 1 упал со счётом 0.17 за то, что «нет весов, чисел или наглядного
    сопоставления». Требование к самим числам снимается, запрет противоречить
    доводу остаётся.
    """
    from app import visual_qc

    monkeypatch.setattr(visual_qc.settings, "story_titles", True)
    soft = visual_qc._MEASURABLE_WITH_TITLES
    assert "НЕ обязан" in soft and "не противоречит" in soft.lower()

    strict = visual_qc._MEASURABLE_STRICT
    assert "написанное число" in strict, "без слоя надписей правило прежнее"


def test_jar_check_judges_only_what_the_angle_shows() -> None:
    """Деталь, невидимую при этом ракурсе, нельзя считать отсутствующей.

    У нашей чаши золотая роспись идёт по НОЖКЕ (эталон
    assets/product/bowl_in_use.jpg). Кадр сверху ножку не показывает физически,
    и 30.09 проверка забраковала его три попытки подряд за «отсутствие
    фирменной золотой росписи». Модель рисовала верно — требование было
    невыполнимым.
    """
    from app.visual_qc import _AUTH_QUESTION

    assert "СУДИ ТОЛЬКО ТО, ЧТО ВИДНО В КАДРЕ" in _AUTH_QUESTION
    assert "показать не может, отсутствующей НЕ считается" in _AUTH_QUESTION
    # Описание эталона тоже поправлено: роспись по ножке, а не по корпусу.
    assert "по НОЖКЕ" in _AUTH_QUESTION
    # Строгость к чужому предмету остаётся.
    assert "он не наш" in _AUTH_QUESTION


def test_image_retries_the_same_provider_before_giving_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """Транзиентный сбой провайдера не должен ронять прогон.

    30.09: Higgsfield разово ответил «unknown model "nano_banana_pro"» — модель
    жива, проверено прямым вызовом. Запасного провайдера не было (Replicate
    пуст), и задача упала целиком, потеряв половину снятого ролика.
    """
    import asyncio

    from app.integrations import media

    calls = {"n": 0}

    async def flaky(prompt, *, aspect="16:9", refs=None):
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError('unknown model "nano_banana_pro"')
        return b"frame-bytes"

    monkeypatch.setitem(media._PROVIDERS, "higgsfield", (flaky, None))
    monkeypatch.setattr(media.settings, "media_provider", "higgsfield")
    monkeypatch.setattr(media.settings, "media_fallback", False)
    # Паузу между повторами обнуляем. Патчить media.asyncio нельзя — это сам
    # модуль asyncio, и подмена sleep уходит в бесконечную рекурсию.
    async def no_wait(_seconds):
        return None
    monkeypatch.setattr(media, "asyncio", type("_", (), {"sleep": staticmethod(no_wait),
                                                        "Semaphore": asyncio.Semaphore}))

    assert asyncio.run(media.image("промпт")) == b"frame-bytes"
    assert calls["n"] == 3, "повтор у того же провайдера"


def test_no_credits_does_not_burn_the_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    """Отказ по деньгам повтором не лечится — не тратим попытки впустую."""
    import asyncio

    from app.integrations import media

    calls = {"n": 0}

    async def broke(prompt, *, aspect="16:9", refs=None):
        calls["n"] += 1
        raise RuntimeError("402 Insufficient credit")

    async def no_recovery(*a, **kw):
        return None

    monkeypatch.setitem(media._PROVIDERS, "higgsfield", (broke, None))
    monkeypatch.setattr(media.settings, "media_provider", "higgsfield")
    monkeypatch.setattr(media.settings, "media_fallback", False)
    monkeypatch.setattr(media, "recover_credits", no_recovery)

    with pytest.raises(RuntimeError):
        asyncio.run(media.image("промпт"))
    assert calls["n"] == 1, "по деньгам повторять нечего"
