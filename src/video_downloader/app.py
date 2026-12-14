"""The HTTP API.

    GET  /health      {"ok": true, "yt_dlp": "<version>"}          no auth
    POST /v1/fetch    {"url": "https://www.instagram.com/reel/..."}  Authorization: Bearer <token>
        200  the video bytes (Content-Type video/mp4, ...)
        4xx/5xx  {"error": "<code>", "retryable": <bool>, "detail": "<text>"}
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import time
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.background import BackgroundTask
from yt_dlp.version import __version__ as YT_DLP_VERSION

from .config import Config
from .fetch import FetchError, Video, fetch_video

log = logging.getLogger("video_downloader")
Fetcher = Callable[[str, Config], Awaitable[Video]]


def error(e: FetchError) -> JSONResponse:
    return JSONResponse({"error": e.code, "retryable": e.retryable, "detail": e.detail}, status_code=e.status)


def event(name: str, **fields: object) -> None:
    log.info(json.dumps({"event": name, **fields}, ensure_ascii=False))


def create_app(cfg: Config | None = None, fetcher: Fetcher = fetch_video) -> FastAPI:
    cfg = cfg or Config.from_env()
    slots = asyncio.Semaphore(cfg.max_concurrency)
    app = FastAPI(title="video-downloader", docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/health")
    async def health() -> dict:
        return {"ok": True, "yt_dlp": YT_DLP_VERSION, "cookies": cfg.cookies_state()}

    @app.post("/v1/fetch")
    async def fetch(request: Request):
        auth = request.headers.get("authorization", "")
        if not hmac.compare_digest(auth.encode(), f"Bearer {cfg.token}".encode()):
            return error(FetchError("unauthorized", 401, False))
        try:
            body = await request.json()
            url = body["url"]
            if not isinstance(url, str):
                raise TypeError
        except Exception:
            return error(FetchError("bad_request", 400, False, 'send JSON {"url": "..."}'))

        try:
            await asyncio.wait_for(slots.acquire(), cfg.queue_wait_s)
        except asyncio.TimeoutError:
            return error(FetchError("busy", 503, True, "another download is running"))
        started = time.monotonic()
        try:
            video = await fetcher(url, cfg)
        except FetchError as e:
            ms = round((time.monotonic() - started) * 1000)
            event("fetch.failed", url=url, error=e.code, detail=e.detail, ytdlp=e.private or None, ms=ms)
            return error(e)
        except Exception as e:  # never leak a traceback to the caller
            log.exception("fetch.crashed")
            return error(FetchError("internal", 500, True, type(e).__name__))
        finally:
            slots.release()

        event("fetch.ok", url=url, bytes=video.size, ms=round((time.monotonic() - started) * 1000))
        return FileResponse(
            video.path,
            media_type=video.mime,
            headers={"cache-control": "no-store"},
            background=BackgroundTask(video.cleanup),
        )

    return app
