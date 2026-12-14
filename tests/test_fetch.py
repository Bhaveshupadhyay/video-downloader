import asyncio
import dataclasses
import os
import time

import pytest

from video_downloader.config import Config
from video_downloader.fetch import FetchError, check_url, classify, command, fetch_video, redact

R = "https://www.instagram.com/reel"


def run(url, cfg):
    return asyncio.run(fetch_video(url, cfg))


@pytest.mark.parametrize(
    "url",
    [
        "http://www.instagram.com/reel/x/",
        "https://evil.com/reel/x/",
        "https://instagram.com.evil.com/x",
        "https://user:pw@www.instagram.com/reel/x/",
        "https://www.instagram.com:8443/reel/x/",
        "file:///etc/passwd",
        "-o /tmp/x",
        "https://[::1",
    ],
)
def test_refuses_urls_off_the_allowlist(url, cfg):
    with pytest.raises(FetchError) as e:
        check_url(url, cfg)
    assert e.value.code == "bad_url" and e.value.status == 400


def test_allows_the_host_and_its_subdomains(cfg):
    assert check_url(" https://www.instagram.com/reel/x/ ", cfg) == "https://www.instagram.com/reel/x/"
    assert check_url("https://instagram.com/p/x/", cfg) == "https://instagram.com/p/x/"


def test_the_url_comes_after_a_double_dash(cfg, tmp_path):
    cmd = command(f"{R}/x/", cfg, tmp_path, None)
    assert cmd[-2:] == ["--", f"{R}/x/"]
    assert "--cookies" not in cmd


@pytest.mark.parametrize(
    "stderr, code, retryable",
    [
        ("ERROR: Requested content is not available, rate-limit reached or login required. Use --cookies", "login_required", True),
        ("ERROR: HTTP Error 429: Too Many Requests", "rate_limited", True),
        ("ERROR: HTTP Error 404: Not Found", "not_found", False),
        ("ERROR: This content isn't available", "not_found", False),
        ("File is larger than max-filesize (9 bytes > 1 bytes). Aborting.", "too_large", False),
        ("ERROR: Unsupported URL: https://x", "bad_url", False),
        ("ERROR: Connection reset", "download_failed", True),
    ],
)
def test_classifies_yt_dlp_errors(stderr, code, retryable):
    e = classify(stderr)
    assert (e.code, e.retryable) == (code, retryable)


def test_downloads_into_a_temp_folder_and_cleans_up(cfg):
    v = run(f"{R}/ok/", cfg)
    assert (v.mime, v.size, v.path.name) == ("video/mp4", 1000, "video.mp4")
    v.cleanup()
    assert not v.folder.exists()


def test_failures_leave_no_temp_folder(cfg, tmp_path):
    for path, code in [("gone", "not_found"), ("huge", "too_large"), ("weird", "download_failed")]:
        with pytest.raises(FetchError) as e:
            run(f"{R}/{path}/", cfg)
        assert e.value.code == code
    assert list(tmp_path.iterdir()) == []


def test_too_large_after_download(cfg):
    with pytest.raises(FetchError) as e:
        run(f"{R}/ok/", dataclasses.replace(cfg, max_bytes=999))
    assert e.value.code == "too_large"


def test_kills_a_slow_download(cfg, tmp_path):
    with pytest.raises(FetchError) as e:
        run(f"{R}/slow/", dataclasses.replace(cfg, timeout_s=0.5))
    assert (e.value.code, e.value.retryable) == ("timeout", True)
    assert list(tmp_path.iterdir()) == []


def test_uses_a_copy_of_the_cookies(cfg, tmp_path):
    jar = tmp_path / "jar"
    jar.mkdir()
    (jar / "cookies.txt").write_text("# Netscape HTTP Cookie File\n")
    with pytest.raises(FetchError) as e:
        run(f"{R}/needs-cookies/", cfg)
    assert e.value.code == "login_required"
    v = run(f"{R}/needs-cookies/", dataclasses.replace(cfg, cookies_file=jar / "cookies.txt"))
    v.cleanup()
    assert (jar / "cookies.txt").read_text() == "# Netscape HTTP Cookie File\n"


def test_config_needs_a_long_token():
    with pytest.raises(ValueError):
        Config(token="short")
    c = Config.from_env({"DOWNLOADER_TOKEN": "x" * 32, "ALLOWED_HOSTS": " Instagram.com, .youtube.com ", "COOKIES_FILE": "/nope"})
    assert c.allowed_hosts == ("instagram.com", "youtube.com") and str(c.cookies_file) == "/nope"


def test_never_sends_yt_dlp_output_back_and_redacts_the_log_copy(cfg):
    with pytest.raises(FetchError) as e:
        run(f"{R}/leaky/", cfg)
    assert "sessionid" not in e.value.detail and "abcDEF" not in e.value.detail
    assert "abcDEF" not in e.value.private and "123456" not in e.value.private
    assert "bad cookie row" in e.value.private


def test_redact_drops_cookie_rows_and_tokens():
    text = ".instagram.com\tTRUE\t/\tTRUE\t0\tcsrftoken\tzzz\nERROR: token AAAAAAAAAAAAAAAAAAAAAAAA failed"
    assert redact(text) == "ERROR: token [redacted] failed"


def test_timeout_kills_the_whole_process_group(cfg, tmp_path):
    with pytest.raises(FetchError):
        run(f"{R}/slow-child/", dataclasses.replace(cfg, timeout_s=1.5))
    pid = int((tmp_path / "child.pid").read_text())
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        pytest.fail("the child of yt-dlp survived the timeout")


def test_unreadable_cookies_are_reported_and_skipped(cfg, tmp_path):
    jar = tmp_path / "jar"
    jar.mkdir()
    (jar / "cookies.txt").write_text("x")
    (jar / "cookies.txt").chmod(0)
    c = dataclasses.replace(cfg, cookies_file=jar / "cookies.txt")
    try:
        if os.access(jar / "cookies.txt", os.R_OK):
            pytest.skip("running as root")
        assert c.cookies_state() == "unreadable"
        with pytest.raises(FetchError) as e:  # downloads without cookies instead of crashing
            run(f"{R}/needs-cookies/", c)
        assert e.value.code == "login_required"
    finally:
        (jar / "cookies.txt").chmod(0o600)
    assert c.cookies_state() == "ok"
    assert dataclasses.replace(cfg, cookies_file=None).cookies_state() == "missing"
