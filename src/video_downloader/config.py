"""Settings, read once from the environment."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

MIN_TOKEN_LENGTH = 32


@dataclass(frozen=True)
class Config:
    #: Bearer token every /v1 request must carry. Long and random.
    token: str
    #: Hosts videos may come from; subdomains of these are allowed too.
    allowed_hosts: tuple[str, ...] = ("instagram.com",)
    #: Larger videos are refused (the AutoDM Worker holds the video in 128 MB).
    max_bytes: int = 60 * 1024 * 1024
    #: How long one yt-dlp run may take before it's killed.
    timeout_s: float = 90.0
    #: yt-dlp runs at once. Instagram is wary of bursts from one IP; keep it 1.
    max_concurrency: int = 1
    #: How long a request waits for a free slot before it answers 503 busy.
    queue_wait_s: float = 60.0
    #: Netscape cookies.txt of a logged-in (spare) account. Used if it exists,
    #: checked on every request, so a new one needs no restart.
    cookies_file: Path | None = None
    #: Where each request's temp folder goes.
    work_dir: Path = Path("/tmp")
    #: The yt-dlp command; tests swap in a fake.
    ytdlp_cmd: tuple[str, ...] = field(default_factory=lambda: (sys.executable, "-m", "yt_dlp"))

    def cookies_state(self) -> str:
        """ok, missing or unreadable (wrong owner or mode for the container's user)."""
        if not self.cookies_file:
            return "missing"
        try:
            if not self.cookies_file.is_file():
                return "missing"
        except OSError:  # can't even look into the folder
            return "unreadable"
        return "ok" if os.access(self.cookies_file, os.R_OK) else "unreadable"

    def __post_init__(self) -> None:
        if len(self.token) < MIN_TOKEN_LENGTH:
            raise ValueError(f"DOWNLOADER_TOKEN must be at least {MIN_TOKEN_LENGTH} characters")
        if not self.allowed_hosts:
            raise ValueError("ALLOWED_HOSTS is empty")

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Config:
        e = os.environ if env is None else env
        hosts = tuple(h.strip().lower().lstrip(".") for h in e.get("ALLOWED_HOSTS", "instagram.com").split(",") if h.strip())
        cookies = e.get("COOKIES_FILE", "/run/secrets/cookies.txt")
        return cls(
            token=e.get("DOWNLOADER_TOKEN", ""),
            allowed_hosts=hosts,
            max_bytes=int(e.get("MAX_BYTES", 60 * 1024 * 1024)),
            timeout_s=float(e.get("TIMEOUT_S", 90)),
            max_concurrency=int(e.get("MAX_CONCURRENCY", 1)),
            queue_wait_s=float(e.get("QUEUE_WAIT_S", 60)),
            cookies_file=Path(cookies) if cookies else None,
            work_dir=Path(e.get("WORK_DIR", "/tmp")),
        )
