import asyncio
import dataclasses

from fastapi.testclient import TestClient

from video_downloader.app import create_app
from video_downloader.fetch import FetchError, fetch_video

from .conftest import TOKEN

AUTH = {"authorization": f"Bearer {TOKEN}"}
URL = "https://www.instagram.com/reel/ok/"


def test_health_needs_no_token(cfg):
    r = TestClient(create_app(cfg)).get("/health")
    assert r.status_code == 200 and r.json()["ok"] is True


def test_refuses_a_missing_or_wrong_token(cfg):
    c = TestClient(create_app(cfg))
    assert c.post("/v1/fetch", json={"url": URL}).json() == {"error": "unauthorized", "retryable": False, "detail": ""}
    assert c.post("/v1/fetch", json={"url": URL}, headers={"authorization": "Bearer nope"}).status_code == 401


def test_refuses_a_bad_body(cfg):
    c = TestClient(create_app(cfg))
    assert c.post("/v1/fetch", content=b"nope", headers=AUTH).status_code == 400
    assert c.post("/v1/fetch", json={"url": 5}, headers=AUTH).json()["error"] == "bad_request"


def test_streams_the_video_and_deletes_it(cfg, tmp_path):
    r = TestClient(create_app(cfg)).post("/v1/fetch", json={"url": URL}, headers=AUTH)
    assert r.status_code == 200
    assert r.headers["content-type"] == "video/mp4" and r.headers["content-length"] == "1000"
    assert len(r.content) == 1000
    assert list(tmp_path.iterdir()) == []


def test_reports_errors_as_json(cfg):
    c = TestClient(create_app(cfg))
    r = c.post("/v1/fetch", json={"url": "https://www.instagram.com/reel/gone/"}, headers=AUTH)
    assert r.status_code == 404 and r.json()["error"] == "not_found" and r.json()["retryable"] is False
    r = c.post("/v1/fetch", json={"url": "https://example.com/x"}, headers=AUTH)
    assert r.status_code == 400 and r.json()["error"] == "bad_url"


def test_hides_crashes(cfg):
    async def boom(url, cfg):
        raise RuntimeError("secret detail")

    r = TestClient(create_app(cfg, fetcher=boom)).post("/v1/fetch", json={"url": URL}, headers=AUTH)
    assert r.status_code == 500 and r.json() == {"error": "internal", "retryable": True, "detail": "RuntimeError"}


def test_one_download_at_a_time(cfg):
    gate = asyncio.Event()

    async def slow(url, c):
        await gate.wait()
        return await fetch_video(url, c)

    app = create_app(dataclasses.replace(cfg, queue_wait_s=0.2), fetcher=slow)

    async def go():
        import httpx

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            first = asyncio.create_task(c.post("/v1/fetch", json={"url": URL}, headers=AUTH))
            await asyncio.sleep(0.05)
            second = await c.post("/v1/fetch", json={"url": URL}, headers=AUTH)
            gate.set()
            return (await first), second

    first, second = asyncio.run(go())
    assert first.status_code == 200
    assert second.status_code == 503 and second.json()["error"] == "busy"
