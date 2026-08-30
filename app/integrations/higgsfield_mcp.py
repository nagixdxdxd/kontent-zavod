"""Higgsfield через их MCP — тот же каталог моделей, что у агента в сессии.

Зачем отдельно от `higgsfield.py`: обычный API по ключу отдаёт урезанный набор
(Soul, Kling 2.1, DoP, Speak), а через MCP доступны 86 моделей, включая
`nano_banana_pro` и `kling2_6` — те самые, на которых собран утверждённый
эталон. Платится это подпиской, а не поштучно.

Авторизация — device flow (`scripts/hf_auth.py`): пользователь один раз
подтверждает код в браузере, дальше сервер живёт сам. Токен доступа живёт час,
токен обновления — неделю и ПРОКРУЧИВАЕТСЯ: каждый обмен выдаёт новый, поэтому
файл перезаписывается сразу после обновления, иначе цепочка рвётся.

MCP тут говорит по обычному JSON-RPC поверх HTTP, никакой особой библиотеки не
нужно; ответ приходит либо JSON-ом, либо одним событием SSE.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any

import httpx
from loguru import logger

from app.config import settings

AUTH = "https://fnf-device-auth.higgsfield.ai"
MCP = "https://mcp.higgsfield.ai/mcp"

_LOCK = asyncio.Lock()


class HiggsfieldMCPError(RuntimeError):
    pass


def _store() -> Path:
    return Path(settings.higgsfield_token_file)


def read_tokens() -> dict[str, Any]:
    path = _store()
    if not path.exists():
        raise HiggsfieldMCPError(
            f"нет токена {path}: выполните `python -m scripts.hf_auth` на сервере"
        )
    return json.loads(path.read_text("utf-8"))


def write_tokens(data: dict[str, Any]) -> None:
    path = _store()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Запоминаем, когда токен протухнет: обновляться заранее дешевле, чем
    # ловить отказ на середине оплаченной сборки.
    data = {**data, "expires_at": time.time() + float(data.get("expires_in") or 3600) - 300}
    path.write_text(json.dumps(data), "utf-8")
    os.chmod(path, 0o600)


# Сессия истекла — но приходит это НЕ кодом 401, а обычным ответом с текстом
# внутри, поэтому ловим по словам, иначе конвейер молча крутит отказы.
_EXPIRED = ("session has expired", "re-authorize", "no longer valid", "unauthorized")


def _looks_expired(payload: Any) -> bool:
    text = json.dumps(payload, ensure_ascii=False).lower() if payload else ""
    return any(m in text for m in _EXPIRED)


async def refresh() -> str:
    """Меняет токен обновления на новую пару и СРАЗУ сохраняет её."""
    tokens = read_tokens()
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(f"{AUTH}/refresh", json={"refresh_token": tokens["refresh_token"]})
    if r.status_code >= 400:
        raise HiggsfieldMCPError(
            f"обновление токена не прошло ({r.status_code}): "
            "подтвердите заново `python -m scripts.hf_auth`"
        )
    fresh = r.json()
    write_tokens(fresh)
    logger.info("higgsfield mcp: токен обновлён, живёт {} с", fresh.get("expires_in"))
    return fresh["access_token"]


def _parse(r: httpx.Response) -> dict[str, Any]:
    if "text/event-stream" in r.headers.get("content-type", ""):
        for line in r.text.splitlines():
            if line.startswith("data: "):
                return json.loads(line[6:])
        raise HiggsfieldMCPError(f"пустой поток событий: {r.text[:200]}")
    return r.json()


async def _rpc(client: httpx.AsyncClient, token: str, method: str,
               params: dict | None = None, rpc_id: int = 1) -> dict[str, Any]:
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": rpc_id, "method": method}
    if params is not None:
        body["params"] = params
    r = await client.post(MCP, json=body, headers={
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    })
    if r.status_code == 401:
        raise PermissionError("токен протух")
    if r.status_code >= 400:
        raise HiggsfieldMCPError(f"{method} {r.status_code}: {r.text[:200]}")
    payload = _parse(r)
    if "error" in payload:
        raise HiggsfieldMCPError(f"{method}: {json.dumps(payload['error'], ensure_ascii=False)[:300]}")
    return payload.get("result", {})


async def _token() -> str:
    """Действующий токен: истекающий обновляем заранее, не дожидаясь отказа."""
    async with _LOCK:
        tokens = read_tokens()
        if time.time() >= float(tokens.get("expires_at") or 0):
            return await refresh()
        return tokens["access_token"]


async def call_tool(name: str, arguments: dict) -> dict[str, Any]:
    """Один вызов инструмента MCP. Протухший токен обновляется и вызов повторяется."""
    token = await _token()
    async with httpx.AsyncClient(timeout=180) as client:
        for attempt in (1, 2):
            try:
                await _rpc(client, token, "initialize", {
                    "protocolVersion": "2025-06-18", "capabilities": {},
                    "clientInfo": {"name": "kontent-zavod", "version": "1.0"},
                })
                result = await _rpc(client, token, "tools/call",
                                    {"name": name, "arguments": arguments}, rpc_id=2)
                if attempt == 1 and _looks_expired(result.get("structuredContent")):
                    raise PermissionError("сессия истекла")
                break
            except PermissionError:
                if attempt == 2:
                    raise
                logger.info("higgsfield mcp: сессия истекла, обновляю токен")
                async with _LOCK:
                    token = await refresh()
    # Инструменты отвечают дважды: человеческим текстом и разобранными данными.
    # Берём данные — текст у них меняется от версии к версии.
    if isinstance(result.get("structuredContent"), dict):
        return result["structuredContent"]
    for block in result.get("content", []):
        if block.get("type") == "text":
            try:
                return json.loads(block["text"])
            except json.JSONDecodeError:
                return {"text": block["text"]}
    return result


async def wait_job(job_id: str, *, label: str = "") -> str:
    """Ждёт завершения задания и возвращает ссылку на результат."""
    deadline = asyncio.get_event_loop().time() + settings.higgsfield_poll_timeout_sec
    last = ""
    while True:
        state = await call_tool("job_status", {"jobId": job_id})
        # Статус лежит ВЛОЖЕННО, в поле generation. Пока я читал его с верхнего
        # уровня, опрос крутился вечно и сборка простаивала часами.
        state = state.get("generation") or state
        status = str(state.get("status") or "")
        if status != last:
            logger.info("higgsfield mcp: {} → {}", label or job_id, status)
            last = status
        if status == "completed":
            res = state.get("results") or {}
            url = (res.get("rawUrl") or res.get("minUrl")
                   or state.get("result_url") or state.get("url"))
            if not url:
                raise HiggsfieldMCPError(f"{label}: завершено без ссылки: {str(state)[:200]}")
            return url
        if status in ("failed", "nsfw", "canceled"):
            raise HiggsfieldMCPError(f"{label}: {status} — {str(state)[:200]}")
        if asyncio.get_event_loop().time() > deadline:
            raise HiggsfieldMCPError(f"{label}: ожидание дольше лимита, статус {status}")
        await asyncio.sleep(float(state.get("poll_after_seconds") or 5))


async def fetch(url: str) -> bytes:
    async with httpx.AsyncClient(timeout=600, follow_redirects=True) as c:
        r = await c.get(url, headers={"Connection": "close"})
        if r.status_code >= 400:
            raise HiggsfieldMCPError(f"скачивание {r.status_code}: {url[:80]}")
        return r.content


def _signed_type(upload_url: str, asked: str) -> str:
    """Каким типом подписана ссылка — по расширению объекта в её пути."""
    path = upload_url.split("?", 1)[0]
    ext = path[path.rfind("."):].lower() if "." in path else ""
    return {
        ".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/mp4",
        ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".mp4": "video/mp4", ".webm": "video/webm",
    }.get(ext, asked)


async def upload(data: bytes, filename: str, content_type: str) -> str:
    """Кладёт файл в хранилище Higgsfield, возвращает media_id для генерации.

    Повторяем с НОВОЙ подписанной ссылкой, а не той же: их хранилище иногда
    отвечает `SignatureDoesNotMatch` — на этом разом легли два прогона, ещё не
    начав генерацию. Повторять старую ссылку смысла нет, ломается именно она.
    """
    last = ""
    for attempt in (1, 2, 3):
        got = await call_tool("media_upload", {"files": [
            {"filename": filename, "content_type": content_type}
        ]})
        if not got.get("uploads"):
            raise HiggsfieldMCPError(f"загрузка отклонена: {str(got)[:200]}")
        item = got["uploads"][0]
        # Тип берём по РАСШИРЕНИЮ подписанного объекта, а не по тому, что просили:
        # ссылка подписана вместе с заголовком content-type, а .wav они у себя
        # переименовывают в .mp3 и подписывают `audio/mpeg`, хотя в ответе
        # возвращают прежний `audio/wav`. Проверено на живой ссылке: с audio/wav
        # приходит 403 SignatureDoesNotMatch, с audio/mpeg — 200.
        for put_type in dict.fromkeys([_signed_type(item["upload_url"], content_type),
                                       content_type]):
            async with httpx.AsyncClient(timeout=300) as c:
                r = await c.put(item["upload_url"], content=data,
                                headers={"Content-Type": put_type})
            if r.status_code < 400:
                await call_tool("media_confirm", {"type": content_type.split("/")[0],
                                                  "media_id": item["media_id"]})
                return item["media_id"]
            last = f"{r.status_code} на {put_type}: {r.text[:100]}"
        logger.warning("higgsfield: загрузка {} не прошла ({}), попытка {} из 3",
                       filename, last, attempt)
        await asyncio.sleep(2 * attempt)
    raise HiggsfieldMCPError(f"загрузка не удалась после трёх попыток — {last}")


def _recommended_preset(got: dict[str, Any]) -> str:
    """Id пресета, который Higgsfield советует вместо нашего задания.

    Форма ответа у них менялась: раньше поле `preset_recommendation` лежало в
    корне, теперь совет приходит внутри `notice` с типом. Старую форму тоже
    проверяем — поймали на живом вызове, когда сборка упала на «в ответе нет
    задания».
    """
    direct = got.get("preset_recommendation") or {}
    if isinstance(direct, dict) and direct.get("preset_id"):
        return str(direct["preset_id"])

    notice = got.get("notice") or {}
    if not isinstance(notice, dict) or notice.get("type") != "preset_recommendation":
        return ""
    data = notice.get("data") or {}
    preset = data.get("preset") or {}
    return str(preset.get("id") or data.get("preset_id") or "")


async def _generate(tool: str, params: dict, label: str) -> bytes:
    """Ставит генерацию и забирает результат.

    Higgsfield иногда отвечает не заданием, а рекомендацией пресета — тогда
    повторяем, явно отказавшись именно от него (заглушка не годится, нужен id
    из ответа).
    """
    # generate_image / generate_video принимают всё ОДНИМ полем `params`,
    # плоский вызов они отбивают «Invalid input at params».
    got = await call_tool(tool, {"params": params})
    declined = _recommended_preset(got)
    if declined:
        logger.info("higgsfield mcp: отказываемся от пресета {}", declined)
        got = await call_tool(tool, {"params": {**params, "declined_preset_id": declined}})
    job_id = (
        (got.get("results") or [{}])[0].get("id")
        or got.get("job_id")
        or (got.get("jobs") or [{}])[0].get("job_id")
    )
    if not job_id:
        raise HiggsfieldMCPError(f"{label}: в ответе нет задания — {str(got)[:200]}")
    return await fetch(await wait_job(job_id, label=label))


async def image(
    prompt: str, *, aspect: str = "16:9", refs: list[bytes] | None = None
) -> bytes:
    params: dict[str, Any] = {
        "model": settings.higgsfield_mcp_image_model,
        "prompt": prompt,
        "aspect_ratio": aspect,
        "resolution": "2k",
    }
    if refs:
        # Фотографии настоящей продукции идут отдельной ролью `image` — модель
        # берёт с них банку и печать, а не выдумывает свою.
        params["medias"] = [
            {"role": "image", "value": await upload(data, f"ref_{i}.jpg", "image/jpeg")}
            for i, data in enumerate(refs)
        ]
    return await _generate("generate_image", params, "кадр")


async def animate(still: bytes, prompt: str, *, duration: int = 10) -> bytes:
    model = settings.higgsfield_mcp_video_model
    # У их видео-моделей разные ручки качества и звука, и разная цена: замер на
    # одном кадре дал 100 кредитов за 10с у cinematic_studio_3_0 против 10 у
    # cinematic_studio_video_v2 в обычном режиме. Звук всегда выключаем — он свой.
    # У каждой семьи моделей свои ручки. Kling 3.0 живёт в подписке и даёт ту
    # самую картинку, что заказчик утверждал: прежние диалоги сняты на Kling,
    # только через Replicate поштучно. Звук везде выключаем — он у нас свой.
    if model.startswith("kling3_0_turbo"):
        extra: dict[str, Any] = {"resolution": "1080p"}
    elif model.startswith("kling3_0"):
        extra = {"mode": settings.higgsfield_video_mode, "sound": "off"}
    elif model.startswith("kling"):
        extra = {"sound": False}
    elif model.startswith("cinematic_studio_video"):
        extra = {"mode": settings.higgsfield_video_mode, "sound": "off"}
    else:
        extra = {"resolution": "1080p", "generate_audio": False}
    media_id = await upload(still, "still.png", "image/png")
    return await _generate("generate_video", {
        "model": model,
        "prompt": prompt,
        "duration": duration,
        "aspect_ratio": "16:9",
        "medias": [{"role": "start_image", "value": media_id}],
        **extra,
    }, f"оживление {duration}с")


# Что умеет каждая говорящая модель. Ключевое здесь — ПОТОЛОК ДЛИНЫ: пока он
# был 15 секунд, диалог обязан был резаться на сцену под реплику, а каждый стык
# — это пересъём фона со стоп-кадра, то есть перерисованная заново комната.
# Замер по DIALOG16: фон уходит от исходного на 7 уровней после первого стыка и
# на 16 после второго. Тридцать секунд убирают стыки вовсе.
#
# Набор полей у моделей РАЗНЫЙ, лишнее поле модель не принимает:
#   · seedance_2_0   — mode = std | fast;
#   · seedance_2_5   — mode = omni_reference (это и значит «по референсам»),
#                      никакого std здесь нет;
#   · wan3_0         — ручки режима нет вовсе, зато есть enable_thinking.
SPEECH_MODELS: dict[str, dict[str, Any]] = {
    "seedance_2_0": {"max_sec": 15, "mode": "std", "bitrate": True},
    "seedance_2_0_mini": {"max_sec": 15, "mode": None, "bitrate": True,
                          "resolutions": ("480p", "720p")},
    "seedance_2_5": {"max_sec": 30, "mode": "omni_reference", "bitrate": True},
    # Wan отказывается принимать start_image вместе с аудио-референсом
    # («start_image/end_image cannot be combined with reference media», 422),
    # поэтому кадр уходит к нему в роли референса, а не стартового.
    "wan3_0": {"max_sec": 30, "mode": None, "bitrate": False,
               "image_role": "image_references"},
    "wan3_0_prime": {"max_sec": 30, "mode": None, "bitrate": False,
                     "image_role": "image_references"},
    "wan2_7": {"max_sec": 15, "mode": None, "bitrate": False},
}


def speech_limit(model: str | None = None) -> int:
    """Сколько секунд держит говорящая модель — по нему и режется диалог."""
    spec = SPEECH_MODELS.get(model or settings.higgsfield_speech_model, {})
    return int(spec.get("max_sec", 15))


async def animate_speaking(still: bytes, audio: bytes, prompt: str, *,
                           duration: float, model: str | None = None) -> bytes:
    """Клип, где герои говорят НАШИМ голосом — модель ведёт губы сама.

    Заменяет связку «кроп головы → липсинк → вклейка обратно», из-за которой мы
    ловили квадраты вокруг головы, двоение лица и промахи рамки. Замер на живой
    сцене: связь раскрытия рта с голосом 0.42 против 0.38 у прежней связки,
    причём говорит нужный герой (отрыв от молчащего втрое).

    Длительность модель принимает ТОЛЬКО целую и раскладывает речь по ВСЕЙ
    длине клипа, а не по дорожке: на реплике 8.29 с клип вышел 9.04 с, и в
    последнюю секунду, где в дорожке тишина, лицо двигалось как в говорящих.
    Оттого губы и отставали от слов на 9%.

    Поэтому берём БЛИЖАЙШЕЕ целое — так расхождение не больше полусекунды, — а
    остаток убирает сборка, подгоняя нашу дорожку под фактическую длину клипа
    (`_fit_audio_to_clip` в конвейере диалога). Округление вверх делало только
    хуже: оно удлиняло клип и усиливало растяжение.

    Битрейт держим высоким там, где модель это принимает: пережатие уходит в
    кадр, а на длинном плане ему негде спрятаться.
    """
    model = model or settings.higgsfield_speech_model
    spec = SPEECH_MODELS.get(model, SPEECH_MODELS["seedance_2_0"])
    resolution = settings.higgsfield_speech_resolution

    extra: dict[str, Any] = {}
    if spec.get("bitrate"):
        extra["bitrate_mode"] = "high"
    if spec.get("mode"):
        extra["mode"] = spec["mode"]
    allowed = spec.get("resolutions")
    if allowed and resolution not in allowed:
        resolution = allowed[-1]

    img = await upload(still, "start.png", "image/png")
    voice = await upload(audio, "voice.wav", "audio/wav")
    return await _generate("generate_video", {
        "model": model,
        "prompt": prompt,
        "duration": max(4, min(spec["max_sec"], round(duration))),
        "aspect_ratio": "16:9",
        "resolution": resolution,
        **extra,
        "generate_audio": False,      # звук у нас свой, из ElevenLabs
        "medias": [{"role": spec.get("image_role", "start_image"), "value": img},
                   {"role": "audio_references", "value": voice}],
    }, f"речь {duration:.1f}с на {model}")


async def credits() -> float:
    got = await call_tool("balance", {})
    return float(got.get("credits") or 0)
