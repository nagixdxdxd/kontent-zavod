"""Мастер /new: заголовок → выбор формата → содержание.

Проверяем именно порядок шагов и то, что выбранный формат доезжает до данных
состояния: без него задача ушла бы в работу неизвестно каким конвейером.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from app.bot.handlers.new_task import NewTaskFSM, fsm_format, fsm_title
from app.bot.keyboards import NewFormatCallback
from app.db.models import VideoFormat


@dataclass
class FakeMessage:
    text: str = ""
    answers: list[str] = field(default_factory=list)

    async def answer(self, text: str, **kw) -> None:
        self.answers.append(text)

    async def edit_text(self, text: str, **kw) -> None:
        self.answers.append(text)


@dataclass
class FakeQuery:
    message: FakeMessage
    answered: list[str] = field(default_factory=list)

    async def answer(self, text: str = "", **kw) -> None:
        self.answered.append(text)


def _state() -> FSMContext:
    return FSMContext(
        storage=MemoryStorage(),
        key=StorageKey(bot_id=1, chat_id=1, user_id=1),
    )


def test_title_step_asks_for_format():
    async def run():
        state = _state()
        msg = FakeMessage(text="Возражение про цену")
        await fsm_title(msg, state)
        assert await state.get_state() == NewTaskFSM.waiting_format.state
        assert (await state.get_data())["title"] == "Возражение про цену"
        assert "форматом" in msg.answers[-1].lower()

    asyncio.run(run())


def test_empty_title_keeps_the_step():
    async def run():
        state = _state()
        await state.set_state(NewTaskFSM.waiting_title)
        msg = FakeMessage(text="   ")
        await fsm_title(msg, state)
        assert await state.get_state() == NewTaskFSM.waiting_title.state

    asyncio.run(run())


def test_format_choice_moves_to_content_and_is_remembered():
    async def run():
        state = _state()
        await state.update_data(title="Тема")
        await state.set_state(NewTaskFSM.waiting_format)
        query = FakeQuery(message=FakeMessage())
        await fsm_format(query, NewFormatCallback(video_format="dialog"), state)

        assert await state.get_state() == NewTaskFSM.waiting_content.state
        assert (await state.get_data())["video_format"] == VideoFormat.dialog.value
        assert "Диалог" in query.message.answers[-1]

    asyncio.run(run())


def test_unknown_format_does_not_advance():
    async def run():
        state = _state()
        await state.set_state(NewTaskFSM.waiting_format)
        query = FakeQuery(message=FakeMessage())
        await fsm_format(query, NewFormatCallback(video_format="cartoon"), state)
        assert await state.get_state() == NewTaskFSM.waiting_format.state

    asyncio.run(run())


def test_stage_ticks_reflect_what_is_done():
    """Галочки в /status: сделанное — ✅, текущее — ⏳, остальное — пусто.

    На созвоне команда `/status` не отвечала ничем полезным, и никто не понимал,
    на каком этапе задача. Теперь этапы считаются по записям в базе.
    """
    from app.bot.handlers.status import _progress_lines
    from app.db.models import AssetKind, TaskStatus

    lines = _progress_lines(
        {AssetKind.script: 1, AssetKind.voice: 1, AssetKind.broll: 4},
        TaskStatus.in_progress,
    )
    assert lines[0].startswith("✅") and "Сценарий" in lines[0]
    assert lines[2].startswith("✅") and "· 4" in lines[2], lines[2]
    assert lines[3].startswith("⏳"), lines[3]      # идёт следующий незакрытый этап
    assert lines[4].startswith("▫️"), lines[4]

    done = _progress_lines({k: 1 for _, k in __import__(
        "app.bot.handlers.status", fromlist=["_STAGES"])._STAGES}, TaskStatus.review)
    assert all(line.startswith("✅") for line in done)


def test_failed_task_has_no_running_stage():
    from app.bot.handlers.status import _progress_lines
    from app.db.models import AssetKind, TaskStatus

    lines = _progress_lines({AssetKind.script: 1}, TaskStatus.failed)
    assert not any(line.startswith("⏳") for line in lines)


def test_stage_is_announced_once(monkeypatch):
    """Про пройденный этап человеку пишем ОДИН раз.

    Незавершённую задачу очередь возвращает воркеру после перезапуска, и он
    проходит начало заново по кэшу. Без этой проверки заказчик получает те же
    строки по второму кругу — так и случилось на живом прогоне.
    """
    import asyncio

    from app.db.models import AssetKind
    from app.pipelines import status as st

    said: list[str] = []
    rows: list[str] = []

    class FakeSession:
        def add(self, obj):
            rows.append(obj.s3_key)

        async def execute(self, _q):
            class R:
                @staticmethod
                def scalar_one_or_none():
                    return 1 if rows else None
            return R()

    class FakeCtx:
        async def __aenter__(self):
            return FakeSession()

        async def __aexit__(self, *a):
            return False

    async def fake_notify(_task_id, text):
        said.append(text)

    monkeypatch.setattr(st, "get_session", lambda: FakeCtx())
    monkeypatch.setattr(st, "notify", fake_notify)

    async def run():
        for _ in range(3):      # три прохода по одному и тому же этапу
            await st.mark(7, AssetKind.script, "/work/shots.json", say="Сценарий готов")

    asyncio.run(run())
    assert said == ["Сценарий готов"], said
    assert rows == ["/work/shots.json"], rows


def test_script_text_shows_narration_and_product_marks():
    """Автор должен увидеть в боте сам текст, а не «сценарий готов»."""
    from app.agents.story import Shot
    from app.pipelines.story import story_script_text

    text = story_script_text([
        Shot(idx=0, text="Первый кусок закадра.", image="i", motion="m"),
        Shot(idx=1, text="Второй, с товаром.", image="i", motion="m", product=True),
    ])
    assert "Первый кусок закадра." in text
    assert "🛍" in text and "Второй, с товаром." in text
    assert "2 планов" in text


def test_dialog_script_text_names_speakers():
    from app.agents.dialog import Turn
    from app.pipelines.dialog import dialog_script_text

    text = dialog_script_text([
        Turn(idx=0, who="owner", text="Дорого.", mood="m"),
        Turn(idx=1, who="manager", text="Считаем маржу.", mood="m"),
    ])
    assert "Владелец" in text and "Дорого." in text
    assert "Представитель" in text and "Считаем маржу." in text


def test_rework_wipes_the_saved_plan(tmp_path, monkeypatch):
    """Замечания без удаления плана не сработают: он берётся с диска как есть."""
    from app.bot.handlers import script_review as sr

    monkeypatch.setattr(sr, "WORK_ROOT", tmp_path)
    (tmp_path / "story_5").mkdir()
    plan = tmp_path / "story_5" / "shots.json"
    plan.write_text("[]", "utf-8")

    for p in sr._plan_files(5):
        p.unlink(missing_ok=True)
    assert not plan.exists()


def test_answers_are_glued_to_the_brief():
    """Ответы сотрудника должны попасть в задание парами вопрос-ответ.

    Иначе сценарист их не увидит и снова напишет общий рассказ о бренде —
    ровно это и случилось на задании из трёх слов «не продал товар».
    """
    from app.agents.clarify import merge_answers

    merged = merge_answers(
        "не продал товар",
        ["Что за заведение?", "Что ответил клиент?"],
        "лаундж на 40 мест, сказал что дорого",
    )
    assert "не продал товар" in merged
    assert "Что за заведение?" in merged and "Что ответил клиент?" in merged
    assert "лаундж на 40 мест" in merged


def test_empty_brief_always_gets_a_question():
    import asyncio

    from app.agents.clarify import clarifying_questions

    assert asyncio.run(clarifying_questions("   "))


def test_thin_brief_asks_even_if_model_says_enough(monkeypatch):
    """Модель иногда говорит «хватит» на трёх словах — не верим ей на слово."""
    import asyncio

    from app.agents import clarify

    async def fake_complete(_prompt, **_kw):
        return '{"enough": true, "questions": ["Что за клиент?"]}'

    monkeypatch.setattr(clarify, "complete", fake_complete)
    monkeypatch.setattr(clarify, "build_for_brief", lambda b: "ctx")

    assert asyncio.run(clarify.clarifying_questions("не продал товар")) == ["Что за клиент?"]
    # А на подробном задании соглашаемся и не мучаем человека вопросами.
    long_brief = "я не смог продать табак вэ-тэ-о владельцу лаунджа, он сказал что дорого " * 2
    assert asyncio.run(clarify.clarifying_questions(long_brief)) == []


def test_counter_question_is_told_apart_from_an_answer():
    """Встречный вопрос сотрудника нельзя пришивать к заданию как ответ.

    Заказчик просил вопросы «в обе стороны»: если человек не знает ответа, он
    спрашивает сам, и бот отвечает по базе знаний.
    """
    from app.agents.answer import looks_like_question

    for asking in ("а сколько ферментаций проходит лист?",
                   "не знаю, где его производят",
                   "напомни линейки",
                   "Что такое Ультимейт Органик?"):
        assert looks_like_question(asking), asking

    for answering in ("лаундж на сорок мест, сказал что дорого",
                      "он ушёл к конкуренту",
                      "на этапе цены"):
        assert not looks_like_question(answering), answering
