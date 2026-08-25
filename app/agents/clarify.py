"""Уточняющие вопросы к заданию — до того, как писать сценарий.

Живой пример, ради которого это сделано: на задание из трёх слов «не продал
товар» сценарист выдал общий рассказ об истории бренда — ему не за что было
зацепиться, кроме базы знаний. Ролик получился не про случай сотрудника.

Спрашиваем в боте, сразу при заведении задачи: ответить парой фраз дешевле,
чем получить полчаса генерации не про то. Заодно видно, чего сотрудник не знает.
"""
from __future__ import annotations

from loguru import logger

from app.agents._utils import load_prompt, parse_llm_json
from app.agents.context import build_for_brief
from app.agents.llm import complete

_PROMPT = load_prompt("clarify")

# Задание короче этого почти наверняка беспредметное — не тратим вызов модели
# на очевидное и сразу считаем, что уточнять надо.
_OBVIOUSLY_THIN = 40
# А это — обратный случай. Заказчик 20.08 прислал готовый текст на две с половиной
# тысячи знаков (историю бренда со всеми датами и цифрами), и бот всё равно
# спросил «для кого этот ролик». Модель на длинном тексте всегда находит, что
# уточнить, а человек уже всё написал. Такое задание берём в работу молча.
_SELF_SUFFICIENT = 800
MAX_QUESTIONS = 4


async def clarifying_questions(brief: str) -> list[str]:
    """Вопросы к сотруднику. Пустой список — задания достаточно."""
    brief = (brief or "").strip()
    if not brief:
        return ["Опишите ситуацию: что за клиент и что пошло не так?"]

    if len(brief) >= _SELF_SUFFICIENT:
        logger.info("clarify: задание на {} знаков — беру в работу без вопросов", len(brief))
        return []

    prompt = _PROMPT.format(brief=brief, product_context=build_for_brief(brief))
    try:
        data = parse_llm_json(await complete(prompt, max_tokens=600))
    except Exception as exc:  # noqa: BLE001 — редактор не должен блокировать работу
        logger.warning("clarify: не разобрал ответ ({}), пропускаю уточнения", str(exc)[:120])
        return []

    if not isinstance(data, dict) or data.get("enough") is True:
        # Короткое задание пропускаем дальше только если модель уверена.
        if len(brief) < _OBVIOUSLY_THIN:
            logger.info("clarify: задание короткое ({} знаков), всё равно спрошу", len(brief))
        else:
            return []

    questions = [str(q).strip() for q in (data.get("questions") or []) if str(q).strip()]
    logger.info("clarify: {} вопросов к заданию из {} знаков", len(questions), len(brief))
    return questions[:MAX_QUESTIONS]


def merge_answers(brief: str, questions: list[str], answers: str) -> str:
    """Пришивает ответы к заданию так, чтобы сценарист видел пары вопрос-ответ."""
    block = "\n".join(f"— {q}" for q in questions)
    return (f"{brief.strip()}\n\n"
            f"УТОЧНЕНИЯ.\nСпрашивали:\n{block}\nСотрудник ответил: {answers.strip()}")
