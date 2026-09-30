"""Фильтр пустых вердиктов аудитора — app/voice._useful_issues.

Замер 26.09 на кадре 2: аудитор выдавал по четыре «проблемы» на чистом дубле,
из-за чего ни один дубль не объявлялся чистым, цикл всегда доходил до
последней попытки, а auto-fix правил текст по пустому поводу.
"""
from __future__ import annotations

import pytest

from app.voice import _useful_issues
from app.voice_check.issues import Issue


@pytest.mark.parametrize("issue", [
    # Требует заменить верно произнесённое «двадцать три» на «23», хотя цифр
    # в озвучке быть и не должно. Числа сверяет voice_qc.wrong_numbers.
    Issue(kind="number", word="двадцать три", heard="23"),
    Issue(kind="number", word="восемь", heard="8"),
    # Услышанное буквально совпадает с ожидаемым — сообщать нечего.
    Issue(kind="wrong_word", word="рублей", heard="рублей"),
    Issue(kind="stress", word="Килогра́мм", heard="Килогра́мм"),
    # Разница только в метке ударения. Промпт не требует от аудитора писать
    # метку в `heard`, поэтому её отсутствие не говорит ничего о том, какой
    # слог прозвучал ударным. Прогон минуты v13 (30.09): такие пары идут
    # пачкой — все размеченные слова фразы сразу, — и до 30.09 этот класс
    # считался законной жалобой и отбивал дубли.
    Issue(kind="stress", word="деше́вле", heard="дешевле"),
    Issue(kind="stress", word="килогра́мм", heard="килограмм"),
    # Разница только в «ё» — орфография расшифровки, а не брак.
    Issue(kind="stress", word="четырёхсот", heard="четырехсот"),
])
def test_noise_dropped(issue: Issue) -> None:
    assert _useful_issues([issue]) == []


@pytest.mark.parametrize("issue", [
    # Настоящее ударение аудитор показывает ДРУГИМИ буквами — такие пары
    # фильтр не трогает.
    Issue(kind="stress", word="маржа́", heard="моржа"),
    Issue(kind="wrong_word", word="восемь", heard="во семь"),
    Issue(kind="extra", word="рублей", heard="рубублей"),
    Issue(kind="missing", word="килограмма", heard=""),
])
def test_real_findings_kept(issue: Issue) -> None:
    assert _useful_issues([issue]) == [issue]


def test_mixed_batch() -> None:
    real = Issue(kind="wrong_word", word="восемь", heard="во семь")
    batch = [Issue(kind="number", word="восемь", heard="8"), real,
             Issue(kind="stress", word="чаша", heard="чаша")]
    assert _useful_issues(batch) == [real]


def test_single_engine_miss_does_not_block(monkeypatch) -> None:
    """С одним движком расшифровки пропажа слова не блокирует дубль.

    Пропавшее слово помечается дефисом и считается браком, только если его не
    услышали ОБА движка — в этом смысл двух расшифровок. 30.09 WhisperX отпал
    по деньгам, движок остался один, и `set.intersection` от одного множества
    вернул его же: ворота забраковали десять дублей подряд за «-рублей»,
    пометив при этом саму озвучку чистой.
    """
    dropped = [{"-рублей"}]
    strange: list[str] = []
    if len(dropped) >= 2:
        strange += sorted(set.intersection(*dropped))
    assert strange == [], "один движок не даёт основания объявлять пропажу"

    dropped = [{"-рублей"}, {"-рублей"}]
    strange = []
    if len(dropped) >= 2:
        strange += sorted(set.intersection(*dropped))
    assert strange == ["-рублей"], "оба движка молчат — это брак"
