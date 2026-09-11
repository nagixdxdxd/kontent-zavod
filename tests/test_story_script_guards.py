"""Сценарий «истории» до съёмки: выдуманные числа и слишком длинные планы.

Задача 57 «Этапы продаж» (10.09): сценарист придумал «три банки на линейку,
двадцать семь позиций» и «тысячу триста двадцать четыре рубля прибыли с
банки»; писал по 25–35 слов на план при правиле ≤22, и почти каждый план
показывали дважды одним кадром.
"""
from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, patch

from app.agents import story
from app.agents.story import Shot, allowed_numbers, spoken_numbers, unsupported

# Строки продуктовой базы как есть (`12-brand-wto.md`).
_KB = """**Чистая прибыль заведения с 1 кг** (средний чек за кальян — 2200 ₽):
| закупка 1 кг | 31 000 ₽ | 13 000 ₽ |
| расход на чашу | 8 г | 23 г |
| чаш из килограмма | 125 | 43 |
| выручка | 275 000 ₽ | 94 600 ₽ |
| **чистая прибыль** | **244 000 ₽** | **81 600 ₽** |
сырьё в чаше WTO стоит 248 ₽ против 299 ₽. Линейки (9 линеек). Банка 20 г."""


def _shot(i: int, text: str) -> Shot:
    return Shot(idx=i, text=text, image="img", motion="motion")


def test_numbers_are_read_in_any_case() -> None:
    assert spoken_numbers("двести сорок восемь рублей") == [248]
    assert spoken_numbers("восемьдесят одна тысяча шестьсот") == [81600]
    assert spoken_numbers("по тридцати одному рублю за грамм") == [31]
    assert spoken_numbers("сто двадцать пять чаш против сорока трёх") == [125, 43]
    assert spoken_numbers("две-три чаши") == [2, 3]
    assert spoken_numbers("31 000 ₽") == [31000]


def test_invented_numbers_are_caught() -> None:
    allowed = allowed_numbers(_KB)
    shots = [
        _shot(0, "Сырьё в чаше Вэ-Тэ-О стоит двести сорок восемь рублей."),
        _shot(1, "Средний чек две тысячи двести, по тринадцать рублей за грамм."),
        _shot(2, "Три банки на линейку, всего девять линеек, двадцать семь позиций."),
        _shot(3, "Это тысяча триста двадцать четыре рубля чистой прибыли с банки."),
    ]
    assert unsupported(shots, allowed) == {2: [27], 3: [1324]}


def test_fourteen_lines_is_caught() -> None:
    """Ролик 56: «четырнадцать линеек», а по базе их девять."""
    assert unsupported([_shot(0, "четырнадцать линеек")], allowed_numbers(_KB)) == {0: [14]}


def _run(coro):
    return asyncio.run(coro)


def test_invented_number_is_rewritten() -> None:
    shots = [_shot(0, "Прибыль тысяча триста двадцать четыре рубля с банки.")]
    reply = json.dumps([{"idx": 0, "text": "Банка окупается первой чашей."}], ensure_ascii=False)
    with patch.object(story, "complete", new=AsyncMock(return_value=reply)):
        got = _run(story._fix_numbers(shots, _KB, allowed_numbers(_KB)))
    assert got[0].text == "Банка окупается первой чашей."


def _long(i: int) -> Shot:
    return Shot(idx=i, text=("Первое предложение из двенадцати слов идёт здесь ровно для проверки "
                             "деления плана. Второе предложение тоже длинное и тоже нужно для "
                             "проверки деления на две части по границе предложения."),
                image="A jar on a table.", motion="Slow push-in.", product=True)


def test_long_plan_is_split_with_a_new_frame() -> None:
    src = _long(0)
    first, second = src.text.split(". ", 1)
    reply = json.dumps([{"idx": 0, "first_text": first + ".",
                         "second": {"text": second, "image": "A bowl on a shelf.",
                                    "motion": "Slow dolly-left.", "product": False}}],
                       ensure_ascii=False)
    with patch.object(story, "complete", new=AsyncMock(return_value=reply)):
        got = _run(story._split_long([src, _shot(1, "Коротко.")]))
    assert [s.idx for s in got] == [0, 1, 2]
    assert got[0].image == "A jar on a table." and got[1].image == "A bowl on a shelf."
    assert got[0].text + " " + got[1].text == src.text
    assert got[2].text == "Коротко."


def test_split_that_changes_words_is_rejected() -> None:
    src = _long(0)
    reply = json.dumps([{"idx": 0, "first_text": "Совсем другой текст.",
                         "second": {"text": "И ещё.", "image": "x", "motion": "y"}}],
                       ensure_ascii=False)
    with patch.object(story, "complete", new=AsyncMock(return_value=reply)):
        got = _run(story._split_long([src]))
    assert got == [src]


def test_broken_reply_keeps_the_script() -> None:
    src = _long(0)
    with patch.object(story, "complete", new=AsyncMock(return_value="не JSON")):
        assert _run(story._split_long([src])) == [src]


def test_review_note_lists_the_plans() -> None:
    shots = [_shot(0, "двадцать семь позиций")]
    with patch.object(story, "notes_block", new=AsyncMock(return_value="")), \
         patch.object(story, "build_for_brief", return_value=_KB):
        note = _run(story.numbers_note(shots, "этапы продаж"))
    assert "план 1: 27" in note


def test_proofreader_fixes_the_case() -> None:
    """Задача 58: «если лица, принимающего решение, говорит» восемь раз."""
    shots = [_shot(0, "Если лица, принимающего решение, говорит: дорого, отвечай так.")]
    reply = json.dumps([{"idx": 0, "text": "Если лицо, принимающее решение, говорит: дорого, "
                                          "отвечай так."}], ensure_ascii=False)
    with patch.object(story, "complete", new=AsyncMock(return_value=reply)):
        got = _run(story._proofread(shots))
    assert got[0].text.startswith("Если лицо, принимающее решение, говорит")


def test_proofreader_may_not_touch_numbers() -> None:
    shots = [_shot(0, "Сырьё в чаше стоит двести сорок восемь рублей.")]
    reply = json.dumps([{"idx": 0, "text": "Сырьё в чаше стоит двести пятьдесят рублей."}],
                       ensure_ascii=False)
    with patch.object(story, "complete", new=AsyncMock(return_value=reply)):
        got = _run(story._proofread(shots))
    assert got == shots


def test_proofreader_may_not_rewrite_the_plan() -> None:
    shots = [_shot(0, "Коротко и ясно.")]
    reply = json.dumps([{"idx": 0, "text": "Совсем другой и гораздо более длинный текст плана."}],
                       ensure_ascii=False)
    with patch.object(story, "complete", new=AsyncMock(return_value=reply)):
        assert _run(story._proofread(shots)) == shots


def _jar_shot(i: int) -> Shot:
    return Shot(idx=i, text=f"План {i}.", image="A SMALL GLASS jar on a table.",
                motion="Slow push-in.", product=True)


def test_jar_stays_in_every_third_plan_and_the_last() -> None:
    """Заказчик 11.09: «чтоб не в каждом кадре была банка» — было 26 из 33."""
    shots = [_jar_shot(i) for i in range(9)]
    reply = json.dumps([{"idx": i, "image": "A fully assembled hookah on a low table.",
                         "motion": "Slow push-in, one continuous take."}
                        for i in range(9)], ensure_ascii=False)
    with patch.object(story, "complete", new=AsyncMock(return_value=reply)):
        got = _run(story._limit_jars(shots))
    assert [i for i, s in enumerate(got) if s.product] == [2, 5, 8]
    assert all(s.text == shots[i].text for i, s in enumerate(got))
    assert "hookah" in got[0].image


def test_new_frame_with_a_jar_is_rejected() -> None:
    shots = [_jar_shot(0), _jar_shot(1)]
    reply = json.dumps([{"idx": 0, "image": "Another jar on a shelf.", "motion": "m"}])
    with patch.object(story, "complete", new=AsyncMock(return_value=reply)):
        got = _run(story._limit_jars(shots))
    assert got[0].product and "jar" in got[0].image
