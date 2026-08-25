"""Отбор дублей: что из сырого материала вообще не должно попасть в урок.

Очистка (`clean.py`) режет паузы и междометия — она работает с формой речи.
Здесь решение принимается по смыслу: брошенная фраза, третий заход на ту же
мысль, реплика в сторону оператора. Порогом тишины это не ловится.

Этап идёт до очистки: отсюда выходит урезанная расшифровка, дальше конвейер
работает с ней как с обычным исходником.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from loguru import logger

from app.agents._utils import load_prompt, parse_llm_json
from app.agents.llm import complete
from app.integrations.whisper import Segment, Transcript, Word

_PROMPT = load_prompt("takes")

# Реплики режутся по паузе и по концу фразы. Только по паузе получается
# слишком крупно: в один кусок попадает и содержание, и обрыв рядом с ним,
# и решение «выбросить» уносит нужное вместе с мусором.
_UNIT_GAP_SEC = 0.45
_SENTENCE_END = (".", "!", "?", "…")
_BATCH = 80
# Предохранитель: столько речи модель выбросить не может — скорее всего она
# ошиблась, а не спикер записал два часа брака.
_MAX_DROP_RATIO = 0.5

CATEGORIES = {"meta", "false_start", "retake", "offtopic"}


@dataclass
class Unit:
    idx: int
    start: float
    end: float
    text: str
    words: list[Word] = field(default_factory=list)

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


@dataclass
class TakeSelection:
    units: list[Unit]
    dropped: dict[int, str]
    transcript: Transcript

    @property
    def dropped_duration(self) -> float:
        return sum(u.duration for u in self.units if u.idx in self.dropped)

    @property
    def by_category(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for cat in self.dropped.values():
            out[cat] = out.get(cat, 0) + 1
        return out


def split_units(transcript: Transcript, *, gap_sec: float = _UNIT_GAP_SEC) -> list[Unit]:
    words = [w for w in transcript.words if w.end > w.start and w.text.strip()]
    if not words:
        return []
    groups: list[list[Word]] = [[words[0]]]
    for prev, cur in zip(words, words[1:], strict=False):
        ends_sentence = prev.text.rstrip().endswith(_SENTENCE_END)
        if cur.start - prev.end >= gap_sec or ends_sentence:
            groups.append([cur])
        else:
            groups[-1].append(cur)
    # Односложные обрывки склеиваем с соседом: «А,» отдельной репликой только
    # засоряет список, решать по нему нечего.
    merged: list[list[Word]] = []
    for g in groups:
        if merged and len(g) == 1 and len(g[0].text.strip(" .,!?—-")) <= 2:
            merged[-1].extend(g)
        else:
            merged.append(g)
    groups = merged
    return [
        Unit(
            idx=i,
            start=g[0].start,
            end=g[-1].end,
            text=" ".join(w.text for w in g).strip(),
            words=g,
        )
        for i, g in enumerate(groups)
    ]


def _render(units: list[Unit]) -> str:
    return "\n".join(f"[{u.idx}] ({u.start:.1f}–{u.end:.1f}) {u.text}" for u in units)


async def _ask(units: list[Unit]) -> dict[int, str]:
    raw = await complete(_PROMPT.format(units=_render(units)), max_tokens=2000)
    data = parse_llm_json(raw)
    items = data.get("drop") if isinstance(data, dict) else data
    known = {u.idx for u in units}
    out: dict[int, str] = {}
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        try:
            idx = int(item["id"])
        except (KeyError, TypeError, ValueError):
            continue
        cat = str(item.get("cat") or "").strip()
        if idx in known:
            out[idx] = cat if cat in CATEGORIES else "other"
    return out


def _apply(transcript: Transcript, units: list[Unit], dropped: dict[int, str]) -> Transcript:
    kept_words: list[Word] = []
    for unit in units:
        if unit.idx not in dropped:
            kept_words.extend(unit.words)
    if not kept_words:
        return transcript
    text = " ".join(u.text for u in units if u.idx not in dropped)
    segment = Segment(text=text, start=kept_words[0].start, end=kept_words[-1].end, words=kept_words)
    return Transcript(text=text, segments=[segment])


async def select(transcript: Transcript) -> TakeSelection:
    units = split_units(transcript)
    if not units:
        return TakeSelection(units=[], dropped={}, transcript=transcript)

    dropped: dict[int, str] = {}
    for i in range(0, len(units), _BATCH):
        batch = units[i : i + _BATCH]
        try:
            dropped.update(await _ask(batch))
        except Exception as exc:
            logger.warning("takes.select: батч {}–{} не разобран: {}", batch[0].idx, batch[-1].idx, exc)

    total = sum(u.duration for u in units) or 1.0
    dropped_sec = sum(u.duration for u in units if u.idx in dropped)

    if dropped_sec / total > _MAX_DROP_RATIO:
        # Чаще всего перебор даёт `retake` — модель принимает развитие мысли
        # за повтор. Снимаем сначала его, и только потом сдаёмся целиком.
        retakes = {k for k, v in dropped.items() if v == "retake"}
        logger.warning(
            "takes.select: предложено выбросить {:.0f}% речи — снимаю {} пометок retake",
            dropped_sec / total * 100, len(retakes),
        )
        dropped = {k: v for k, v in dropped.items() if k not in retakes}
        dropped_sec = sum(u.duration for u in units if u.idx in dropped)
        if dropped_sec / total > _MAX_DROP_RATIO:
            logger.warning(
                "takes.select: всё ещё {:.0f}% — отбор дублей отменён целиком, материал идёт как есть",
                dropped_sec / total * 100,
            )
            dropped = {}

    result = TakeSelection(units=units, dropped=dropped, transcript=_apply(transcript, units, dropped))
    if dropped:
        logger.info(
            "takes.select: {} реплик из {} на выброс ({:.1f}s), по категориям: {}",
            len(dropped), len(units), result.dropped_duration,
            ", ".join(f"{k}={v}" for k, v in sorted(result.by_category.items())),
        )
        for unit in units:
            if unit.idx in dropped:
                logger.debug(
                    "takes.select: [{}] {} — «{}»",
                    dropped[unit.idx], f"{unit.start:.1f}–{unit.end:.1f}", unit.text[:80],
                )
    else:
        logger.info("takes.select: {} реплик, на выброс ничего", len(units))
    return result
