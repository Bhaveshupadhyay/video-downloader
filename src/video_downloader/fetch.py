"""Run yt-dlp on one URL, in its own temp folder, with a hard time limit."""

from __future__ import annotations

import asyncio
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .config import Config

#: A single mp4 with sound if there is one, else the best video+audio merged to mp4.
FORMAT = "b[ext=mp4][vcodec!=none][acodec!=none]/bv*[ext=mp4]+ba[ext=m4a]/bv*+ba/b"
MIME = {".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime", ".mkv": "video/x-matroska"}


@dataclass
class FetchError(Exception):
    """A failure the API reports as {"error": code, "retryable": ...}."""

    code: str
    status: int
    retryable: bool
    detail: str = ""


@dataclass
class Video:
    path: Path
    folder: Path
    mime: str
    size: int

    def cleanup(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)


def check_url(url: str, cfg: Config) -> str:
    """The URL if it's https on an allowed host, else FetchError bad_url."""
    try:
        u = urlsplit(url.strip())
        port = u.port
    except ValueError:
        raise FetchError("bad_url", 400, False, "not a URL") from None
    host = (u.hostname or "").lower()
    if u.scheme != "https" or u.username or u.password or port not in (None, 443):
        raise FetchError("bad_url", 400, False, "only plain https URLs")
    if not any(host == h or host.endswith("." + h) for h in cfg.allowed_hosts):
        raise FetchError("bad_url", 400, False, f"host not allowed: {host}")
    return u.geturl()


def classify(stderr: str) -> FetchError:
    """Turn yt-dlp's error output into an API error."""
    s = stderr.lower()
    tail = stderr.strip().splitlines()[-1][:300] if stderr.strip() else ""
    if "larger than max-filesize" in s:
        return FetchError("too_large", 413, False, tail)
    # Instagram's "rate-limit reached or login required" means the cookies are missing or expired.
    if "login required" in s or "--cookies" in s or "log in" in s or "checkpoint" in s:
        return FetchError("login_required", 503, True, tail)
    if "http error 429" in s or "too many requests" in s:
        return FetchError("rate_limited", 429, True, tail)
    if "unsupported url" in s:
        return FetchError("bad_url", 400, False, tail)
    if (
        "http error 404" in s
        or "http error 410" in s
        or "not available" in s
        or "isn't available" in s
        or "private" in s
        or "does not exist" in s
    ):
        return FetchError("not_found", 404, False, tail)
    return FetchError("download_failed", 502, True, tail)


def command(url: str, cfg: Config, out_dir: Path, cookies: Path | None) -> list[str]:
    cmd = [
        *cfg.ytdlp_cmd,
        "--no-playlist",
        "--no-progress",
        "--no-cache-dir",
        "--no-mtime",
        "--no-part",
        "--socket-timeout", "20",
        "--retries", "2",
        "--max-filesize", str(cfg.max_bytes),
        "-f", FORMAT,
        "--merge-output-format", "mp4",
        "-o", str(out_dir / "video.%(ext)s"),
    ]
    if cookies:
        cmd += ["--cookies", str(cookies)]
    return [*cmd, "--", url]


async def fetch_video(url: str, cfg: Config) -> Video:
    """Download the video at `url`. The caller must call Video.cleanup()."""
    url = check_url(url, cfg)
    folder = Path(tempfile.mkdtemp(prefix="dl-", dir=cfg.work_dir))
    try:
        cookies = None
        if cfg.cookies_file and cfg.cookies_file.is_file():
            # yt-dlp writes the jar back on exit; give it a copy, the original is mounted read-only.
            cookies = folder / "cookies.txt"
            shutil.copyfile(cfg.cookies_file, cookies)
        proc = await asyncio.create_subprocess_exec(
            *command(url, cfg, folder, cookies),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, err = await asyncio.wait_for(proc.communicate(), cfg.timeout_s)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise FetchError("timeout", 504, True, f"yt-dlp took over {cfg.timeout_s:g}s") from None
        stderr = err.decode("utf-8", "replace")

        files = [p for p in folder.glob("video.*") if p.suffix in MIME]
        if proc.returncode != 0 or not files:
            raise classify(stderr) if stderr.strip() else FetchError("download_failed", 502, True, f"exit {proc.returncode}, no file")
        path = files[0]
        size = path.stat().st_size
        if size > cfg.max_bytes:  # a merged file can end up over the limit
            raise FetchError("too_large", 413, False, f"{size} bytes")
        return Video(path=path, folder=folder, mime=MIME[path.suffix], size=size)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
