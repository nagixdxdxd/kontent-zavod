"""Подбор голоса под типаж героя.

Заказчик на созвоне сказал прямо: «у бородатого араба такой голос» — голос
обязан соответствовать тому, кого видно в кадре. Раньше голоса были прибиты к
ролям (владелец / представитель), и при смене героя на мастер-кадре озвучка
оставалась прежней.

Каталог — реальные голоса аккаунта ElevenLabs (проверено запросом /v1/voices).
Русских голосов в аккаунте три, все мужские: если герой женщина, честно берём
англоязычный голос мультиязычной модели и пишем об этом в лог — акцент будет
слышен, и это лучше, чем молча выдать мужской голос.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from loguru import logger


@dataclass(frozen=True)
class Voice:
    voice_id: str
    name: str
    gender: str          # male | female
    age: str             # young | middle | old
    tone: str            # calm | lively
    russian: bool        # говорит по-русски как родной
    accent: str = "neutral"   # neutral | south — южный говор Кавказа и Востока


CATALOG: tuple[Voice, ...] = (
    # Говор с южным акцентом, выбранный заказчиком 15.08 под бородатого героя
    # южной внешности. 28.08 заказчик передумал: владелец говорит голосом Denis
    # (пин в .env, ELEVENLABS_VOICE_ID_PARTNER), а Gogi остаётся запасным на
    # случай, если южный говор понадобится снова.
    # Выбор заказчика 04.09 под новых героев: Fuad владельцу, Nik продавцу.
    # Оба прибиты в .env, здесь они ради имён в логах и на случай, если пин
    # снимут.
    # 30.09: основной голос бренда — WTO-Mikhail, ровный мужской без акцента.
    Voice("a2cWmGM4AUuNsHwInFjF", "WTO-Mikhail", "male", "middle", "calm", True),
    Voice("dWNEQ4rqRY6thcusuDyq", "Fuad", "male", "middle", "calm", True, "south"),
    Voice("6KFibqPgTIYbhbJyJ4eD", "Nik", "male", "young", "lively", True),
    Voice("XNrB7jz2HCkpU5yK08kP", "Gogi", "male", "old", "calm", True, "south"),
    Voice("xdADm9fX0hNasTe0AGW0", "Alex Diachenko", "male", "old", "calm", True),
    Voice("rQOBu7YxCDxGiFdTm28w", "Artem Lebedev", "male", "middle", "lively", True),
    Voice("0BcDz9UPwL3MpsnTeUlO", "Denis", "male", "young", "lively", True),
    Voice("fng3xojnahJ5tKVqrRQJ", "Doc", "male", "old", "calm", True),
    Voice("hpp4J3VqNfWAUOO0d1Us", "Bella", "female", "middle", "calm", False),
    Voice("cgSgspJ2msm6clMCkdW9", "Jessica", "female", "young", "lively", False),
)

_FEMALE = ("женщин", "девушк", "дама", "хозяйк", "владелиц", "представительниц", "она ")
_OLD = ("пожил", "седе", "седо", "седа", "старш", "за пятьдесят", "за сорок",
        "в возрасте", "борода", "бород", "морщин", "ветеран")
_YOUNG = ("молод", "юнош", "парен", "лет двадцат", "лет двадцать", "студент", "начинающ")
_CALM = ("спокойн", "размерен", "вдумчив", "устал", "негромк", "сдержан", "тих")
_LIVELY = ("энергич", "бодр", "заводн", "харизм", "быстр", "живо", "напорист", "улыбч")
# Южная внешность героя — южный говор в голосе. Это прямая просьба заказчика:
# «у бородатого араба такой голос», голос должен совпадать с тем, кого видно.
_SOUTH = ("южн", "кавказ", "восточн", "армян", "азербайдж", "грузин", "араб",
          "дагестан", "чечен", "турецк", "смуглый", "смуглая")

_AGE_ORDER = ("young", "middle", "old")


def _has(text: str, words: tuple[str, ...]) -> bool:
    return any(w in text for w in words)


def traits(description: str) -> tuple[str, str, str, str]:
    """(пол, возраст, темперамент, говор) из словесного описания героя."""
    low = re.sub(r"\s+", " ", (description or "").lower())
    gender = "female" if _has(low, _FEMALE) else "male"

    age = "middle"
    if _has(low, _OLD):
        age = "old"
    elif _has(low, _YOUNG):
        age = "young"
    years = re.search(r"(\d{2})\s*(?:лет|год)", low)
    if years:
        n = int(years.group(1))
        age = "young" if n < 35 else ("middle" if n < 48 else "old")

    tone = "calm" if _has(low, _CALM) else ("lively" if _has(low, _LIVELY) else "middle")
    accent = "south" if _has(low, _SOUTH) else "neutral"
    return gender, age, tone, accent


def _score(voice: Voice, gender: str, age: str, tone: str, accent: str) -> float:
    if voice.gender != gender:
        return -1.0
    gap = abs(_AGE_ORDER.index(voice.age) - _AGE_ORDER.index(age))
    score = 4.0 - gap * 2.0
    if tone in ("calm", "lively") and voice.tone == tone:
        score += 1.5
    if voice.russian:
        score += 3.0
    if voice.accent == accent:
        score += 2.5
    elif voice.accent != "neutral":
        # Говор, которого у героя нет, слышен и мешает — берём только если
        # других вариантов не осталось.
        score -= 2.5
    return score


def cast(description: str, *, avoid: str = "", override: str = "") -> str:
    """Голос под описание героя. `avoid` — голос, уже занятый другим героем."""
    if override:
        return override
    gender, age, tone, accent = traits(description)
    ranked = sorted(
        ((_score(v, gender, age, tone, accent), v) for v in CATALOG),
        key=lambda pair: (-pair[0], pair[1].name),
    )
    ranked = [(s, v) for s, v in ranked if s >= 0]
    if not ranked:                       # пола в каталоге нет — берём хоть что-то русское
        ranked = [(0.0, CATALOG[0])]
    pick = next((v for s, v in ranked if v.voice_id != avoid), ranked[0][1])
    if not pick.russian:
        logger.warning("voices: под «{}» нет русского голоса, беру {} с акцентом",
                       description[:40], pick.name)
    logger.info("voices: {} → {} ({}, {}, {}, говор {})",
                description[:40], pick.name, gender, age, tone, accent)
    return pick.voice_id


def name_of(voice_id: str) -> str:
    return next((v.name for v in CATALOG if v.voice_id == voice_id), voice_id[:8])
