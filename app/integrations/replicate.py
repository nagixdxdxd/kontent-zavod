"""Replicate — единый провайдер картинки, оживления и липсинка.

Почему один провайдер: у Replicate работает оплата из РФ, версии моделей
пинуются хэшем (рендер воспроизводим), и все три нужные роли закрываются одним
токеном. Что именно живо и почём — замерено стендом `scripts/bench_replicate.py`.

Два ограничения аккаунта, из-за которых здесь шлюз и повторы:
  · 6 созданий предсказаний в минуту — сабмиты идут через один замок с паузой;
  · связь до api.replicate.com регулярно рвётся, поэтому каждый HTTP-вызов
    (постановка, опрос, скачивание) обёрнут в повтор с отступом.
"""
from __future__ import annotations

import asyncio
from typing import Any

import httpx
from loguru import logger

from app.config import settings

API = "https://api.replicate.com/v1"

_SUBMIT_LOCK = asyncio.Lock()
_SUBMIT_GAP_SEC = 11.0
_last_submit = 0.0

_HTTP_ATTEMPTS = 4
_POLL_INTERVAL_SEC = 5.0

_MIME = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "wav": "audio/wav",
    "mp3": "audio/mpeg",
    "mp4": "video/mp4",
}


class ReplicateError(RuntimeError):
    pass


def _headers() -> dict[str, str]:
    if not settings.replicate_api_token:
        raise ReplicateError("replicate_api_token not set")
    return {
        "Authorization": f"Bearer {settings.replicate_api_token}",
        "Content-Type": "application/json",
    }


async def _request(client: httpx.AsyncClient, method: str, url: str, **kw: Any) -> httpx.Response:
    """HTTP с повторами: один обрыв не должен ронять уже оплаченную цепочку."""
    last: Exception | None = None
    for attempt in range(1, _HTTP_ATTEMPTS + 1):
        try:
            return await client.request(method, url, **kw)
        except httpx.TransportError as exc:
            last = exc
            logger.warning(
                "replicate: {} {} обрыв ({}/{}): {}",
                method, url.rsplit("/", 1)[-1], attempt, _HTTP_ATTEMPTS, exc,
            )
            await asyncio.sleep(2.0 * attempt)
    raise ReplicateError(f"{method} {url} — сеть не поднялась: {last}")


async def upload(client: httpx.AsyncClient, data: bytes, filename: str) -> str:
    """Кладёт байты в Files API и возвращает публичный URL.

    Имя файла с расширением обязательно: часть моделей читает формат из URL и
    без расширения отбивает вход как «Invalid image format».
    """
    ext = filename.rsplit(".", 1)[-1].lower()
    mime = _MIME.get(ext, "application/octet-stream")
    r = await _request(
        client, "POST", f"{API}/files",
        headers={"Authorization": f"Bearer {settings.replicate_api_token}"},
        files={"content": (filename, data, mime)},
        timeout=180.0,
    )
    if r.status_code >= 400:
        raise ReplicateError(f"upload {r.status_code}: {r.text[:200]}")
    return r.json()["urls"]["get"]


NO_MONEY_KEY = "kz:replicate_no_money"


async def _remember_money(*, out_of_money: bool) -> None:
    """Отметка «денег нет» живёт в редисе: её ставит воркер, читает бот."""
    import time

    import redis.asyncio as redis_async

    try:
        r = redis_async.from_url(settings.redis_url)
        try:
            if out_of_money:
                await r.set(NO_MONEY_KEY, str(int(time.time())), ex=86400)
            else:
                await r.delete(NO_MONEY_KEY)
        finally:
            await r.aclose()
    except Exception as exc:  # noqa: BLE001 — заметка не важнее самой генерации
        logger.debug("replicate: отметку о деньгах не сохранить — {}", str(exc)[:80])


async def _submit(client: httpx.AsyncClient, model: str, payload: dict) -> str:
    global _last_submit
    async with _SUBMIT_LOCK:
        loop = asyncio.get_event_loop()
        wait = _SUBMIT_GAP_SEC - (loop.time() - _last_submit)
        if wait > 0:
            await asyncio.sleep(wait)
        # Модели сообщества запускаются по версии, официальные — по имени.
        # Признак: «owner/name:версия».
        if ":" in model:
            _, version = model.split(":", 1)
            r = await _request(
                client, "POST", f"{API}/predictions",
                headers=_headers(), json={"version": version, "input": payload},
                timeout=120.0,
            )
        else:
            r = await _request(
                client, "POST", f"{API}/models/{model}/predictions",
                headers=_headers(), json={"input": payload}, timeout=120.0,
            )
        _last_submit = loop.time()
    if r.status_code >= 400:
        # Баланс Replicate по API не узнать, зато отказ по деньгам виден здесь.
        # Запоминаем его, чтобы `/balance` показывал правду, а не «ключ жив».
        await _remember_money(out_of_money=r.status_code == 402)
        raise ReplicateError(f"submit {model} {r.status_code}: {r.text[:300]}")
    await _remember_money(out_of_money=False)
    pred_id = r.json().get("id")
    if not pred_id:
        raise ReplicateError(f"submit {model}: нет id в ответе {r.text[:200]}")
    return pred_id


def _output_url(output: Any) -> str | None:
    if isinstance(output, str):
        return output
    if isinstance(output, list) and output:
        return _output_url(output[0])
    if isinstance(output, dict):
        return output.get("url") or output.get("video") or output.get("image")
    return None


# Отказы, за которыми стоит очередь провайдера, а не наш запрос: их лечит
# повтор. Всё остальное (кривой вход, фильтр контента) повторять бессмысленно.
_TRANSIENT = ("e003", "rate limit", "ratelimit", "try again", "high demand",
              "unavailable", "timeout", "internal server error")


async def run(
    model: str,
    payload: dict,
    *,
    label: str = "",
    timeout_sec: float | None = None,
    attempts: int | None = None,
) -> str:
    """Ставит предсказание, ждёт результат, возвращает URL выхода.

    Временный отказ провайдера повторяем: без этого одна перегрузка на седьмом
    плане роняет всю сборку и сжигает уже оплаченные предыдущие планы.
    """
    attempts = attempts or settings.replicate_attempts
    for attempt in range(1, attempts + 1):
        try:
            return await _run_once(model, payload, label=label, timeout_sec=timeout_sec)
        except ReplicateError as exc:
            text = str(exc).lower()
            if attempt == attempts or not any(m in text for m in _TRANSIENT):
                raise
            pause = 30.0 * attempt
            logger.warning(
                "replicate: {} {} временный отказ ({}/{}), повтор через {:.0f}с — {}",
                model, label, attempt, attempts, pause, str(exc)[:160],
            )
            await asyncio.sleep(pause)
    raise ReplicateError(f"{model} {label}: недостижимо")


async def _run_once(
    model: str,
    payload: dict,
    *,
    label: str = "",
    timeout_sec: float | None = None,
) -> str:
    limit = timeout_sec or settings.replicate_poll_timeout_sec
    async with httpx.AsyncClient(timeout=180.0) as client:
        pred_id = await _submit(client, model, payload)
        logger.info("replicate: {} {} поставлено ({})", model, label, pred_id)
        deadline = asyncio.get_event_loop().time() + limit
        last: str | None = None
        while True:
            r = await _request(
                client, "GET", f"{API}/predictions/{pred_id}",
                headers=_headers(), timeout=60.0,
            )
            if r.status_code >= 400:
                raise ReplicateError(f"poll {r.status_code}: {r.text[:200]}")
            body = r.json()
            status = body.get("status")
            if status != last:
                logger.info("replicate: {} {} → {}", model, label, status)
                last = status
            if status == "succeeded":
                url = _output_url(body.get("output"))
                if not url:
                    raise ReplicateError(f"{model} {label}: успех без выхода: {body.get('output')}")
                return url
            if status in ("failed", "canceled"):
                raise ReplicateError(f"{model} {label} {status}: {str(body.get('error'))[:300]}")
            if asyncio.get_event_loop().time() > deadline:
                raise ReplicateError(f"{model} {label}: ожидание дольше {limit:.0f}с, статус {status}")
            await asyncio.sleep(_POLL_INTERVAL_SEC)


async def fetch(url: str) -> bytes:
    async with httpx.AsyncClient(timeout=600.0, follow_redirects=True) as client:
        r = await _request(client, "GET", url, headers={"Connection": "close"})
        if r.status_code >= 400:
            raise ReplicateError(f"download {r.status_code} для {url!r}")
        return r.content


async def image(
    prompt: str, *, aspect: str = "16:9", refs: list[bytes] | None = None
) -> bytes:
    """Кадр с нуля. Nano Banana Pro сочиняет композицию заметно лучше видео-моделей.

    `block_only_high` снимает ложные отказы фильтра: на табачных сценах штатный
    уровень регулярно браковал безобидные кадры.

    Если основная модель держит перегрузку и после всех повторов — уходим на
    запасную. Кадр чуть другой по характеру, но это несравнимо лучше, чем
    уронить сборку и потерять уже оплаченные планы.
    """
    payload: dict[str, Any] = {
        "prompt": prompt,
        "aspect_ratio": aspect,
        "resolution": "2K",
        "output_format": "png",
        "safety_filter_level": "block_only_high",
    }
    if refs:
        # Фотографии настоящей продукции: модель рисует банку и печать с них,
        # а не выдумывает свою.
        async with httpx.AsyncClient(timeout=180.0) as client:
            payload["image_input"] = [
                await upload(client, data, f"ref_{i}.jpg") for i, data in enumerate(refs)
            ]
    try:
        url = await run(settings.replicate_image_model, payload, label="кадр")
    except ReplicateError as exc:
        if not settings.replicate_image_fallback:
            raise
        logger.warning(
            "replicate: {} не отдал кадр ({}), уходим на запасную {}",
            settings.replicate_image_model, str(exc)[:120],
            settings.replicate_image_fallback,
        )
        url = await run(settings.replicate_image_fallback, payload, label="кадр (запасная)")
    return await fetch(url)


async def animate(
    image_url: str, prompt: str, *, duration: int = 10, negative: str | None = None
) -> bytes:
    """Оживление кадра. Kling держит 1080p и не сглаживает кожу под бьюти-фильтр."""
    url = await run(
        settings.replicate_video_model,
        {
            "start_image": image_url,
            "prompt": prompt,
            "duration": duration,
            "negative_prompt": negative or settings.replicate_negative_prompt,
        },
        label=f"оживление {duration}с",
    )
    return await fetch(url)


async def lipsync(video_url: str, audio_url: str, *, label: str = "") -> bytes:
    """Липсинк: единственный, кто реально ведёт губы за голосом.

    Модель меняли по замерам, а не по описанию. `sync/lipsync-2` на нашем кадре
    рот почти не двигает: на статичной картинке движение рта 0.12 при нулевом
    фоне, на живом клипе вход и выход неотличимы (0.31 → 0.33). Причина — герой
    снят в три четверти, а не в камеру. `bytedance/latentsync` на том же опыте
    даёт 0.26 и видимую артикуляцию на стоп-кадрах.
    """
    model = settings.replicate_lipsync_model
    payload: dict[str, Any] = {"video": video_url, "audio": audio_url}
    if model.startswith("sync/"):
        payload["sync_mode"] = "cut_off"
    else:
        payload["guidance_scale"] = settings.lipsync_guidance
    url = await run(model, payload, label=f"липсинк {label}")
    return await fetch(url)
