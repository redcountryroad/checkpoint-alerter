#!/usr/bin/env python3
"""GitHub-only mode: no Cloudflare Worker. Shared rules and the entry point.

An external timer (for example cron-job.org) starts the workflow every minute or so.
Each run reads Telegram messages from every user who joined with an invite, keeps their watches
in a private state file, and, while any watch is due, checks the chart and messages each user.

  python3 scripts/standalone.py poll            read Telegram, decide whether to capture
  python3 scripts/standalone.py report [IMAGE]  read the chart once, alert every user who is due

This file holds the rules (parsing, messages, alert logic). scripts/multiuser.py holds the users,
the invites, the private state and the Telegram plumbing.

Environment (GitHub Actions secrets): TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID (the admin), and for
more than one user ARCHIVE_TOKEN and ARCHIVE_REPO (the private repo that holds the state).
"""
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

SGT = timezone(timedelta(hours=8))

MIN_THRESHOLD = 20             # the chart axis starts at 20
MAX_THRESHOLD = 100            # ... and tops out at 100+
MIN_DURATION = 15              # shortest monitoring time, in minutes
MAX_DURATION = 24 * 60         # longest: 24 hours
MIN_EVERY = 5                  # how often to check and update: 5 to 60 minutes
MAX_EVERY = 60
DEFAULT_EVERY = 15             # the chart itself changes about every 15 minutes

CHECKPOINTS = {"woodlands": "Woodlands", "tuas": "Tuas"}
DIRECTIONS = {"sgjb": "SG to JB", "jbsg": "JB to SG"}

# Sent as Telegram HTML: a tap on <code> text copies it. < and > are written as &lt; and &gt;.
GUIDE = (
    "<b>Checkpoint Alerter guide</b>\n"
    "\n"
    "\u23F3 <b>Heads up:</b> the bot can take up to 1 minute to reply. After you press Start or send a "
    "command, give it a moment before you build a watch.\n"
    "\n"
    "I watch the Woodlands or Tuas causeway travel time and message you every 15 minutes (or the interval "
    "you pick). When the time is at or below your number you get a \U0001F7E2 GO with sound.\n"
    "\n"
    "<b>Start a watch</b>\n"
    "Tap <b>Build a watch</b> below, choose your options and press Start. Or type:\n"
    "<code>/monitor woodlands sgjb 60 2h</code>\n"
    "<code>/monitor tuas jbsg 45 90m 30m</code>\n"
    "\n"
    "<b>Checkpoint</b> woodlands or tuas\n"
    "<b>Direction</b> sgjb (SG to JB) or jbsg (JB to SG)\n"
    "<b>Minutes</b> 20 to 100. GO when the time is at or below this\n"
    "<b>Duration</b> how long to watch, 15m to 24h, like 90m or 2h\n"
    "<b>Every</b> (optional) update interval, 5m to 60m. Default 15m\n"
    "\n"
    "<b>Other commands</b>\n"
    "/status  show your current watch\n"
    "/stop  stop watching\n"
    "/help  show this guide\n"
    "/pin  pin this guide\n"
    "/forget  leave the bot and delete your data\n"
    "\n"
    "Times come from the chart image, so they are approximate."
)
# What invited people see: /pin is for the admin only, so it is not listed for them.
GUIDE_USER = GUIDE.replace("/pin  pin this guide\n", "")
HELP = GUIDE

def webapp_url(chat_id=None):
    """The address of the "Build a watch" mini app (docs/index.html on GitHub Pages).

    Set WEBAPP_URL to override, otherwise it is built from the repository name. Telegram only
    allows these buttons in a private chat (a positive chat id), so there is none for a group.
    """
    url = os.environ.get("WEBAPP_URL", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if not url and "/" in repo:
        owner, name = repo.split("/", 1)
        url = f"https://{owner.lower()}.github.io/{name}/"
    try:
        private = int(chat_id if chat_id is not None else os.environ.get("TELEGRAM_CHAT_ID", "0")) > 0
    except ValueError:
        private = False
    return url if url.startswith("https://") and private else None


def build_button(chat_id=None) -> list:
    url = webapp_url(chat_id)
    return [[{"text": "Build a watch", "web_app": {"url": url}}]] if url else []


def idle_keyboard(chat_id=None) -> dict:
    """Before a watch starts: the mini app, then ready-made commands."""
    return {
        "keyboard": build_button(chat_id) + [
            ["/monitor woodlands sgjb 60 2h", "/monitor woodlands jbsg 60 2h"],
            ["/monitor tuas sgjb 60 2h", "/monitor tuas jbsg 60 2h"],
            ["/status", "/stop", "/help"],
        ],
        "resize_keyboard": True,
        "is_persistent": True,
    }


def active_keyboard(chat_id=None) -> dict:
    """While a watch is running: the commands that matter then, and the mini app for a new one."""
    return {
        "keyboard": [["/status", "/stop"]] + build_button(chat_id) + [["/help"]],
        "resize_keyboard": True,
        "is_persistent": True,
    }


def keyboard_for(state: dict, chat_id=None) -> dict:
    return active_keyboard(chat_id) if state.get("active") else idle_keyboard(chat_id)


# ---------- helpers ----------

def now_sgt() -> dict:
    n = datetime.now(SGT)
    minutes = n.hour * 60 + n.minute
    return {"date": n.strftime("%Y-%m-%d"), "minutes": minutes, "hours": minutes / 60,
            "label": clock(minutes / 60), "epoch": int(time.time())}


def clock(hours: float) -> str:
    total = int(round(hours * 4) * 15) % (24 * 60)  # nearest 15 minutes
    return f"{total // 60:02d}:{total % 60:02d}"


def until_label(until: int, now: dict) -> str:
    """The end time in Singapore time, with the date when it is not today."""
    t = datetime.fromtimestamp(until, SGT)
    text = t.strftime("%H:%M")
    return text if t.strftime("%Y-%m-%d") == now["date"] else f"{text} on {t.strftime('%a %d %b')}"


def parse_command(text: str):
    m = re.match(r"^/(\w+)(?:@\w+)?\s*(.*)$", (text or "").strip(), re.S)
    return (m.group(1).lower(), m.group(2).strip()) if m else None


def parse_threshold(arg: str):
    if not re.fullmatch(r"\d{1,3}", arg):
        return None
    n = int(arg)
    return n if MIN_THRESHOLD <= n <= MAX_THRESHOLD else None


def parse_checkpoint(text: str):
    t = text.lower()
    return t if t in CHECKPOINTS else None


def parse_direction(text: str):
    """'sgjb', 'SG-JB', 'sg2jb' -> 'sgjb'; 'jbsg' likewise; anything else -> None."""
    t = re.sub(r"[-_]", "", text.lower()).replace("2", "to").replace("to", "")
    return t if t in DIRECTIONS else None


def parse_span(text: str):
    """'90m', '2h', '1h30m' -> minutes, or None if it is not a time span."""
    m = re.fullmatch(r"(?:(\d{1,2})h)?(?:(\d{1,4})m)?", text.lower())
    if not m or not (m.group(1) or m.group(2)):
        return None
    return int(m.group(1) or 0) * 60 + int(m.group(2) or 0)


def parse_duration(text: str):
    """How long to watch: 15 minutes to 24 hours, or None."""
    total = parse_span(text)
    return total if total is not None and MIN_DURATION <= total <= MAX_DURATION else None


def parse_every(text: str):
    """How often to check and update: 5 to 60 minutes, or None."""
    total = parse_span(text)
    return total if total is not None and MIN_EVERY <= total <= MAX_EVERY else None


def parse_monitor(arg: str):
    """'woodlands sgjb 60 2h [30m]' -> (checkpoint, direction, threshold, duration, every), or None.

    The words "for" and "every" are optional: 'tuas jbsg 45 for 90m every 30m'.
    """
    parts = [p for p in arg.lower().split() if p not in ("for", "every")]
    if len(parts) not in (4, 5):
        return None
    every = parse_every(parts[4]) if len(parts) == 5 else DEFAULT_EVERY
    parsed = (parse_checkpoint(parts[0]), parse_direction(parts[1]),
              parse_threshold(parts[2]), parse_duration(parts[3]), every)
    return None if None in parsed else parsed


def label_of(state: dict) -> str:
    return f"{CHECKPOINTS[state.get('checkpoint', 'woodlands')]} {DIRECTIONS[state['direction']]}"


def describe(state: dict, now: dict) -> str:
    if not state.get("active"):
        return "Not monitoring. Send /monitor <checkpoint> <direction> <minutes> <duration> [every] to start, e.g. /monitor woodlands sgjb 60 2h"
    text = (f"Monitoring {label_of(state)}: alert when it is at or below "
            f"{state['threshold']} min. A message every {state.get('every', DEFAULT_EVERY)} min until "
            f"{until_label(state['until'], now)} SGT.")
    last = state.get("last")
    if last:
        v = "100+" if last["minutes"] >= 100 else last["minutes"]
        text += f"\nLatest: about {v} min (chart time ~{last['chartTime']})."
    else:
        text += "\nNo reading yet."
    return text


# ---------- Telegram commands ----------

def handle_command(state: dict, now: dict, cmd: str, arg: str, send, at=None, pin=None, guide=None,
                   chat_id=None) -> None:
    """Run one command for one user. `state` is that user's watch and is changed in place.

    send(text, silent=False, keyboard=None), guide(text, keyboard=None) and pin(text, keyboard=None)
    deliver to that user's chat. chat_id only decides whether the Build a watch button is offered.
    """
    guide = guide or (lambda text, keyboard=None: send(text, keyboard=keyboard))
    pin = pin or guide
    if cmd == "monitor":
        parsed = parse_monitor(arg)
        if parsed is None:
            send("Please send a checkpoint, a direction, a time and a duration, for example "
                 "/monitor woodlands sgjb 60 2h\n"
                 "Checkpoint: woodlands or tuas. Direction: sgjb or jbsg. Minutes: 20 to 100. "
                 "Duration: 15m to 24h (like 90m, 2h or 1h30m).\n"
                 "Optional last part, how often to check and message you: 5m to 60m, like "
                 "/monitor woodlands sgjb 60 2h 30m. Without it, every 15m.")
            return
        checkpoint, direction, threshold, duration, every = parsed
        if every > duration:
            send(f"The update interval ({every}m) cannot be longer than the time you are watching ({duration}m).")
            return
        until = int(at or now["epoch"]) + duration * 60  # counted from when you sent it
        state.clear()
        state.update({"active": True, "checkpoint": checkpoint, "direction": direction, "threshold": threshold,
                      "until": until, "every": every, "below": None})
        send(f"Monitoring started: {CHECKPOINTS[checkpoint]} {DIRECTIONS[direction]}. Every {every} min until "
             f"{until_label(until, now)} SGT, starting now, I will send a \U0001F7E2 GO whenever it is at or below "
             f"{threshold} min, and a quiet estimate when it is above.", keyboard=active_keyboard(chat_id))
    elif cmd == "stop":
        was = state.get("active")
        state.clear()
        state["active"] = False
        send("Monitoring stopped." if was else "Monitoring was not on.", keyboard=idle_keyboard(chat_id))
    elif cmd == "status":
        send(describe(state, now))
    elif cmd == "pin":
        pin(GUIDE, keyboard=keyboard_for(state, chat_id))
    else:  # /start, /help and anything else
        guide(HELP, keyboard=keyboard_for(state, chat_id))


# ---------- alert rules (same as the Worker) ----------

def apply_report(state: dict, report: dict, now: dict, send) -> str:
    if not state.get("active"):
        return "ignored"
    label = label_of(state)

    if not report.get("ok"):
        if not state.get("readWarned"):
            state["readWarned"] = True
            send(f"Could not read the chart: {str(report.get('error') or 'unknown error')[:200]}")
        return "error"
    minutes, hours = float(report["minutes"]), float(report["chart_hours"])
    state["readWarned"] = False

    # A chart time more than 45 min old, or 20 min ahead, means the page is not current.
    age = (now["hours"] - hours + 12) % 24 - 12  # wraps around midnight
    if age < -0.34 or age > 0.75:
        if not state.get("staleWarned"):
            state["staleWarned"] = True
            send(f"The chart looks out of date (chart time ~{clock(hours)}, now {now['label']}). I will keep checking.")
        return "stale"
    state["staleWarned"] = False

    minutes = int(minutes)
    previous = (state.get("last") or {}).get("minutes")
    below = minutes <= state["threshold"]
    state["last"] = {"minutes": minutes, "chartTime": clock(hours), "at": now["label"]}
    state["below"] = below
    v = "100+" if minutes >= 100 else minutes
    when = f"chart time ~{clock(hours)}"
    if previous is None or minutes >= 100 or previous >= 100:
        trend = ""
    elif minutes == previous:
        trend = " Same as the last check."
    else:
        trend = f" {abs(minutes - previous)} min {'higher' if minutes > previous else 'lower'} than the last check."
    if below:
        # The condition is met: a GO, with sound, on every check.
        send(f"\U0001F7E2 GO: {label} is about {v} min ({when}), at or below your {state['threshold']} min.{trend}")
        return "alerted"
    # Otherwise just the estimate, quietly.
    send(f"{label}: about {v} min ({when}). Above your {state['threshold']} min, so I will keep checking.{trend}", silent=True)
    return "above"


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd not in ("poll", "report"):
        sys.exit(__doc__)
    import multiuser  # the users, invites, private state and Telegram plumbing
    if cmd == "poll":
        due = multiuser.run_poll()
        print(f"Capture due: {due}")
        out = os.environ.get("GITHUB_OUTPUT")
        if out:
            with open(out, "a") as f:
                f.write(f"capture={'true' if due else 'false'}\n")
    else:
        multiuser.run_report(sys.argv[2] if len(sys.argv) > 2 else "")


if __name__ == "__main__":
    main()
