"""Run yt-dlp on one URL, in its own temp folder, with a hard time limit."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import signal
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from .config import Config

#: A single mp4 with sound if there is one, else the best video+audio merged to mp4.
FORMAT = "b[ext=mp4][vcodec!=none][acodec!=none]/bv*[ext=mp4]+ba[ext=m4a]/bv*+ba/b"
MIME = {".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime", ".mkv": "video/x-matroska"}


log = logging.getLogger("video_downloader")


@dataclass
class FetchError(Exception):
    """A failure the API reports as {"error": code, "retryable": ..., "detail": ...}.

    `detail` is ours and safe to send back. `private` is yt-dlp's own output,
    redacted, for the server log only: it can quote the cookies file.
    """

    code: str
    status: int
    retryable: bool
    detail: str = ""
    private: str = field(default="", repr=False)


#: Instagram cookie names, and anything that looks like a token or session id.
_SECRET = re.compile(
    r"\b(sessionid|csrftoken|ds_user_id|ig_did|ig_nrcb|datr|mid|rur|shbid|shbts|www-claim)\S*"
    r"|[A-Za-z0-9%:_\-]{20,}",
    re.IGNORECASE,
)


def redact(text: str) -> str:
    """yt-dlp's last lines without cookie rows (tab-separated) or token-like strings."""
    lines = [ln for ln in text.strip().splitlines() if "\t" not in ln][-3:]
    return _SECRET.sub("[redacted]", " | ".join(lines))[:300]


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
    """Turn yt-dlp's error output into an API error. Never sends its text back."""
    s = stderr.lower()
    private = redact(stderr)

    def err(code: str, status: int, retryable: bool, detail: str) -> FetchError:
        return FetchError(code, status, retryable, detail, private)

    if "larger than max-filesize" in s:
        return err("too_large", 413, False, "the video is over the size limit")
    # Instagram's "rate-limit reached or login required" means the cookies are missing or expired.
    if "login required" in s or "--cookies" in s or "log in" in s or "checkpoint" in s:
        return err("login_required", 503, True, "Instagram wants a login: refresh secrets/cookies.txt")
    if "http error 429" in s or "too many requests" in s:
        return err("rate_limited", 429, True, "the site is rate-limiting this server")
    if "unsupported url" in s:
        return err("bad_url", 400, False, "yt-dlp doesn't support this URL")
    if (
        "http error 404" in s
        or "http error 410" in s
        or "not available" in s
        or "isn't available" in s
        or "private" in s
        or "does not exist" in s
    ):
        return err("not_found", 404, False, "the video is gone, private or unavailable")
    return err("download_failed", 502, True, "yt-dlp failed; see the server log")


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
        state = cfg.cookies_state()
        if state == "ok":
            # yt-dlp writes the jar back on exit; give it a copy, the original is mounted read-only.
            cookies = folder / "cookies.txt"
            shutil.copyfile(cfg.cookies_file, cookies)
        elif state == "unreadable":
            log.warning("cookies file %s can't be read by uid %s: downloading without it", cfg.cookies_file, os.getuid())
        proc = await asyncio.create_subprocess_exec(
            *command(url, cfg, folder, cookies),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,  # its own process group, so ffmpeg dies with it
        )
        try:
            _, err = await asyncio.wait_for(proc.communicate(), cfg.timeout_s)
        except asyncio.TimeoutError:
            await _kill_group(proc)
            raise FetchError("timeout", 504, True, f"yt-dlp took over {cfg.timeout_s:g}s") from None
        except BaseException:  # the request was cancelled
            await _kill_group(proc)
            raise
        stderr = err.decode("utf-8", "replace")

        files = [p for p in folder.glob("video.*") if p.suffix in MIME]
        if proc.returncode != 0 or not files:
            raise classify(stderr) if stderr.strip() else FetchError("download_failed", 502, True, f"yt-dlp exited {proc.returncode} with no file")
        path = files[0]
        size = path.stat().st_size
        if size > cfg.max_bytes:  # a merged file can end up over the limit
            raise FetchError("too_large", 413, False, f"{size} bytes")
        return Video(path=path, folder=folder, mime=MIME[path.suffix], size=size)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


async def _kill_group(proc: asyncio.subprocess.Process) -> None:
    """Kill yt-dlp and everything it started (ffmpeg), then reap yt-dlp."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    await proc.wait()
