"""Stands in for yt-dlp in tests. The URL's path picks the behaviour."""

import sys
import time
from pathlib import Path

args = sys.argv[1:]
url = args[-1]
out = Path(args[args.index("-o") + 1])
if "--cookies" in args:
    Path(args[args.index("--cookies") + 1]).write_text("written back")  # like yt-dlp does

if url.endswith("/ok/"):
    out.with_name("video.mp4").write_bytes(b"\x00" * 1000)
elif url.endswith("/needs-cookies/"):
    if "--cookies" not in args:
        sys.exit("ERROR: [Instagram] abc: Requested content is not available, rate-limit reached or login required. Use --cookies")
    out.with_name("video.mp4").write_bytes(b"\x00" * 10)
elif url.endswith("/huge/"):
    print("[download] File is larger than max-filesize (999 bytes > 100 bytes). Aborting.", file=sys.stderr)
elif url.endswith("/gone/"):
    sys.exit("ERROR: [Instagram] abc: HTTP Error 404: Not Found")
elif url.endswith("/slow/"):
    time.sleep(10)
else:
    sys.exit("ERROR: something odd")
