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
elif url.endswith("/slow-child/"):
    # like yt-dlp starting ffmpeg: a child that would outlive a plain kill
    import subprocess
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    (out.parent.parent / "child.pid").write_text(str(child.pid))
    time.sleep(10)
elif url.endswith("/leaky/"):
    sys.exit(".instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\t123456%3AabcDEF\nERROR: bad cookie row sessionid=123456%3AabcDEFghiJKLmnoPQR")
else:
    sys.exit("ERROR: something odd")
