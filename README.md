# Woodlands causeway traffic alert

Tell a Telegram bot when you want to watch the Woodlands checkpoint, and it messages you when the **SG to JB** travel time at Woodlands drops to a threshold you choose.

```
/monitor 60     start watching today; alert me when it is 60 min or less
/status         show the setting and the latest reading
/stop           stop watching
```

Data comes from the public 7-day charts at <https://www.checkpoint.sg/week/>. This project is an unofficial personal tool and is not affiliated with Checkpoint.sg. Be considerate: it makes at most one page view every 15 minutes, only while someone is monitoring.

## How it works

```
 You (Telegram) ──/monitor 60──▶ Cloudflare Worker ◀── cron, every 15 min, 08:00–17:45 SGT
                                   │  keeps the state (on/off, threshold, last reading)
                                   │  replies to commands instantly
                                   │  while monitoring: starts the GitHub workflow
                                   ▼
                             GitHub Actions (this repo)
                               1. opens checkpoint.sg with headless Chromium
                               2. screenshots today's panel  ──▶ chart/YYYY-MM-DD/YYYY-MM-DD_HHMM.png
                               3. reads the red Woodlands SG to JB line (scripts/chart_reader.py)
                               4. reports the number to the Worker
                                   │
                                   ▼
                             Worker alerts you on Telegram when the value drops to your threshold
```

- **Nothing runs when nobody is monitoring.** The Worker checks its own state first, so GitHub Actions is only started while a monitoring session is active.
- **One alert per drop.** You are told when the time first falls to your threshold or below. You are told again only if it rises above and falls back.
- **Monitoring ends itself** at 17:45 SGT. Send `/monitor` again on the next day you want it. If you send it after 17:45, it starts the next morning at 08:00.
- **Out-of-date or unreadable charts** produce one warning message, not one every 15 minutes.
- **Every capture is archived** under `chart/` while monitoring.
- Readings are approximate (read from the chart image) and `100+` means 100 minutes or more. Thresholds from 20 to 100 are accepted, which is the range the chart shows.

### Files

| Path | What it does |
|---|---|
| `worker/src/index.js` | Cloudflare Worker: Telegram commands, 15-minute scheduler, alert rules |
| `worker/wrangler.example.toml` | Worker settings template (copy to `wrangler.toml`, which is git-ignored) |
| `.github/workflows/capture-checkpoint.yml` | Capture workflow. Manual or Worker-started only, no schedule |
| `scripts/capture_traffic.py` | Playwright capture of today's panel |
| `scripts/chart_reader.py` | Reads minutes and chart time from the image |
| `scripts/report.py` | Sends the reading to the Worker |
| `chart/` | Archived captures |

## Setup

You need a free Cloudflare account, a Telegram account and a GitHub account. Do the steps in order. Never paste a secret into a file, an issue or a chat. Type it only where a step says so.

### 1. Create the Telegram bot
1. In Telegram, message **@BotFather**, send `/newbot` and follow the prompts. Keep the **bot token** private.
2. Open your new bot and press **Start**.
3. Find your **chat ID**: message **@userinfobot**, or send your bot a message and open `https://api.telegram.org/bot<TOKEN>/getUpdates` in your browser and read `"chat":{"id":...}`.

### 2. Create a GitHub token for the Worker
GitHub → **Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**:
- **Repository access:** only this repository
- **Permissions → Actions:** Read and write (nothing else)
- **Expiration:** the longest allowed. Put a reminder in your calendar to renew it.

### 3. Deploy the Worker
Needs Node.js. From the `worker/` folder:

```bash
cd worker
cp wrangler.example.toml wrangler.toml
npx wrangler@4 login
npx wrangler@4 kv namespace create STATE      # copy the printed id into wrangler.toml
npx wrangler@4 secret put TELEGRAM_BOT_TOKEN  # paste when prompted
npx wrangler@4 secret put TELEGRAM_CHAT_ID
npx wrangler@4 secret put GITHUB_TOKEN        # the token from step 2
npx wrangler@4 secret put GITHUB_REPO         # owner/name of this repo, e.g. alice/traffic-alert
npx wrangler@4 secret put WEBHOOK_SECRET      # a long random string: run `openssl rand -hex 32`
npx wrangler@4 secret put REPORT_SECRET       # another long random string
npx wrangler@4 deploy                         # prints your Worker URL
```

Keep the two random strings: you need them again below.

### 4. Point Telegram at the Worker
In your terminal (the `read -s` lines keep secrets out of your shell history and screen):

```bash
read -s BOT_TOKEN        # paste the bot token, press Enter
read -s WEBHOOK_SECRET   # paste the same WEBHOOK_SECRET as the Worker
read    WORKER_URL       # e.g. https://traffic-monitor.<your-subdomain>.workers.dev
curl -sS "https://api.telegram.org/bot${BOT_TOKEN}/setWebhook" \
  --data-urlencode "url=${WORKER_URL}/telegram" \
  --data-urlencode "secret_token=${WEBHOOK_SECRET}"
```

### 5. Give GitHub the report address
In the GitHub repo: **Settings → Secrets and variables → Actions → New repository secret**:
- `WORKER_URL`: your Worker URL
- `REPORT_SECRET`: the same `REPORT_SECRET` you gave the Worker

### 6. Test
1. Send your bot `/monitor 100` during 08:00–17:45 SGT. You should get "Monitoring started", then within a minute or two a GO message, because every reading is at or below 100.
2. Send `/status`, then `/stop`.

## Everyday use
Send `/monitor 60` when you want to start. That is all.

## Security notes
- **Secrets** live only in Cloudflare (Worker secrets) and GitHub (Actions secrets). The repo contains none, and `worker/wrangler.toml` is git-ignored.
- The Telegram **webhook** only accepts requests carrying `WEBHOOK_SECRET`, and the Worker ignores any chat except yours.
- The Worker's **/report** endpoint only accepts requests carrying `REPORT_SECRET`. The GitHub side never holds your Telegram token.
- The GitHub token is limited to this repository and to running workflows. If it leaks, revoke it in GitHub settings.
- The workflow has no pull-request trigger, so forks cannot run it or reach its secrets.
- **If you make the repo public**, in the repo's **Settings → Actions → General** require approval for workflow runs from outside collaborators, and keep the workflow permissions as they are. Anyone can still read the archived charts and the Actions logs, and the capture times show when you monitored.
- Do not commit your Worker URL, chat ID or tokens anywhere in the repo.

## Maintenance
- **GitHub token expiry:** the Worker tells you on Telegram if GitHub refuses to start a run (for example, an expired token). Create a new token and run `npx wrangler@4 secret put GITHUB_TOKEN`.
- **If the site changes its layout:** the capture finds today's panel with the two selectors `DAY_WRAPPER` and `DAY_HEADER` at the top of `scripts/capture_traffic.py`. Open <https://www.checkpoint.sg/week/>, right-click the panel, choose **Inspect**, and adjust them. You can test the reader on any saved image with `python3 scripts/chart_reader.py chart/<date>/<file>.png`.
- **If the reader cannot read the chart** (the colours or axes changed), you will get the "Could not read the chart" message.
- **Run a capture by hand:** Actions tab → **Capture checkpoint.sg traffic** → **Run workflow**. It is only reported to Telegram if monitoring is on.
- **Cost:** Cloudflare Workers and KV are free at this volume. GitHub Actions minutes are free and unlimited for public repositories, and about one minute per check for private ones.
