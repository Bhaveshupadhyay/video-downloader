#!/bin/sh
# Instagram changes its pages often and yt-dlp follows within days, so take the
# newest yt-dlp at every start. A daily restart (see README) keeps it current.
# If PyPI can't be reached, start with the version already installed.
set -e
uv pip install --python /app/.venv/bin/python --upgrade --quiet yt-dlp \
  || echo "yt-dlp update failed; using $(python -m yt_dlp --version)"
exec uvicorn video_downloader.main:app --host 0.0.0.0 --port 8000 --proxy-headers --no-server-header
