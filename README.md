# video-downloader

A small HTTP service that downloads one public video with [yt-dlp](https://github.com/yt-dlp/yt-dlp) and sends the file back. It runs in Docker on a VPS, behind a Cloudflare Tunnel, so no port is open to the internet.

AutoDM (insta-dm) calls it for Reels the Instagram API gives no `media_url` for (Reels with copyrighted audio), then hands the video to Gemini.

## API

The API below is the only thing callers may rely on. A breaking change gets a new `/v2` path, and `/v1` stays until every caller has moved.

### `GET /health`

No auth. `200 {"ok": true, "yt_dlp": "2026.12.12", "cookies": "ok"}`. `cookies` is `ok`, `missing`, or `unreadable` (the container's user, uid 10001, can't read it: see Cookies below).

### `POST /v1/fetch`

```
Authorization: Bearer <DOWNLOADER_TOKEN>
Content-Type: application/json

{"url": "https://www.instagram.com/reel/ABC123/"}
```

**200**: the video bytes. `Content-Type` is `video/mp4` (sometimes `video/webm`), and `Content-Length` is set.

**Errors**: `{"error": "<code>", "retryable": <bool>, "detail": "<text>"}`

| status | error | retryable | meaning |
|---|---|---|---|
| 400 | `bad_request` | no | body isn't `{"url": "<string>"}` |
| 400 | `bad_url` | no | not https, host not in `ALLOWED_HOSTS`, or yt-dlp doesn't support it |
| 401 | `unauthorized` | no | missing or wrong token |
| 404 | `not_found` | no | deleted, private or unavailable |
| 413 | `too_large` | no | over `MAX_BYTES` |
| 429 | `rate_limited` | yes | Instagram is rate-limiting this server |
| 503 | `login_required` | yes | Instagram wants a login: add or refresh `secrets/cookies.txt` |
| 503 | `busy` | yes | another download held the slot for `QUEUE_WAIT_S` |
| 504 | `timeout` | yes | yt-dlp took over `TIMEOUT_S` |
| 502 | `download_failed` | yes | any other yt-dlp failure |
| 500 | `internal` | yes | bug in this service (see the logs) |

`retryable: true` means the same request may work later. `false` means it won't. `detail` is always the service's own text: yt-dlp's output never goes back to the caller, because it can quote the cookies file. A redacted copy goes to the server log (`ytdlp` field).

## How it stays safe

- **No open ports.** Only `cloudflared` reaches the container. Your VPS IP stays hidden.
- **Bearer token** checked in constant time. The service refuses to start with a token under 32 characters.
- **Host allowlist** (`ALLOWED_HOSTS`, default `instagram.com` and its subdomains), https only, and the URL is passed after `--`. Without these checks it would be an open proxy that fetches anything.
- **Limits.** One download at a time (`MAX_CONCURRENCY=1`, since Instagram is wary of bursts from one IP), `TIMEOUT_S` per run with the process killed after it, a `MAX_BYTES` cap, and a 1 GB / 1 CPU container limit.
- **Nothing kept.** Each request gets its own temp folder on a tmpfs, deleted after the response is sent or on any failure.
- **Locked-down container.** Non-root user, all capabilities dropped, `no-new-privileges`, rotated logs.
- **Cookies stay on the server.** They're mounted read-only, and yt-dlp gets a throwaway copy of them.

## Deploy on the VPS

Any Linux VPS with Docker works (Ubuntu 24.04 shown).

1. **Install Docker**
   ```bash
   curl -fsSL https://get.docker.com | sh
   ```
2. **Get the code**
   ```bash
   git clone <this repo> ~/video-downloader && cd ~/video-downloader
   cp .env.example .env && mkdir -p secrets
   sudo chown 10001:10001 secrets && sudo chmod 700 secrets   # the container runs as uid 10001
   ```
3. **Set the token.** Put the output of `openssl rand -hex 32` in `.env` as `DOWNLOADER_TOKEN`. The same value goes into AutoDM as its `DOWNLOADER_TOKEN` secret.
4. **Create the tunnel.** In the Cloudflare dashboard, go to Zero Trust → Networks → Tunnels → Create a tunnel (Cloudflared). Copy the token from the Docker command it shows into `.env` as `TUNNEL_TOKEN`. Under **Public hostname**, add `dl.<your-domain>` → `HTTP` → `downloader:8000`.
5. **Optional extra lock: Cloudflare Access.** Go to Zero Trust → Access → Applications → Self-hosted, set it to `dl.<your-domain>`, and add a policy with Action **Service Auth** that includes a new **service token**. Give AutoDM that token's ID and secret as `DOWNLOADER_ACCESS_ID` and `DOWNLOADER_ACCESS_SECRET`. Cloudflare then drops any request without them before it reaches your server. `/health` then needs the token too, for example `curl -H "CF-Access-Client-Id: …" -H "CF-Access-Client-Secret: …" https://dl.<your-domain>/health`.
6. **Add cookies.** See the next section. They're optional, but Instagram usually needs them.
7. **Start it**
   ```bash
   docker compose up -d --build
   docker compose logs -f downloader
   curl https://dl.<your-domain>/health
   ```
8. **Update yt-dlp daily.** The container takes the newest yt-dlp every time it starts, so restart it once a day:
   ```bash
   (crontab -l 2>/dev/null; echo "15 4 * * * cd $HOME/video-downloader && docker compose restart downloader >/dev/null 2>&1") | crontab -
   ```

### Cookies (Instagram login)

From a server IP, Instagram often answers "login required". yt-dlp then needs the cookies of a logged-in account.

- **Use a spare Instagram account, never your main one.** Automated downloading is against Instagram's terms, and the account whose cookies you use is the one that can get flagged.
- Log in to that account in a private browser window. Export the cookies for `instagram.com` in Netscape format, for example with the "Get cookies.txt LOCALLY" extension, then close the window without logging out.
- Copy the file to the server, then install it so only the container's user (uid 10001) can read it. It's read on every request, so you don't need a restart:
  ```bash
  sudo install -o 10001 -g 10001 -m 600 cookies.txt secrets/cookies.txt && rm cookies.txt
  ```
  Use the same command for every refresh. A plain `cp` leaves the file owned by you, and the container can't read it. `curl https://dl.<your-domain>/health` should then show `"cookies": "ok"`.
- Cookies expire after a few weeks to months. When AutoDM alerts `login_required`, export them again.

## Day to day

```bash
docker compose logs --since 1h downloader     # one JSON line per download: fetch.ok / fetch.failed
docker compose ps                             # health status
git pull && docker compose up -d --build      # deploy a new version
```

Settings (in `.env`): `ALLOWED_HOSTS`, `MAX_BYTES` (60 MB), `TIMEOUT_S` (90), `MAX_CONCURRENCY` (1), `QUEUE_WAIT_S` (60), `COOKIES_FILE` (`/run/secrets/cookies.txt`).

## Develop

```bash
uv sync
uv run pytest
DOWNLOADER_TOKEN=$(openssl rand -hex 32) COOKIES_FILE= uv run uvicorn video_downloader.main:app --reload
```

The tests use a fake yt-dlp ([tests/fake_ytdlp.py](tests/fake_ytdlp.py)), so they never touch Instagram.
