"""Линтер сценария озвучки — проверка ДО генерации аудио.

Идея: вместо того чтобы ловить браки в готовом звуке, заставить сценарий
проходить проверки заранее. На каждом правиле стоит дата или номер задачи —
видно, откуда оно взялось и когда добавлять новое по факту нового брака.

Линтер работает ТОЛЬКО по тексту: без выхода в сеть, без синтеза, без
расшифровки. Это позволяет гонять его в цикле правок сценария и в приёмке
готового задания до того, как оно уйдёт в синтез и сожжёт кредиты.

Чего модуль сознательно НЕ делает:
  · не проверяет ударения — этим занят `app/stress.py` после предобработки;
  · не проверяет числа в падежах — это работа `app/voice_text.py`, линтер
    только предупреждает о потенциально проблемных местах;
  · не спорит со стилистикой («длинное предложение», «канцелярит») — такие
    правила слишком шумные и ломают валидные сценарии.

Каждое новое правило: сначала тест с реальным браком из приёмки, потом код.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

from loguru import logger

# --- Конфиг правил -----------------------------------------------------------

# Запрещённые аббревиатуры и бренды — то, что синтез читает как попало. В
# сценарии должны быть расписаны по буквам или полным словом. Дополнять по
# факту брака из приёмки.
ABBREVIATIONS: dict[str, str] = {
    # «ВТО дороже за килограмм» — синтез читает как слово «вто» (заказчик 07.09).
    "вто": "Вэ-Тэ-О",
}

# Собственные имена брендов компании — пропускаются в E006 (латиница),
# потому что их название не должно искажаться. Это белый список, который
# расширяется по запросу заказчика.
BRAND_NAMES: tuple[str, ...] = (
    # World Tobacc Original — кальянный табак, не сигары. Полное название
    # должно звучать в сценарии «как есть», в speech его произносит диктор.
    "World Tobacc Original",
)

# Предлоги, после которых число должно идти в родительном или дательном
# падеже: «против 43» → «против сорока трёх». Дублируем список из voice_text
# для независимости линтера — lint это взгляд на СЦЕНАРИЙ, а не часть
# пайплайна синтеза, и его хочется запускать даже без voice_text под рукой.
# «по» здесь спорно: требует дательного, но voice_text сейчас всех кладёт в
# родительный — отдельный баг, но warning на него всё равно полезен.
NUMBER_PREPS: tuple[str, ...] = (
    "против", "от", "до", "из", "у", "без", "для", "около", "после",
    "вместо", "кроме", "среди", "свыше", "более", "менее", "больше",
    "меньше", "вокруг", "с", "со", "из-за", "вроде", "порядка",
    "по",
)

# Корни слов, на которых ElevenLabs (Leonid) путает «е» и «и». Полный список —
# в `app/voice_text._HELD_VOWELS`, здесь — корни для грубой проверки.
HELD_VOWEL_ROOTS: tuple[str, ...] = ("смен",)

# Предложение длиннее этого — TTS дышит странно и роняет интонацию. Не ошибка,
# но повод дробить.
MAX_SENTENCE_WORDS = 30

# --- Data --------------------------------------------------------------------


@dataclass(frozen=True)
class Issue:
    """Одна находка линтера. frozen=True чтобы случайно не правили в отчёте."""

    code: str
    severity: str          # "error" | "warning"
    message: str           # человеческое описание
    span: tuple[int, int]  # (start, end) в исходном тексте
    bad: str = ""          # что плохо
    good: str = ""         # предложенная замена, если есть


@dataclass
class Report:
    text: str
    issues: list[Issue] = field(default_factory=list)

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "warning"]

    @property
    def ok(self) -> bool:
        """Сценарий проходит проверку (нет ошибок). Предупреждения — не блок."""
        return not self.errors

    def human(self) -> str:
        if self.ok and not self.warnings:
            return "✓ сценарий чистый"
        header = "ошибки:" if self.errors else "только предупреждения:"
        lines = [header]
        for issue in self.issues:
            mark = "✗" if issue.severity == "error" else "!"
            tail = ""
            if issue.good:
                tail = f" «{issue.bad}» → «{issue.good}»"
            elif issue.bad:
                tail = f" «{issue.bad}»"
            lines.append(f"  {mark} {issue.code} {issue.message}{tail}")
        return "\n".join(lines)

    def fixed(self) -> str:
        """Текст с применёнными автозаменами. Не меняет того, для чего нет .good."""
        fixes = sorted(
            [i for i in self.issues if i.good and i.severity == "error"],
            key=lambda i: i.span[0],
            reverse=True,
        )
        # Схлопываем пересекающиеся правки: если две правки на одно место,
        # применяем только первую (ту, что ближе к концу, т.к. reverse).
        out = self.text
        applied_end = len(out)
        for issue in fixes:
            start, end = issue.span
            if end > applied_end:
                # Пересекается с уже применённой правкой — пропускаем.
                continue
            out = out[:start] + issue.good + out[end:]
            applied_end = start
        return out


# --- Правила -----------------------------------------------------------------

# E001 — запрещённая аббревиатура (ВТО и т.п.).
_ABBR = re.compile(
    r"(?<![А-Яа-яЁёA-Za-z])(" + "|".join(re.escape(k) for k in ABBREVIATIONS) + r")(?![А-Яа-яЁёA-Za-z])",
    re.IGNORECASE,
)


def _check_abbreviations(text: str) -> list[Issue]:
    issues: list[Issue] = []
    for m in _ABBR.finditer(text):
        bad = m.group(0)
        good = ABBREVIATIONS[bad.lower()]
        if bad[:1].isupper():
            good = good[:1].upper() + good[1:]
        issues.append(Issue(
            code="E001",
            severity="error",
            message="запрещённая аббревиатура — писать по буквам или полным словом",
            span=m.span(),
            bad=bad,
            good=good,
        ))
    return issues


# E002 — тире между словами. Голос делает резкую отбивку → обрыв фразы.
_EM_DASH = re.compile(r"\s+([—–])\s+")
_EM_DASH_THIS = re.compile(r"\s+[—–]\s+(это|значит)\b", re.IGNORECASE)


def _check_em_dash(text: str) -> list[Issue]:
    """Тире → запятая или точка. Для « — это» заменяем ВСЁ выражение, иначе
    после автоправки остаётся двойное «это» («. Это» + «это»)."""
    issues: list[Issue] = []
    for m in _EM_DASH.finditer(text):
        start, end = m.span()
        after = text[end:]
        m_after = re.match(r"\s*(это|значит)\b", after, re.IGNORECASE)
        if m_after:
            # Расширяем span на «это» / «значит», чтобы автозамена убрала и его.
            end = end + m_after.end()
            good = f". {m_after.group(1).capitalize()}"
        elif start > 0 and text[start - 1] in ".!?":
            good = " "
        else:
            good = ", "
        issues.append(Issue(
            code="E002",
            severity="error",
            message="тире между словами — синтез делает резкую отбивку и обрыв фразы",
            span=(start, end),
            bad=text[start:end],
            good=good,
        ))
    return issues


# E003 — парные кавычки вокруг слов. Синтез спотыкается и повторяет слово.
_QUOTE = re.compile(r"[«\"„\"]([^\n]{1,60}?)[»\"“”]")


# E011 — двоеточие внутри фразы. Тот же класс, что тире: голос делает на нём
# отбивку. Замер по готовым роликам 29.09 (расшифровка каждой фразы отдельно):
# «Владелец кальянной говорит: дорого» — пауза 0.50с, «Обычный табак: килограмм»
# — 0.42с, «Спросите: что чаще всего» — 0.62с. Три фразы из восьми в одном
# ролике и почти все в другом. Пауза сама по себе не брак на слух, но она рвёт
# предложение для расшифровки: числа разъезжаются на части, и проверки видят
# несуществующий брак. Двоеточие перед перечислением («важнее: стабильность,
# крепость») оставляем — там пауза уместна и по смыслу.
_COLON = re.compile(r"(\w)\s*:\s+(?=[а-яё])")


def _check_colon(text: str) -> list[Issue]:
    """Двоеточие между словами → запятая. Перед перечислением не трогаем."""
    issues: list[Issue] = []
    for m in _COLON.finditer(text):
        # Перечисление узнаём по «или» или по ДВУМ и более запятым до конца
        # предложения: «важнее: стабильность вкуса, крепость или оборачиваемость».
        # Одной запятой мало — «говорит: дорого, никто не будет брать» это не
        # перечисление, а обычная фраза, и отбивка в ней лишняя.
        sentence = re.split(r"[.!?]", text[m.end():], maxsplit=1)[0]
        if re.search(r"\bили\b", sentence) or sentence.count(",") >= 2:
            continue
        issues.append(Issue(
            code="E011",
            severity="error",
            message="двоеточие между словами — синтез делает отбивку и рвёт фразу",
            span=(m.start(1) + 1, m.end()),
            bad=text[m.start(1) + 1:m.end()],
            good=", ",
        ))
    return issues


def _check_quotes(text: str) -> list[Issue]:
    issues: list[Issue] = []
    for m in _QUOTE.finditer(text):
        issues.append(Issue(
            code="E003",
            severity="error",
            message="кавычки вокруг слов — синтез спотыкается и повторяет слово",
            span=m.span(),
            bad=m.group(0),
            good=m.group(1),
        ))
    return issues


# E004 — многоточие. Синтез делает слишком длинную паузу или спотыкается.
_ELLIPSIS = re.compile(r"…|\.\.\.")


def _check_ellipsis(text: str) -> list[Issue]:
    issues: list[Issue] = []
    for m in _ELLIPSIS.finditer(text):
        issues.append(Issue(
            code="E004",
            severity="error",
            message="многоточие — синтез спотыкается, переписать на «, и»/«. »",
            span=m.span(),
            bad=m.group(0),
            good="",
        ))
    return issues


# E005 — математические символы. «+7» допустим, прочие — нет.
_MATH = re.compile(r"(?:[×÷=≠±≤≥])|(?<!\d)\+(?!\d)")


def _check_math(text: str) -> list[Issue]:
    issues: list[Issue] = []
    for m in _MATH.finditer(text):
        issues.append(Issue(
            code="E005",
            severity="error",
            message="мат. символ в нарративе — заменить словом",
            span=m.span(),
            bad=m.group(0),
            good="",
        ))
    return issues


# E006 — латиница в кириллическом тексте (бренды, аббревиатуры).
# Допускаем одиночные буквы (имена типа «S.» — редко, и шумно).
# BRAND_NAMES из белого списка пропускаются — название бренда не должно
# искажаться в speech, даже если это латиница.
_LATIN = re.compile(r"\b[A-Za-z]{2,}\b")
_BRAND_WORDS: set[str] = set()
for _brand in BRAND_NAMES:
    for _w in _brand.split():
        _BRAND_WORDS.add(_w.lower())


def _check_latin(text: str) -> list[Issue]:
    issues: list[Issue] = []
    for m in _LATIN.finditer(text):
        if m.group(0).lower() in _BRAND_WORDS:
            continue
        issues.append(Issue(
            code="E006",
            severity="error",
            message="латинские буквы — расписать кириллицей или русской аббревиатурой",
            span=m.span(),
            bad=m.group(0),
            good="",
        ))
    return issues


# W001 — предлог + цифра. Предобработчик склоняет число, но в сценарии лучше
# держать готовую форму.
_PREP_DIGIT = re.compile(
    r"\b(" + "|".join(re.escape(p) for p in NUMBER_PREPS) + r")\s+(\d+)\b",
    re.IGNORECASE,
)


def _check_prep_digit(text: str) -> list[Issue]:
    issues: list[Issue] = []
    for m in _PREP_DIGIT.finditer(text):
        issues.append(Issue(
            code="W001",
            severity="warning",
            message="предлог + цифра — предобработчик склонит, но лучше словами",
            span=m.span(),
            bad=m.group(0),
        ))
    return issues


# W002 — слово с корнем, на котором ElevenLabs путает «е» и «и».
_HELD = re.compile(r"\b(" + "|".join(HELD_VOWEL_ROOTS) + r")[а-яё]*\b", re.IGNORECASE)


def _check_held_vowels(text: str) -> list[Issue]:
    issues: list[Issue] = []
    for m in _HELD.finditer(text):
        # Уже исправлено — стоит заглавная Е на месте ударной «е» (СмЕна).
        # Раньше я тут проверял `«Е» in word.upper()` — у любого слова с «е»
        # это True, и предупреждение не срабатывало никогда.
        if re.match(r"[Сс]мЕ", m.group(0)):
            continue
        issues.append(Issue(
            code="W002",
            severity="warning",
            message="слово, на котором синтез путает «е»/«и» — заглавная Е помогает",
            span=m.span(),
            bad=m.group(0),
        ))
    return issues


# W003 — слишком длинное предложение.
_SENT = re.compile(r"[^.!?]+[.!?]+", re.DOTALL)


def _check_long_sentence(text: str) -> list[Issue]:
    issues: list[Issue] = []
    for m in _SENT.finditer(text):
        words = m.group(0).split()
        if len(words) > MAX_SENTENCE_WORDS:
            issues.append(Issue(
                code="W003",
                severity="warning",
                message=f"предложение из {len(words)} слов — синтез теряет интонацию",
                span=m.span(),
            ))
    return issues


# W004 — в конце текста нет терминальной пунктуации.
_TERMINAL = re.compile(r"[.!?…]\s*$")


def _check_terminal(text: str) -> list[Issue]:
    if not text.strip():
        return []
    if _TERMINAL.search(text):
        return []
    return [Issue(
        code="W004",
        severity="warning",
        message="нет терминальной пунктуации в конце сценария",
        span=(len(text.rstrip()), len(text.rstrip())),
        bad="",
    )]


# --- Точка входа -------------------------------------------------------------

_RULES: tuple[Callable[[str], list[Issue]], ...] = (
    _check_abbreviations,
    _check_em_dash,
    _check_colon,
    _check_quotes,
    _check_ellipsis,
    _check_math,
    _check_latin,
    _check_prep_digit,
    _check_held_vowels,
    _check_long_sentence,
    _check_terminal,
)


def lint(text: str) -> Report:
    """Полная проверка сценария. Без сетевых вызовов и синтеза.

    Возвращает Report: .ok==True, если нет ошибок (предупреждения не блок).
    """
    if not isinstance(text, str):
        raise TypeError(f"lint ждёт строку, получил {type(text).__name__}")
    issues: list[Issue] = []
    for rule in _RULES:
        try:
            issues.extend(rule(text))
        except Exception as exc:  # noqa: BLE001 — линтер не должен падать
            logger.warning("scenario_lint: правило {} упало ({})",
                           rule.__name__, str(exc)[:120])
    issues.sort(key=lambda i: i.span[0])
    return Report(text=text, issues=issues)
