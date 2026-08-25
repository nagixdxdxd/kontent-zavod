"""Тест к уроку: вопросы, которыми сотрудник закрепляет приём.

Заказчик: под каждым роликом должен быть тест, чтобы сотрудники закрепляли
результат. Ролик смотрят один раз и забывают; вопрос заставляет вспомнить и
применить.

Здесь только СОСТАВЛЕНИЕ вопросов и их проверка. Хранение попыток и подсчёт
результата — в `app/quiz.py`, прохождение — в боте.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from loguru import logger

from app.agents._utils import load_prompt, parse_llm_json
from app.agents.context import build_for_brief
from app.agents.llm import complete

_PROMPT = load_prompt("quiz")

MAX_QUESTION = 300
MAX_OPTION = 160
MIN_OPTIONS = 3
MAX_OPTIONS = 4
# Меньше трёх вопросов — это не тест, а формальность: закрепить приём не выйдет.
MIN_QUESTIONS = 3


@dataclass
class Question:
    text: str
    options: list[str] = field(default_factory=list)
    correct: int = 0
    why: str = ""

    def as_dict(self) -> dict:
        return {"text": self.text, "options": list(self.options),
                "correct": self.correct, "why": self.why}

    @staticmethod
    def from_dict(data: dict) -> Question:
        return Question(text=str(data.get("text") or ""),
                        options=[str(o) for o in (data.get("options") or [])],
                        correct=int(data.get("correct") or 0),
                        why=str(data.get("why") or ""))


# Мусорные варианты, которые модель подсовывает, когда ей нечего придумать.
# С ними тест решается угадыванием, поэтому вопрос целиком уходит в брак.
_LAZY = ("все варианты", "ни один", "оба предыдущ", "все вышепереч",
         "все ответы", "нет верного")


def _clean(raw: dict) -> Question | None:
    """Вопрос, годный к показу, либо None.

    Проверяем ровно то, что ломает тест на живом человеке: пустоты, дубли
    вариантов, «все варианты верны», указатель на верный ответ вне списка,
    простыни, которые не влезут в кнопку.
    """
    q = Question.from_dict(raw)
    text = " ".join(q.text.split())
    options = [" ".join(str(o).split()) for o in q.options]
    options = [o for o in options if o]

    if not text or len(text) > MAX_QUESTION:
        return None
    if not MIN_OPTIONS <= len(options) <= MAX_OPTIONS:
        return None
    if any(len(o) > MAX_OPTION for o in options):
        return None
    if len({o.lower() for o in options}) != len(options):
        return None
    if any(marker in o.lower() for o in options for marker in _LAZY):
        return None
    if not 0 <= q.correct < len(options):
        return None
    return Question(text=text, options=options, correct=q.correct,
                    why=" ".join(q.why.split())[:400])


async def make_test(title: str, script: str, *, count: int = 5) -> list[Question]:
    """Вопросы по сценарию урока. Пустой список — значит теста не будет.

    Ничего не выбрасываем наружу: тест — приятное дополнение к ролику, и падать
    из-за него уже снятая и оплаченная работа не должна.
    """
    script = (script or "").strip()
    if not script:
        logger.warning("quiz: пустой сценарий, тест не составляю")
        return []

    prompt = _PROMPT.format(title=title.strip() or "Урок", script=script[:6000],
                            count=count, product_context=build_for_brief(script[:1500]))
    try:
        data = parse_llm_json(await complete(prompt, max_tokens=2500))
    except Exception as exc:  # noqa: BLE001 — без теста ролик всё равно годен
        logger.warning("quiz: модель не отдала вопросы ({})", str(exc)[:160])
        return []

    raw_items = data.get("questions") if isinstance(data, dict) else data
    if not isinstance(raw_items, list):
        logger.warning("quiz: в ответе нет списка вопросов")
        return []

    questions, dropped = [], 0
    for item in raw_items:
        if not isinstance(item, dict):
            dropped += 1
            continue
        ok = _clean(item)
        if ok is None:
            dropped += 1
            continue
        questions.append(ok)

    if dropped:
        logger.info("quiz: отбраковано вопросов: {} из {}", dropped, len(raw_items))
    if len(questions) < MIN_QUESTIONS:
        logger.warning("quiz: годных вопросов {} — меньше {}, теста не будет",
                       len(questions), MIN_QUESTIONS)
        return []
    return questions[:count]
