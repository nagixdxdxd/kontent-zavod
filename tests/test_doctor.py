"""Диагност панели: песочница путей, поиск по коду и агент-цикл с подменённым
клиентом OpenRouter. Сеть и база здесь не нужны — инструменты с файлами
гоняются по временному каталогу, а ответы модели играет заглушка."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.agents import doctor


@pytest.fixture()
def project(tmp_path, monkeypatch):
    """Мини-проект: пара файлов, секрет и «тяжёлый» каталог.

    Заодно обнуляет точку отката и глушит docker: тесты не должны трогать ни
    настоящий демон, ни перезапуск контейнеров.
    """
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "main.py").write_text(
        "import os\n\n\ndef run():\n    return os.environ.get('POLL_TIMEOUT')\n",
        encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (tmp_path / "test_output").mkdir()
    (tmp_path / "test_output" / "junk.py").write_text("POLL_TIMEOUT = 999\n", encoding="utf-8")
    monkeypatch.setattr(doctor, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(doctor, "_BASELINE", None)
    monkeypatch.setattr(doctor.settings, "doctor_allow_write", True)

    async def _no_restart(service):
        return f"stub restart {service}"

    monkeypatch.setattr(doctor, "_docker_restart", _no_restart)
    monkeypatch.setattr(doctor, "_schedule_app_restart", lambda: "stub app restart")
    return tmp_path


def test_read_file_numbers_lines(project):
    out = doctor._tool_read_file("app/main.py")
    assert "1|" in out and "POLL_TIMEOUT" in out


def test_read_file_blocks_traversal_and_secrets(project):
    with pytest.raises(ValueError):
        doctor._safe_path("../outside.py")
    with pytest.raises(ValueError):
        doctor._safe_path(".env")
    with pytest.raises(ValueError):
        doctor._safe_path("cert/server.pem")


def test_read_file_missing_returns_message(project):
    assert "нет такого файла" in doctor._tool_read_file("app/nope.py")


def test_search_code_finds_and_skips_junk_dirs(project):
    out = doctor._tool_search_code("POLL_TIMEOUT")
    assert "app/main.py" in out
    # test_output — мусорный каталог артефактов, в выдачу не попадает.
    assert "junk.py" not in out


def test_search_code_bad_regex(project):
    assert "плохое регулярное" in doctor._tool_search_code("([а-я")


def test_sanitize_history_caps_and_drops_images():
    history = [
        {"role": "user", "content": [{"type": "text", "text": "x"}]},   # блок-картинка
        {"role": "assistant", "content": "ответ"},
        {"role": "system", "content": "просочился системный"},           # лишняя роль
        {"role": "user", "content": "вопрос"},
    ]
    out = doctor._sanitize_history(history)
    assert out == [
        {"role": "assistant", "content": "ответ"},
        {"role": "user", "content": "вопрос"},
    ]


# ---------- агент-цикл с заглушкой OpenRouter ----------

def _msg(content=None, tool_calls=None):
    return SimpleNamespace(content=content, tool_calls=tool_calls)


def _tool_call(name: str, args: dict, call_id: str = "c1"):
    fn = SimpleNamespace(name=name, arguments=json.dumps(args))
    return SimpleNamespace(id=call_id, function=fn, model_dump=lambda: {
        "id": call_id, "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    })


class _FakeCompletions:
    """Первый вызов просит read_file, второй отвечает текстом."""

    def __init__(self):
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if len(self.calls) == 1:
            return SimpleNamespace(choices=[SimpleNamespace(
                message=_msg(tool_calls=[_tool_call("read_file", {"path": "app/main.py"})]))])
        return SimpleNamespace(choices=[SimpleNamespace(
            message=_msg(content="Причина: POLL_TIMEOUT пуст."))])


class _FakeClient:
    def __init__(self):
        self.chat = SimpleNamespace(completions=_FakeCompletions())


async def test_diagnose_runs_tool_then_answers(project, monkeypatch):
    monkeypatch.setattr(doctor.settings, "openrouter_api_key", "sk-test")
    client = _FakeClient()
    result = await doctor.diagnose("почему падает воркер?", client=client)
    assert result["answer"] == "Причина: POLL_TIMEOUT пуст."
    assert result["tools"] == ["read_file"]
    # Модель реально получила результат инструмента до финального ответа.
    tool_msgs = [m for m in client.chat.completions.calls[-1]["messages"]
                 if m.get("role") == "tool"]
    assert tool_msgs and "POLL_TIMEOUT" in tool_msgs[0]["content"]


async def test_diagnose_without_key_refuses(monkeypatch):
    monkeypatch.setattr(doctor.settings, "openrouter_api_key", "")
    with pytest.raises(RuntimeError, match="OPENROUTER_API_KEY"):
        await doctor.diagnose("пинг", client=_FakeClient())


async def test_diagnose_attaches_images(project, monkeypatch):
    monkeypatch.setattr(doctor.settings, "openrouter_api_key", "sk-test")

    class _NoToolCompletions:
        def __init__(self):
            self.calls = []

        async def create(self, **kwargs):
            self.calls.append(kwargs)
            return SimpleNamespace(choices=[SimpleNamespace(
                message=_msg(content="на скрине таймаут клинга"))])

    client = SimpleNamespace(chat=SimpleNamespace(completions=_NoToolCompletions()))
    result = await doctor.diagnose(
        "что на скрине?", images=[(b"\xff\xd8\xff", "image/jpeg")], client=client)
    assert result["answer"] == "на скрине таймаут клинга"
    content = client.chat.completions.calls[0]["messages"][-1]["content"]
    kinds = [block["type"] for block in content]
    assert kinds == ["text", "image_url"]
    assert content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


# ---------- инструменты починки ----------

async def test_apply_fix_edits_and_snapshots(project):
    out = await doctor._tool_apply_fix(
        "app/main.py",
        "return os.environ.get('POLL_TIMEOUT')",
        "return os.environ.get('POLL_TIMEOUT', '1800')",
    )
    assert "обновлён" in out
    assert "POLL_TIMEOUT', '1800'" in (project / "app" / "main.py").read_text()
    # Перед правкой сделан git-снапшот: репозиторий появился на лету.
    assert (project / ".git").is_dir()
    assert doctor._BASELINE


async def test_apply_fix_requires_unique_match(project):
    out = await doctor._tool_apply_fix("app/main.py", "o", "x")
    assert "встречается" in out
    out = await doctor._tool_apply_fix("app/main.py", "нет такого куска", "x")
    assert "не найден" in out


async def test_apply_fix_blocks_deploy_and_secrets(project):
    assert "не правим" in await doctor._tool_apply_fix("docker-compose.yml", "a", "b")
    assert "не правим" in await doctor._tool_apply_fix("alembic/env.py", "a", "b")
    # Секреты режет ещё песочница путей, до проверки на запись.
    assert "секретами" in await doctor._tool_apply_fix(".env", "SECRET=1", "SECRET=2")


async def test_rollback_restores_original(project):
    before = (project / "app" / "main.py").read_text()
    await doctor._tool_apply_fix("app/main.py", "POLL_TIMEOUT')", "CHANGED')")
    assert "CHANGED" in (project / "app" / "main.py").read_text()
    out = await doctor._tool_rollback()
    assert "Откатил" in out
    assert (project / "app" / "main.py").read_text() == before


async def test_rollback_without_snapshot(project):
    assert "не было" in await doctor._tool_rollback()


async def test_write_tools_hidden_when_disabled(project, monkeypatch):
    monkeypatch.setattr(doctor.settings, "doctor_allow_write", False)
    names = {t["function"]["name"] for t in doctor._active_tools()}
    assert "apply_fix" not in names and "read_file" in names
    # И в обход списка инструментов вызов тоже отклоняется.
    assert "выключены" in await doctor._run_tool("apply_fix", {"path": "app/main.py",
                                                             "old": "a", "new": "b"})


async def test_write_tools_listed_when_enabled(project):
    names = {t["function"]["name"] for t in doctor._active_tools()}
    assert {"apply_fix", "run_tests", "restart_service", "rollback_fix", "show_diff"} <= names


async def test_restart_service_validates_name(project):
    assert "только app или worker" in await doctor._tool_restart_service("postgres")
    assert "stub restart worker" == await doctor._tool_restart_service("worker")
    assert "stub app restart" == await doctor._tool_restart_service("app")
