import sys
from pathlib import Path

import pytest

from video_downloader.config import Config

TOKEN = "t" * 40
FAKE = str(Path(__file__).with_name("fake_ytdlp.py"))


@pytest.fixture
def cfg(tmp_path):
    return Config(token=TOKEN, work_dir=tmp_path, ytdlp_cmd=(sys.executable, FAKE), timeout_s=5, max_bytes=100_000, cookies_file=None)
