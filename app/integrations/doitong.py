"""Агент к Doitong через живую сессию браузера.

Публичного API у Doitong нет: ключ открывает ровно три эндпоинта
(`shortVideoCreate`, `availableVoices`, `account`) — коробочное слайдшоу, не наш
формат. Зато внутренний GraphQL их веб-приложения умеет всё нужное:
omni-human, липсинк, i2v, аплоад файлов. Туда и ходим — тем же способом, что и
их фронт: POST на `/graphql` из контекста страницы, авторизация берётся из cookie
постоянного профиля Chrome.

Ходим по GraphQL, а не по кнопкам: вёрстка переживает редизайн, имена мутаций —
нет. Контракт снят интроспекцией живой схемы и проверяется командой `doctor`.

    python -m app.integrations.doitong login    # один раз: вручную войти
    python -m app.integrations.doitong doctor   # сверить контракт, без трат
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import mimetypes
import sys
from pathlib import Path
from typing import Any

from loguru import logger
from playwright.async_api import BrowserContext, Page, async_playwright
from playwright.async_api import Error as PlaywrightError

from app.config import settings


class DoitongError(RuntimeError):
    pass


class DoitongAuthError(DoitongError):
    """Сессия протухла — нужен ручной вход через `login`."""


class DoitongTransportError(DoitongError):
    """Сеть или 5xx — единственное, что имеет смысл повторять."""


class DoitongBusyError(DoitongTransportError):
    """Провайдер отбил задачу по своей загрузке.

    Проверено: кредиты за такой отказ НЕ списываются, поэтому повтор бесплатен
    и обязателен — иначе один занятый пул убивает весь последовательный прогон.
    """


_BUSY_MARKS = ("concurrency limit", "try later", "rate limit", "too many requests")


_POLL_EVERY = 6.0
_POLL_LIMIT = 1800.0

_GQL_JS = """
async ({query, variables}) => {
  const r = await fetch('/graphql', {
    method: 'POST',
    headers: {'content-type': 'application/json'},
    body: JSON.stringify({query, variables}),
  });
  return {status: r.status, body: await r.text()};
}
"""

_UPLOAD_JS = """
async ({query, variables, b64, filename, contentType}) => {
  const bin = atob(b64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  const fd = new FormData();
  fd.append('operations', JSON.stringify({query, variables}));
  fd.append('map', JSON.stringify({'0': ['variables.input.file']}));
  fd.append('0', new File([bytes], filename, {type: contentType}));
  const r = await fetch('/graphql', {method: 'POST', body: fd});
  return {status: r.status, body: await r.text()};
}
"""

_UPLOAD = """
mutation UniversalUpload($input: UniversalUploadInput!) {
  universalUpload(input: $input) {
    fileUrl cloudfrontUrl s3Url filename contentType size duration errors
  }
}
"""

_AUDIO_UPLOAD = """
mutation AudioUpload($input: AudioUploadInput!) {
  audioUpload(input: $input) { errors audio { id } }
}
"""

_IMAGE_UPLOAD = """
mutation ImageUpload($input: ImageUploadInput!) {
  imageUpload(input: $input) { errors response { id } }
}
"""

_LIPSYNC = """
mutation Lipsync($input: LipsyncMonologueCreateInput!) {
  lipsyncMonologueCreate(input: $input) {
    errors
    monologue { id status creditCost provider }
  }
}
"""

_OMNIHUMAN = """
mutation Omnihuman($input: ByteplusOmnihumanCreateInput!) {
  byteplusOmnihumanCreate(input: $input) {
    success
    errors
    lipsyncMonologue { id status creditCost provider }
  }
}
"""

_MONOLOGUE = """
query Monologue($id: ID!) {
  lipsyncMonologue(id: $id) {
    id status videoUrl s3Url duration creditCost videoWidth videoHeight errorMessage
  }
}
"""

_IMAGE = """
mutation Nano($input: NanoBananaProGenerateAsyncInput!) {
  nanoBananaProGenerateAsync(input: $input) {
    errors
    response { id status }
  }
}
"""

_PICTURE = """
query Picture($id: ID!) {
  videoPicture(id: $id) {
    id status url bestUrl cloudFrontUrl width height creditCost errorMessage
  }
}
"""

_ACCOUNT = "{ account { id email credits } }"

# Статусы приходят строками и в разном регистре; список снят с живых прогонов.
_DONE = {"completed", "succeeded", "success", "ready", "finished"}
_FAILED = {"failed", "error", "cancelled", "canceled"}


class Doitong:
    """Одна живая вкладка Doitong. Использовать как асинхронный контекст."""

    def __init__(self, headless: bool = True) -> None:
        self._headless = headless
        self._pw = None
        self._ctx: BrowserContext | None = None
        self._page: Page | None = None

    async def __aenter__(self) -> Doitong:
        profile = Path(settings.doitong_profile_dir).expanduser().resolve()
        profile.mkdir(parents=True, exist_ok=True)
        self._pw = await async_playwright().start()
        # Свои сборки Chromium у Playwright может быть не докачаны, а системный
        # Chrome заодно меньше похож на бота при входе через Google.
        self._ctx = await self._pw.chromium.launch_persistent_context(
            str(profile), headless=self._headless, channel="chrome",
            viewport={"width": 1440, "height": 900},
        )
        self._page = self._ctx.pages[0] if self._ctx.pages else await self._ctx.new_page()
        await self._page.goto(f"{settings.doitong_base_url}/create/dashboard",
                              wait_until="domcontentloaded")
        return self

    async def __aexit__(self, *exc: Any) -> None:
        if self._ctx:
            await self._ctx.close()
        if self._pw:
            await self._pw.stop()

    # ------------------------------------------------------------ транспорт

    async def _evaluate(self, js: str, arg: dict, tries: int = 5) -> dict:
        """Запрос из контекста страницы с повторами.

        Обрыв сети внутри страницы прилетает как `TypeError: Failed to fetch` и
        роняет весь прогон на ровном месте — за один диалог это стоило шести
        оплаченных реплик. Вкладку после обрыва перезагружаем: она могла умереть.
        """
        last: Exception | None = None
        for attempt in range(1, tries + 1):
            try:
                return await self._page.evaluate(js, arg)
            except PlaywrightError as exc:
                last = exc
                if attempt == tries:
                    break
                pause = min(30, 5 * attempt)
                logger.warning("doitong: обрыв в браузере ({}) — повтор {}/{} через {}с",
                               str(exc)[:80], attempt + 1, tries, pause)
                await asyncio.sleep(pause)
                with contextlib.suppress(PlaywrightError):
                    await self._page.goto(f"{settings.doitong_base_url}/create/dashboard",
                                          wait_until="domcontentloaded")
        raise DoitongTransportError(f"браузер не отдал ответ за {tries} попыток: {last}")

    async def gql(self, query: str, variables: dict | None = None, tries: int = 5) -> dict:
        last: Exception | None = None
        for attempt in range(1, tries + 1):
            res = await self._evaluate(_GQL_JS, {"query": query,
                                                 "variables": variables or {}})
            try:
                return self._unwrap(res)
            except DoitongTransportError as exc:
                # Ошибку схемы или отказ сервиса повторять нельзя: мутация могла
                # уже списать кредиты, а неверное поле от повтора не исправится.
                last = exc
                if attempt == tries:
                    break
                pause = min(30, 3 * attempt)
                logger.warning("doitong: {} — повтор {}/{} через {}с",
                               str(exc)[:120], attempt + 1, tries, pause)
                await asyncio.sleep(pause)
        raise DoitongError(f"не удалось за {tries} попыток: {last}")

    @staticmethod
    def _unwrap(res: dict) -> dict:
        body = res.get("body") or ""
        status = res.get("status")
        if status != 200:
            error = DoitongTransportError if status and status >= 500 else DoitongError
            raise error(f"HTTP {status}: {body[:200]}")
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            raise DoitongTransportError(f"ответ не JSON: {body[:200]}") from None
        if data.get("errors"):
            msg = json.dumps(data["errors"], ensure_ascii=False)[:300]
            if "must be logged in" in msg:
                raise DoitongAuthError(
                    "сессия протухла — запусти `python -m app.integrations.doitong login`")
            raise DoitongError(msg)
        return data.get("data") or {}

    # -------------------------------------------------------------- счёт

    async def credits(self) -> int:
        data = await self.gql(_ACCOUNT)
        return int((data.get("account") or {}).get("credits") or 0)

    # ------------------------------------------------------------ аплоад

    async def upload(self, path: Path, purpose: str = "general") -> str:
        """Заливает локальный файл и возвращает публичный URL."""
        path = Path(path)
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        payload = base64.b64encode(path.read_bytes()).decode()
        variables = {"input": {"file": None, "title": path.stem, "purpose": purpose}}
        res = await self._evaluate(_UPLOAD_JS, {
            "query": _UPLOAD, "variables": variables, "b64": payload,
            "filename": path.name, "contentType": content_type,
        })
        node = self._unwrap(res).get("universalUpload") or {}
        if node.get("errors"):
            raise DoitongError(f"аплоад {path.name}: {node['errors']}")
        url = node.get("cloudfrontUrl") or node.get("fileUrl") or node.get("s3Url")
        if not url:
            raise DoitongError(f"аплоад {path.name}: ответ без URL — {json.dumps(node)[:200]}")
        logger.info("doitong.upload: {} ({} байт) → {}", path.name, node.get("size"), url)
        return url

    # ------------------------------------------------------------ картинки

    async def image(self, prompt: str, aspect: str = "16:9", resolution: str = "2K",
                    count: int = 1, refs: list[str] | None = None) -> list[str]:
        """Ставит генерацию кадра (nano-banana-pro). Возвращает id картинок."""
        payload: dict[str, Any] = {"prompt": prompt, "aspectRatio": aspect,
                                   "resolution": resolution, "numImages": count}
        if refs:
            payload["referenceImageUrls"] = refs
        data = await self.gql(_IMAGE, {"input": payload})
        node = data.get("nanoBananaProGenerateAsync") or {}
        if node.get("errors"):
            raise DoitongError(f"image: {node['errors']}")
        got = node.get("response") or []
        got = got if isinstance(got, list) else [got]
        ids = [g["id"] for g in got if g and g.get("id")]
        if not ids:
            raise DoitongError(f"image: ответ без id — {json.dumps(node)[:200]}")
        logger.info("doitong.image: {} шт → {}", len(ids), ", ".join(ids))
        return ids

    async def wait_picture(self, picture_id: str) -> dict:
        waited = 0.0
        while waited < _POLL_LIMIT:
            node = (await self.gql(_PICTURE, {"id": picture_id})).get("videoPicture") or {}
            status = (node.get("status") or "").lower()
            if status in _FAILED:
                raise DoitongError(f"{picture_id}: {status} {node.get('errorMessage') or ''}")
            url = node.get("bestUrl") or node.get("cloudFrontUrl") or node.get("url")
            if url and (status in _DONE or not status):
                return node | {"_url": url}
            await asyncio.sleep(_POLL_EVERY)
            waited += _POLL_EVERY
        raise DoitongError(f"{picture_id}: картинка не готова за {_POLL_LIMIT:.0f}с")

    async def upload_audio(self, path: Path) -> str:
        """Липсинк принимает id залитого аудио, а не URL — заливаем отдельной мутацией."""
        path = Path(path)
        payload = base64.b64encode(path.read_bytes()).decode()
        variables = {"input": {"file": None, "title": path.stem, "userUpload": True}}
        res = await self._evaluate(_UPLOAD_JS, {
            "query": _AUDIO_UPLOAD, "variables": variables, "b64": payload,
            "filename": path.name, "contentType": "audio/wav",
        })
        node = self._unwrap(res).get("audioUpload") or {}
        if node.get("errors"):
            raise DoitongError(f"аплоад аудио {path.name}: {node['errors']}")
        audio = node.get("audio") or {}
        if not audio.get("id"):
            raise DoitongError(f"аплоад аудио: ответ без id — {json.dumps(node)[:200]}")
        logger.info("doitong.upload_audio: {} → {}", path.name, audio["id"])
        return audio["id"]

    async def upload_image_id(self, path: Path) -> str:
        """Липсинк требует imageId даже когда подаёшь готовое видео."""
        path = Path(path)
        payload = base64.b64encode(path.read_bytes()).decode()
        variables = {"input": {"file": None, "title": path.stem, "userUpload": True}}
        res = await self._evaluate(_UPLOAD_JS, {
            "query": _IMAGE_UPLOAD, "variables": variables, "b64": payload,
            "filename": path.name, "contentType": "image/png",
        })
        node = self._unwrap(res).get("imageUpload") or {}
        if node.get("errors"):
            raise DoitongError(f"аплоад картинки {path.name}: {node['errors']}")
        pic = node.get("response") or {}
        if not pic.get("id"):
            raise DoitongError(f"аплоад картинки: ответ без id — {json.dumps(node)[:200]}")
        logger.info("doitong.upload_image_id: {} → {}", path.name, pic["id"])
        return pic["id"]

    async def lipsync(self, video_url: str, audio_id: str, image_id: str = "",
                      provider: str = "",
                      sync_model: str = "") -> str:
        """Липсинк поверх ГОТОВОГО видео. Возвращает id задачи."""
        payload: dict[str, Any] = {"sourceVideoUrl": video_url, "audioId": audio_id}
        if image_id:
            payload["imageId"] = image_id
        if provider:
            payload["provider"] = provider
        if sync_model:
            payload["syncModel"] = sync_model
        data = await self.gql(_LIPSYNC, {"input": payload})
        node = data.get("lipsyncMonologueCreate") or {}
        if node.get("errors"):
            raise DoitongError(f"lipsync: {node['errors']}")
        task = node.get("monologue") or {}
        if not task.get("id"):
            raise DoitongError(f"lipsync: ответ без id — {json.dumps(node)[:200]}")
        logger.info("doitong.lipsync: {} ({}, кредитов {})",
                    task["id"], task.get("provider"), task.get("creditCost"))
        return task["id"]

    # --------------------------------------------------------- omni-human

    async def omnihuman(self, image_url: str, audio_url: str, prompt: str = "",
                        seed: int | None = None, fast: bool = False) -> str:
        """Оживляет портрет под звук. Возвращает id задачи."""
        payload: dict[str, Any] = {"imageUrl": image_url, "audioUrl": audio_url,
                                   "peFastMode": fast}
        if prompt:
            payload["prompt"] = prompt
        if seed is not None:
            payload["seed"] = seed
        data = await self.gql(_OMNIHUMAN, {"input": payload})
        node = data.get("byteplusOmnihumanCreate") or {}
        if node.get("errors"):
            raise DoitongError(f"omnihuman: {node['errors']}")
        task = node.get("lipsyncMonologue") or {}
        if not task.get("id"):
            raise DoitongError(f"omnihuman: ответ без id — {json.dumps(node)[:200]}")
        logger.info("doitong.omnihuman: {} (кредитов {})", task["id"], task.get("creditCost"))
        return task["id"]

    async def wait(self, task_id: str, label: str = "") -> dict:
        waited = 0.0
        seen = ""
        while waited < _POLL_LIMIT:
            node = (await self.gql(_MONOLOGUE, {"id": task_id})).get("lipsyncMonologue") or {}
            status = (node.get("status") or "").lower()
            if status != seen:
                logger.info("doitong.wait {}: {}", label or task_id, status or "—")
                seen = status
            if status in _FAILED:
                message = node.get("errorMessage") or ""
                error = (DoitongBusyError if any(m in message.lower() for m in _BUSY_MARKS)
                         else DoitongError)
                raise error(f"{label or task_id}: {status} {message}")
            if node.get("videoUrl") and (status in _DONE or not status):
                return node
            await asyncio.sleep(_POLL_EVERY)
            waited += _POLL_EVERY
        raise DoitongError(f"{label or task_id}: не дождались за {_POLL_LIMIT:.0f}с")

    async def download(self, url: str, dest: Path) -> Path:
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        # Через контекст браузера: там есть и сеть, и куки сессии.
        # Таймаут щедрый: ролики бывают за 20 МБ, и дефолтные 30с их не тянут —
        # файл при этом уже оплачен, ронять скачивание нельзя.
        res = await self._ctx.request.get(url, timeout=300_000)
        if not res.ok:
            raise DoitongError(f"скачивание {url}: HTTP {res.status}")
        dest.write_bytes(await res.body())
        logger.info("doitong.download: {} → {}", url.split("/")[-1], dest)
        return dest

    async def run(self, image: Path, audio: Path, dest: Path, prompt: str = "",
                  seed: int | None = None, fast: bool = False, tries: int = 6) -> Path:
        """Полный цикл: залить портрет и голос, оживить, дождаться, скачать.

        Пул провайдера общий и регулярно занят — задачу отбивает ещё до расчёта,
        бесплатно. Ждём и ставим заново: файлы уже залиты, повтор стоит только времени.
        """
        image_url, audio_url = await self.upload(image), await self.upload(audio)
        for attempt in range(1, tries + 1):
            task_id = await self.omnihuman(image_url, audio_url, prompt, seed, fast)
            try:
                node = await self.wait(task_id, label=dest.stem)
            except DoitongBusyError as exc:
                if attempt == tries:
                    raise
                pause = min(300, 60 * attempt)
                logger.warning("doitong: провайдер занят ({}) — повтор {}/{} через {}с",
                               str(exc)[:80], attempt + 1, tries, pause)
                await asyncio.sleep(pause)
                continue
            return await self.download(node["videoUrl"], dest)
        raise DoitongError(f"{dest.stem}: провайдер занят, {tries} попыток подряд")


# ---------------------------------------------------------------- команды

async def login() -> None:
    """Открывает окно браузера и ждёт, пока в него войдут руками."""
    async with Doitong(headless=False) as d:
        print("Войди в аккаунт в открывшемся окне. Жду до 5 минут…")
        for _ in range(60):
            try:
                data = await d.gql(_ACCOUNT)
                account = data.get("account") or {}
                print(f"✓ вход выполнен: {account.get('email')}, кредитов {account.get('credits')}")
                return
            except DoitongAuthError:
                await asyncio.sleep(5)
        print("✗ так и не дождался входа")


async def doctor() -> None:
    """Сверяет живую схему с тем, что мы вызываем. Кредиты не тратит."""
    async with Doitong(headless=True) as d:
        try:
            account = (await d.gql(_ACCOUNT)).get("account") or {}
        except DoitongAuthError as exc:
            print(f"✗ {exc}")
            return
        print(f"✓ сессия жива: {account.get('email')}, кредитов {account.get('credits')}")

        probes = {
            "universalUpload": ("Mutation", ["file", "title", "purpose"]),
            "byteplusOmnihumanCreate": ("Mutation", ["imageUrl", "audioUrl", "prompt", "seed"]),
            "lipsyncMonologue": ("Query", ["id"]),
        }
        for field, (root, expected) in probes.items():
            data = await d.gql(
                f'{{ __type(name: "{root}") {{ fields {{ name args {{ name type {{ name ofType {{ name }} }} }} }} }} }}')
            found = next((f for f in (data.get("__type") or {}).get("fields") or []
                          if f["name"] == field), None)
            if not found:
                print(f"  ✗ {root}.{field} — НЕТ, контракт устарел")
                continue
            arg = found["args"][0]["type"] if found["args"] else {}
            input_type = arg.get("name") or (arg.get("ofType") or {}).get("name")
            if root == "Query":
                names = [a["name"] for a in found["args"]]
            else:
                data = await d.gql(
                    f'{{ __type(name: "{input_type}") {{ inputFields {{ name }} }} }}')
                names = [f["name"] for f in (data.get("__type") or {}).get("inputFields") or []]
            missing = [e for e in expected if e not in names]
            mark = "✓" if not missing else "✗"
            print(f"  {mark} {root}.{field}({input_type or ''}): {', '.join(names[:12])}"
                  + (f"  ← НЕТ полей: {missing}" if missing else ""))


async def one(image: Path, audio: Path, dest: Path) -> None:
    """Одна реплика: портрет + голос → готовый ролик. ТРАТИТ КРЕДИТЫ."""
    async with Doitong() as d:
        before = await d.credits()
        print(f"кредитов до: {before}")
        await d.run(image, audio, dest)
        after = await d.credits()
        print(f"✓ {dest} — списано {before - after} кредитов, осталось {after}")


if __name__ == "__main__":
    command = (sys.argv[1:] or ["doctor"])[0]
    if command == "run":
        args = sys.argv[2:]
        if len(args) != 3:
            raise SystemExit("использование: ... run <портрет> <звук> <куда.mp4>")
        asyncio.run(one(Path(args[0]), Path(args[1]), Path(args[2])))
    elif command in ("login", "doctor"):
        asyncio.run(login() if command == "login" else doctor())
    else:
        raise SystemExit("использование: python -m app.integrations.doitong [login|doctor|run]")
