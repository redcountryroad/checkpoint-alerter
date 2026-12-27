# Checkpoint alerter

Tell a Telegram bot which checkpoint and direction to watch, the travel time you want, and how long to watch. It messages you after every check, every 15 minutes unless you pick another interval from 5 to 60 minutes: a 🟢 GO alert, with sound, whenever the time is at or below your number, and a quiet estimate when it is above.

```
/monitor woodlands sgjb 60 2h   Woodlands, SG to JB: alert me at 60 min or less, watch 2 hours
/monitor tuas jbsg 45 90m       Tuas, JB to SG: alert me at 45 min or less, watch 90 minutes
/monitor tuas jbsg 45 90m 30m   the same, but check and message me every 30 minutes
/status                         show the setting and the latest reading
/stop                           stop watching
/help                           show the guide
/pin                            send the guide again and pin it in the chat
```

Format: `/monitor <checkpoint> <direction> <minutes> <duration> [every]`. The first four are required, in this order. The last one is optional.

| Part | Allowed |
|---|---|
| Checkpoint | `woodlands` (red line on the chart) or `tuas` (black line) |
| Direction | `sgjb` (SG to JB) or `jbsg` (JB to SG). `sg-jb` and `jb-sg` also work |
| Minutes | 20 to 100, the range the chart shows |
| Duration | `90m`, `2h` or `1h30m`, from 15 minutes to 24 hours. The word `for` is optional |
| Every (optional) | How often to check and message you: `5m` to `60m` (also `1h`), for example `30m`. Without it, every 15 minutes. It cannot be longer than the duration. The word `every` is optional |

**Buttons instead of typing.** Send `/start` or `/help` and the bot shows the guide with a keyboard under the message box. The first button, **Build a watch**, opens a small form inside Telegram (a Telegram mini app):

1. Pick the checkpoint (Woodlands or Tuas) and the direction (SG to JB or JB to SG).
2. Pick the minutes (30 to 100, or type your own from 20 to 100), how long to watch (30m to 12h, or type your own such as `5h` or `1h30m`) and how often to update (5m to 1h, or type your own).
3. The form shows the finished command as you go and checks the limits. Press **Start watching**.

It sends the command to the bot as one message, so there is only one wait for the bot to answer (about a minute in mode A, instant in mode B). It works in both modes, because the bot treats what the form sends exactly like a typed command. Nothing is stored or sent anywhere else, and the form is a static page in `docs/`.

- **Setup:** turn on GitHub Pages once: repo **Settings → Pages → Build and deployment → Deploy from a branch → `main` / `docs`**. The page is then at `https://<owner>.github.io/<repo>/`, which is where the bot's button points by default. Set `WEBAPP_URL` (a repository variable or environment value) to host it elsewhere.
- **Private chat only.** Telegram allows this kind of button only in a one-to-one chat with the bot, not in a group or channel. There the bot leaves the button out.
- **Typing still works,** and in the guide a tap on a sample command copies it.
- **Mode B also has a tap-by-tap menu.** Tap `/monitor` on its own and the bot asks checkpoint, direction, minutes, duration and update interval, in one message that updates in place. It answers instantly. Mode A does not offer this, because every tap would wait for the next workflow run.
- **Presets.** The keyboard also has four ready-made buttons (a 2-hour watch at 60 minutes or less, every 15 minutes) plus `/status`, `/stop` and `/help`.

**The keyboard follows your watch.** Once a watch starts, the buttons switch to `/status` and `/stop` (plus `/help`), and **Build a watch** stays so you can start another. After `/stop`, or when the time is up, they switch back to the start buttons.

**Pin the guide:** send `/pin` once. The bot posts the guide and pins it at the top of the chat. In a group or channel, make the bot an admin that is allowed to pin messages, or pin the message yourself.

Data comes from the public 7-day charts at <https://www.checkpoint.sg/week/>. This is an unofficial personal tool and is not affiliated with Checkpoint.sg. Be considerate: it views the page only while someone is monitoring, and at most once per update interval (15 minutes unless the user picks a shorter one, never under 5).

## How it works

1. You send `/monitor woodlands sgjb 60 2h` to your Telegram bot.
2. Every minute (or every 5 or 15 minutes, see the setup below), around the clock, something starts the GitHub workflow in this repo. When you are not monitoring, a run takes a few seconds and does nothing else.
3. While monitoring is on, the workflow opens checkpoint.sg with headless Chromium, screenshots **today's** panel into `chart/YYYY-MM-DD/YYYY-MM-DD_HHMM.png`, and reads the solid line for the checkpoint you chose: red for Woodlands, black for Tuas (`scripts/chart_reader.py`). The chart has two graphs: SG to JB on top and JB to SG below. The dotted lines are last week and are ignored.
4. After every check you get a Telegram message with the current estimate, starting with the first check right after your command. Whenever the time is at or below your threshold, that message is a 🟢 GO alert. Captures are saved to `chart/<date>/`, in a private archive repo if you set one up.

Rules, the same in both modes below:
- **You set the length.** The duration counts from the moment you send the command. When it is up, monitoring ends by itself at the next check and the bot tells you. There is no fixed daily window. Send `/monitor` again to start a new session.
- **GO whenever the condition is met.** After every check where the time is at or below your threshold you get `🟢 GO: Woodlands SG to JB is about 55 min (chart time ~14:30), at or below your 60 min. 3 min lower than the last check.` It makes a sound, on every check, not only the first.
- **A quiet estimate otherwise.** After every check where the time is above your threshold you get `Woodlands SG to JB: about 72 min (chart time ~14:15). Above your 60 min, so I will keep checking.` It arrives without a sound or buzz. The first check, right after `/monitor`, follows the same rules.
- **One session at a time.** A new `/monitor` replaces the old one.
- **Out-of-date or unreadable charts** produce one warning, not one every check.
- **Every capture is archived** under `chart/<date>/`, either in this repo or, if you set it up, in a separate private repo (see "Keep captures private").
- Readings are approximate, read from the chart image. `100+` means 100 minutes or more. Late at night the chart can be nearly empty, so you may get a "could not read" or "out of date" message then.

## Choose a mode

Who starts the workflow, and where the state lives, is the only difference.

| | **A. GitHub-only + cron-job.org** | **B. Cloudflare Worker** |
|---|---|---|
| Timer | [cron-job.org](https://cron-job.org) calls the GitHub API | The Worker's own free cron trigger |
| Telegram commands | Read by the workflow on every run: about a minute if the job runs every minute, up to 15 min if every 15 | Answered instantly by the Worker |
| State | `state/monitor.json` in this repo (visible if the repo is public) | Cloudflare KV, private |
| Runs while idle | 96 short runs a day (every 15 min), 288 (every 5 min) or 1,440 (every minute), free in a public repo | None |
| Accounts needed | GitHub, Telegram, cron-job.org | GitHub, Telegram, Cloudflare |

Use **one** mode per bot. Both read Telegram updates, so they cannot run together on the same bot. Pick A for the least setup, or B for instant replies and no idle runs.

Never paste a secret into a file, an issue or a chat. Type it only where a step says so.

## Settings and decisions

These are the choices the project was built around.

| Topic | Decision |
|---|---|
| Repository | Public, so GitHub Actions minutes are unlimited. No secrets, tokens, chat IDs or personal details are stored in it. Commits use a GitHub `noreply` address |
| Command | `/monitor <checkpoint> <direction> <minutes> <duration> [every]`. The first four are required, with the checkpoint first and then the direction. `every` is optional (5m to 60m, default 15m) |
| Checkpoints | `woodlands` (red line) and `tuas` (black line) |
| Directions | `sgjb` (SG to JB, top graph) and `jbsg` (JB to SG, bottom graph) |
| Threshold | 20 to 100 minutes, the range the chart shows. A GO is sent on every check where the reading is at or below it |
| Updates | A message after every check, every 15 minutes by default or the 5 to 60 minutes the user chose, starting with the first. At or below your threshold: a GO alert with sound, every check. Above it: a quiet estimate. Silence means a problem |
| Duration | Chosen by the user each time: 15 minutes to 24 hours, counted from when the command was sent. No fixed daily window |
| Check rate | User-chosen: 5 to 60 minutes (default 15), lined up with the clock, around the clock while monitoring. The chart itself changes about every 15 minutes, so intervals under 15 minutes can repeat the same reading, which the message shows as "Same as the last check" |
| Timer | cron-job.org calls the GitHub API (mode A, the reference setup), every minute (needed for intervals under 15 minutes) or every 15 minutes. The Cloudflare Worker (mode B) is the alternative and the only one with the full button menu |
| Runner | `ubuntu-24.04`, pinned. `ubuntu-latest` moved to 26.04, which this Playwright version does not support |
| Capture | Headless Chromium at 3x scale of the 7-day page, cropped to today's panel. Every capture is archived as `chart/<date>/<date>_<time>.png`. In the reference setup they go to a separate private repo, so the public repo shows no capture times or charts |
| Stale chart | A chart time more than 45 minutes old or 20 minutes ahead gives one warning |
| Warnings | Unreadable or out-of-date charts, and GitHub dispatch failures (mode B), are reported once, not every check. While the chart cannot be read there is no estimate to send |
| Bot access | Only your own chat ID is obeyed. The first run after setup skips old messages |
| Guide | A short guide (about 650 characters): the Build a watch button, two example commands, the five parts and the other commands. `/start`, `/help` and `/pin` send it with a button keyboard. `/pin` pins it in the chat |
| Messages | `🟢 GO: …` with sound at or below the threshold, every check. A quiet estimate above it. "Monitoring started" and "Monitoring ended" bracket a session. The keyboard switches between the start buttons and `/status` `/stop` |
| Constructor | A Telegram mini app ("Build a watch", `docs/index.html` on GitHub Pages) builds the command from taps and typed values (minutes 20 to 100, duration 15m to 24h, interval 5m to 60m) and sends it as one message. Works in both modes. Private chats only. Mode B also has a tap-by-tap menu |
| Holidays | Not used. Monitoring runs when you ask for it, on any day |

**Accuracy.** Readings come from the chart image, so they are approximate, usually within a few minutes. For **Woodlands SG to JB**, the black Tuas dot can sit on top of the red end point, which can make that one read a few minutes high. This is noticeable only if your threshold is close to the current time.

## Keep captures private (optional)

By default captures are committed to this repo. If this repo is public, that publishes the charts and the times you monitored. To keep them elsewhere, use a separate **private** repo as the archive. The workflow stays here, so its minutes stay free, and each capture is uploaded to the archive through GitHub's file API. The archive repo is never cloned, so it can be large.

1. Create a private repo for the archive (or use an existing one). It needs at least one commit on its default branch.
2. Create a fine-grained token (Settings → Developer settings → Fine-grained tokens): **Repository access:** only the archive repo. **Permissions → Contents:** Read and write. Nothing else.
3. Add two secrets to **this** repo (Settings → Secrets and variables → Actions):
   - `ARCHIVE_TOKEN`: the token from step 2
   - `ARCHIVE_REPO`: the archive repo as `owner/name`
4. Done. Captures now go to `chart/<date>/` in the archive repo, and only `state/monitor.json` is committed here. With the secrets unset, the workflow commits captures here as before.

If an upload fails, the run logs a warning, the alert still goes out, and that one image is not saved anywhere.

Already-committed captures stay in this repo's history. To remove them, copy them to the archive and then rewrite the history (for example with `git filter-branch --index-filter 'git rm -r --cached --ignore-unmatch -q chart' -- --all`, then `git push --force`). Commit URLs may still work for a while after that. If that matters, ask GitHub Support to purge the cached views, or recreate the repo.

## Common steps (both modes)

### 1. Create the Telegram bot
1. In Telegram, message **@BotFather**, send `/newbot` and follow the prompts. Keep the **bot token** private. To reuse an existing bot, you can use its token.
2. Open your bot and press **Start**.
3. Find your **chat ID**: message **@userinfobot**, or send your bot a message and open `https://api.telegram.org/bot<TOKEN>/getUpdates` in your browser and read `"chat":{"id":...}`.

### 2. Create a GitHub token that can start the workflow
GitHub → **Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**:
- **Repository access:** only this repository
- **Permissions → Actions:** Read and write (nothing else)
- **Expiration:** the longest allowed. Put a reminder in your calendar to renew it.

## Mode A: GitHub-only with cron-job.org

### A1. Add the repo secrets
Repo → **Settings → Secrets and variables → Actions → New repository secret**:
- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHAT_ID`

Do **not** add `WORKER_URL`: its presence switches the workflow to Worker mode.

### A2. Make sure the bot has no webhook
If this bot was ever used with a webhook, clear it once (it is the only way `getUpdates` works):
```bash
read -s BOT_TOKEN
curl -sS "https://api.telegram.org/bot${BOT_TOKEN}/deleteWebhook"
```

### A3. Create the cron-job.org job
1. In cron-job.org **Settings**, set the timezone to `Asia/Singapore`.
2. **Create cronjob**:
   - **URL:** `https://api.github.com/repos/<owner>/<repo>/actions/workflows/capture-checkpoint.yml/dispatches`
   - **Schedule:** pick **Every 1 minute** (`* * * * *`), which lets users choose any interval from 5 to 60 minutes and gets commands answered in about a minute. **Every 15 minutes** (`*/15 * * * *`) also works if you only need the 15-minute default. Do not limit the hours: a session can start at any time.
   - **Advanced → Request method:** `POST`
   - **Headers:**
     - `Authorization: Bearer <your GitHub token from step 2>`
     - `Accept: application/vnd.github+json`
     - `X-GitHub-Api-Version: 2022-11-28`
     - `User-Agent: cron-job.org`
   - **Request body:** `{"ref":"main"}`
   - Turn on **Notify on failure**.
3. Use **Test run**. HTTP **204** means success, and a run appears in the repo's **Actions** tab.

**Match the job to the intervals you offer.** The job decides how often the bot can act, so it must run at least as often as the shortest interval a user can pick. For 5-minute updates, run the job every minute (`* * * * *`, recommended) or every 5 minutes (`*/5 * * * *`). If the job runs every 15 minutes, a 5-minute or 10-minute choice still only gets a check every 15. Running every minute also makes the bot answer your commands within about a minute. The chart is checked only when the chosen interval is due, so captures are not affected. It does use 1,440 short runs a day, free in a public repo but not in a private one.

### A4. Turn on the Build a watch form (optional)
In the repo: **Settings → Pages → Build and deployment → Deploy from a branch → `main` / `docs` → Save**. After a minute the form is live at `https://<owner>.github.io/<repo>/`, and the bot's **Build a watch** button opens it. Nothing else to configure: the bot builds the address from the repository name. Send `/start` once so the button appears.

### A5. Use it
Send `/monitor woodlands sgjb 60 2h`. The workflow answers on its next run, so allow up to 15 minutes for the first reply (about a minute if you set the job to run every minute). When monitoring is off, each run takes a few seconds and does not install or open a browser.

The first run after setup ignores any messages already waiting for the bot (to avoid obeying old commands), so send your first `/monitor` after that run. The duration counts from when you sent the message, not from when the workflow reads it.

## Mode B: Cloudflare Worker

Needs Node.js and a free Cloudflare account. The Worker's cron runs every 5 minutes (set in `worker/wrangler.example.toml`), the shortest interval a user can pick.

### B1. Deploy the Worker
From the `worker/` folder:

```bash
cd worker
cp wrangler.example.toml wrangler.toml
npx wrangler@4 login
npx wrangler@4 kv namespace create STATE      # copy the printed id into wrangler.toml
npx wrangler@4 secret put TELEGRAM_BOT_TOKEN  # paste when prompted
npx wrangler@4 secret put TELEGRAM_CHAT_ID
npx wrangler@4 secret put GITHUB_TOKEN        # the token from common step 2
npx wrangler@4 secret put GITHUB_REPO         # owner/name of this repo
npx wrangler@4 secret put WEBHOOK_SECRET      # a long random string: run `openssl rand -hex 32`
npx wrangler@4 secret put REPORT_SECRET       # another long random string
npx wrangler@4 deploy                         # prints your Worker URL
```

Keep the two random strings: you need them again below.

### B2. Point Telegram at the Worker
The `read -s` lines keep secrets out of your shell history and screen:

```bash
read -s BOT_TOKEN        # paste the bot token, press Enter
read -s WEBHOOK_SECRET   # paste the same WEBHOOK_SECRET as the Worker
read    WORKER_URL       # e.g. https://traffic-monitor.<your-subdomain>.workers.dev
curl -sS "https://api.telegram.org/bot${BOT_TOKEN}/setWebhook" \
  --data-urlencode "url=${WORKER_URL}/telegram" \
  --data-urlencode "secret_token=${WEBHOOK_SECRET}" \
  --data-urlencode 'allowed_updates=["message","callback_query"]'
```

### B3. Give GitHub the report address
Repo → **Settings → Secrets and variables → Actions → New repository secret**:
- `WORKER_URL`: your Worker URL
- `REPORT_SECRET`: the same `REPORT_SECRET` you gave the Worker

Do **not** add `TELEGRAM_BOT_TOKEN` to GitHub in this mode: the Worker sends all messages.

### B4. Test
Send `/monitor woodlands sgjb 100 15m`. You should get "Monitoring started", then within a minute or two a 🟢 GO message, because every reading is at or below 100. Then `/status` and `/stop`. Also tap `/monitor` on its own and walk through the buttons (checkpoint, direction, minutes, duration, update interval), and try **Build a watch** if you turned on Pages. Try `/monitor tuas jbsg 100 15m 5m` too, and `/pin`.

## Files

| Path | What it does |
|---|---|
| `.github/workflows/capture-checkpoint.yml` | The workflow. Started from outside, no schedule inside |
| `scripts/capture_traffic.py` | Playwright capture of today's panel |
| `scripts/chart_reader.py` | Reads minutes and chart time for both checkpoints and both directions from the image |
| `scripts/standalone.py` | Mode A: Telegram commands, state and alert rules |
| `scripts/report.py` | Mode B: sends the reading to the Worker |
| `scripts/archive.py` | Optional: uploads a capture to a separate private repo |
| `docs/index.html` | The "Build a watch" mini app, served by GitHub Pages |
| `worker/src/index.js` | Mode B: the Cloudflare Worker (commands, scheduler, alert rules) |
| `worker/wrangler.example.toml` | Worker settings template (copy to `wrangler.toml`, which is git-ignored) |
| `state/monitor.json` | Mode A only: on/off, checkpoint, direction, threshold, end time, last reading |
| `chart/` | Archived captures (here, or in the private archive repo if configured) |

## Security notes
- **The mini app page is public** (GitHub Pages) but holds no secrets. It loads only Telegram's own script, stores nothing, and only builds a command that you then send to your own bot. The bot accepts nothing but a `/monitor` command from it, runs the same checks as for typed text, and ignores other chats.
- **Secrets** (including the optional `ARCHIVE_TOKEN` and `ARCHIVE_REPO`) live only in GitHub Actions secrets (and Cloudflare Worker secrets in mode B). The repo contains none, and `worker/wrangler.toml` is git-ignored. The cron-job.org job stores your GitHub token in its own settings, never in the repo.
- Only messages from **your chat ID** are obeyed. In mode B the webhook also requires `WEBHOOK_SECRET`, and the Worker's `/report` endpoint requires `REPORT_SECRET`.
- The GitHub token is limited to this repository and to running workflows. If it leaks, revoke it in GitHub settings.
- The workflow has no pull-request trigger, so forks cannot run it or read its secrets.
- **If your repo is public:** in **Settings → Actions → General**, require approval for workflow runs from outside collaborators. Anyone can read the Actions logs and (mode A) `state/monitor.json`, and the archived charts too unless you use a private archive repo. The capture times (when archived here) and `state/monitor.json` show when you monitored and which checkpoint, direction and threshold you chose. They hold no names, tokens or chat IDs.
- Do not commit your Worker URL, chat ID or tokens anywhere in the repo. Every value in this README in angle brackets, such as `<TOKEN>` or `<owner>`, is a placeholder.
- **Keep your identity out of commits:** in GitHub **Settings → Emails**, turn on **Keep my email addresses private** and **Block command line pushes that expose my email**. Commit with your `…@users.noreply.github.com` address.
- Before publishing a fork, search it for leftovers, for example `git grep -nEi "token|secret|@gmail|chat_id"`, and check `git log --format='%ae' | sort -u`.

## Troubleshooting
- **cron-job.org shows 401 or 403:** the GitHub token is wrong, expired, or lacks **Actions: Read and write** on this repository.
- **cron-job.org shows 404:** check `<owner>/<repo>` in the URL and that the workflow file is `capture-checkpoint.yml` on the `main` branch.
- **The bot never replies (mode A):** the bot may still have a webhook. Repeat step A2. Also check that `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` are set as repo secrets and that `WORKER_URL` is not.
- **The bot says "Please send a checkpoint, a direction, a time and a duration".** The first four parts are needed, in that order, and the duration needs a unit: `/monitor woodlands sgjb 60 2h`. A bare `2` is not accepted. The optional last part is 5m to 60m and cannot be longer than the duration.
- **No Build a watch button:** send `/start` once so the bot refreshes your keyboard. The button appears only in a one-to-one chat with the bot, and only if the bot can work out the form's address (it uses the repo name, or `WEBAPP_URL`).
- **Build a watch opens a "404" page:** turn on GitHub Pages (step A4) and wait a minute.
- **Start watching does nothing:** the form only sends when opened from the Build a watch button inside Telegram. In a normal browser it shows the command with a Copy button instead.
- **My first `/monitor` was ignored (mode A):** the first run skips messages sent before it. Send the command again after that run finishes.
- **No estimates arriving:** check that cron-job.org runs at least as often as the interval you chose (every minute is safest), send `/status` to see the latest reading, and open the run in the **Actions** tab to read its log. Logs never print tokens.
- **If a token is ever exposed** (pasted in a chat, issue or commit): revoke it straight away, with `/revoke` in @BotFather for the bot token or in GitHub settings for the GitHub token, then update the secret where it is stored.

## Maintenance
- **GitHub token expiry:** renew the token before it expires. In mode A, update the Authorization header in cron-job.org. In mode B, run `npx wrangler@4 secret put GITHUB_TOKEN`; the Worker also messages you if GitHub refuses a run.
- **If the site changes its layout:** the capture finds today's panel with the selectors `DAY_WRAPPER` and `DAY_HEADER` at the top of `scripts/capture_traffic.py`. Open <https://www.checkpoint.sg/week/>, right-click the panel, choose **Inspect**, and adjust them. Test the reader on any saved image with `python3 scripts/chart_reader.py chart/<date>/<file>.png`.
- **If the reader cannot read the chart** (colours or axes changed), you will get a "Could not read the chart" message.
- **If a run fails at "Install dependencies" with "Playwright does not support chromium on ubuntu…":** the runner image changed. The workflow pins `ubuntu-24.04`. Move to a newer image only after upgrading the Playwright version in `requirements.txt` to one that supports it.
- **Run a capture by hand:** Actions tab → **Capture checkpoint.sg traffic** → **Run workflow**.
- **Cost:** GitHub Actions minutes are free and unlimited for public repositories. Private repositories get a monthly allowance, and mode A (which runs all day) would use most of it, so prefer mode B there. Cloudflare Workers and KV are free at this volume.
