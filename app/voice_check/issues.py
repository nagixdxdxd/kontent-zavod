"""Типы проблем, которые находит аудитор озвучки.

Зачем dataclass'ы, а не dict'ы: IDE подсказывает поля, pydantic-валидаторы
видят структуру, JSON-сериализация дешевле. Каждая проблема знает где
(start..end в секундах), что именно сломалось (kind) и как это починить
(fix) — фикс пока рекомендательный, а не автоматический.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

# Тип проблемы. Фиксированный набор — GPT-аудитор и валидатор смотрят
# на одно и то же, и любая новая категория добавляется в одном месте.
IssueKind = Literal[
    "stress",      # неправильное ударение в слове
    "break",       # разрыв слова (вставка паузы/слога внутрь)
    "missing",     # слово пропало
    "extra",       # лишнее слово / слог-паразит («АТ», «М»)
    "number",      # число произнесено неправильно
    "wrong_word",  # другое слово вместо нужного
    "pace",        # слишком быстро/медленно (предупреждение)
]


@dataclass
class Issue:
    """Одна проблема в озвучке."""
    kind: IssueKind
    word: str           # слово как в исходном тексте (для stress/wrong_word)
    heard: str = ""     # как прозвучало (для extra/wrong_word)
    start: float = 0.0  # начало в секундах
    end: float = 0.0    # конец в секундах
    detail: str = ""    # свободное пояснение от аудитора
    fix: str = ""       # рекомендация (например, «заменить на 1640»)

    def severity(self) -> int:
        # Чем больше — тем хуже. missing/extra/break → пересъём;
        # stress/wrong_word/number → пересъём; pace → только лог.
        return {
            "missing": 3,
            "extra": 3,
            "break": 3,
            "stress": 2,
            "wrong_word": 3,
            "number": 3,
            "pace": 1,
        }.get(self.kind, 2)

    def is_fatal(self) -> bool:
        """Фатальная = надо переснимать. pace — не фатальная."""
        return self.severity() >= 2


@dataclass
class Report:
    """Отчёт аудитора по одной озвучке."""
    issues: list[Issue] = field(default_factory=list)
    transcript: str = ""         # транскрипт, на которой основан отчёт
    model: str = ""              # какая модель аудировала
    audio_seconds: float = 0.0   # длина аудио в секундах

    @property
    def ok(self) -> bool:
        return not any(i.is_fatal() for i in self.issues)

    @property
    def fatal_count(self) -> int:
        return sum(1 for i in self.issues if i.is_fatal())

    def human(self) -> str:
        if self.ok:
            return "аудит чистый"
        parts = []
        for i in self.issues:
            if not i.is_fatal():
                continue
            loc = f"{i.start:.1f}–{i.end:.1f}с" if i.end > i.start else "?"
            heard = f" → «{i.heard}»" if i.heard else ""
            parts.append(f"[{i.kind}] {loc} «{i.word}»{heard}")
        return "; ".join(parts[:8])

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "fatal_count": self.fatal_count,
            "audio_seconds": round(self.audio_seconds, 2),
            "model": self.model,
            "transcript": self.transcript,
            "issues": [
                {
                    "kind": i.kind,
                    "word": i.word,
                    "heard": i.heard,
                    "start": round(i.start, 2),
                    "end": round(i.end, 2),
                    "detail": i.detail,
                    "fix": i.fix,
                }
                for i in self.issues
            ],
        }
