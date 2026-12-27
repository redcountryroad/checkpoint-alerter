#!/usr/bin/env python3
"""GitHub-only mode: no Cloudflare Worker.

An external timer (for example cron-job.org) starts the workflow every 15 minutes.
Each run reads your Telegram commands, keeps its state in state/monitor.json,
and, while monitoring is on, checks the chart and messages you.

  python3 scripts/standalone.py poll            read Telegram, decide whether to capture
  python3 scripts/standalone.py report [IMAGE]  read the chart, alert, save state

Environment (GitHub Actions secrets): TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID.
The rules match worker/src/index.js, so both modes behave the same.
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

SGT = timezone(timedelta(hours=8))
STATE_FILE = Path(__file__).resolve().parent.parent / "state" / "monitor.json"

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
    "<b>Quick start:</b> tap one of the buttons below the message box. "
    "Each one starts watching for 2 hours at 60 minutes or less.\n"
    "\n"
    "<b>Or type your own:</b>\n"
    "<code>/monitor woodlands sgjb 60 2h</code>\n"
    "<code>/monitor tuas jbsg 45 90m</code>\n"
    "<code>/monitor tuas jbsg 45 90m 30m</code>\n"
    "Tap a command above to copy it, then change the numbers.\n"
    "\n"
    "<b>The parts</b>\n"
    "1. Checkpoint: woodlands (red line) or tuas (black line)\n"
    "2. Direction: sgjb (SG to JB) or jbsg (JB to SG)\n"
    "3. Minutes: 20 to 100. I alert you when the time is at or below this.\n"
    "4. Duration: how long to watch, like 90m, 2h or 1h30m (15 minutes to 24 hours)\n"
    "5. Update every (optional): how often I check and message you, from 5m to 60m, like 5m, 30m or 1h. "
    "Without it, every 15m.\n"
    "\n"
    "<b>Other commands</b>\n"
    "/status - show what I am watching and the latest reading\n"
    "/stop - stop watching\n"
    "/help - show this guide\n"
    "/pin - send this guide again and pin it in the chat\n"
    "\n"
    "<b>What you get</b>\n"
    "A message after every check, starting right away, every 15 minutes unless you chose another interval. "
    "Whenever the time is at or below your number you get a GO alert, with sound, on every check. "
    "While it is above your number you get a quiet estimate instead. "
    "Times are read from the chart image, so they are approximate."
)
HELP = GUIDE

def webapp_url():
    """The address of the "Build a watch" mini app (docs/index.html on GitHub Pages).

    Set WEBAPP_URL to override, otherwise it is built from the repository name. Telegram only
    allows these buttons in a private chat, so there is none for a group or channel.
    """
    url = os.environ.get("WEBAPP_URL", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if not url and "/" in repo:
        owner, name = repo.split("/", 1)
        url = f"https://{owner.lower()}.github.io/{name}/"
    try:
        private = int(os.environ.get("TELEGRAM_CHAT_ID", "0")) > 0
    except ValueError:
        private = False
    return url if url.startswith("https://") and private else None


def build_button() -> list:
    url = webapp_url()
    return [[{"text": "Build a watch", "web_app": {"url": url}}]] if url else []


def idle_keyboard() -> dict:
    """Before a watch starts: the mini app, then ready-made commands."""
    return {
        "keyboard": build_button() + [
            ["/monitor woodlands sgjb 60 2h", "/monitor woodlands jbsg 60 2h"],
            ["/monitor tuas sgjb 60 2h", "/monitor tuas jbsg 60 2h"],
            ["/status", "/stop", "/help"],
        ],
        "resize_keyboard": True,
        "is_persistent": True,
    }


def active_keyboard() -> dict:
    """While a watch is running: the commands that matter then, and the mini app for a new one."""
    return {
        "keyboard": [["/status", "/stop"]] + build_button() + [["/help"]],
        "resize_keyboard": True,
        "is_persistent": True,
    }


def keyboard_for(state: dict) -> dict:
    return active_keyboard() if state.get("active") else idle_keyboard()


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


def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        return {"active": False}


def save_state(state: dict) -> None:
    text = json.dumps(state, indent=2, sort_keys=True) + "\n"
    if STATE_FILE.exists() and STATE_FILE.read_text() == text:
        return
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(text)


def telegram(method: str, params: dict):
    """Call the Telegram Bot API. Errors never include the URL (it holds the token)."""
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=json.dumps(params).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)["result"]
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Telegram {method} failed (HTTP {e.code})") from None
    except (urllib.error.URLError, ValueError, KeyError):
        raise RuntimeError(f"Telegram {method} failed") from None


def send(text: str, silent: bool = False, keyboard: dict = None) -> None:
    """Send a Telegram message. silent=True delivers it without a sound or buzz.
    keyboard replaces the button keyboard under the message box."""
    params = {"chat_id": int(os.environ["TELEGRAM_CHAT_ID"]), "text": text, "disable_notification": silent}
    if keyboard:
        params["reply_markup"] = keyboard
    try:
        telegram("sendMessage", params)
    except RuntimeError as e:
        print(e, file=sys.stderr)


def send_guide(text: str = None, keyboard: dict = None) -> "int | None":
    """Send the guide with the button keyboard. Returns the message id."""
    try:
        r = telegram("sendMessage", {"chat_id": int(os.environ["TELEGRAM_CHAT_ID"]), "text": text or GUIDE,
                                     "parse_mode": "HTML", "reply_markup": keyboard or idle_keyboard()})
        return r.get("message_id")
    except RuntimeError as e:
        print(e, file=sys.stderr)
        return None


def send_and_pin(text: str = None, keyboard: dict = None) -> None:
    """Send the guide and pin it. In a group or channel the bot needs permission to pin."""
    chat_id = int(os.environ["TELEGRAM_CHAT_ID"])
    message_id = send_guide(text, keyboard)
    try:
        if message_id is None:
            raise RuntimeError("no message to pin")
        telegram("pinChatMessage", {"chat_id": chat_id, "message_id": message_id, "disable_notification": True})
    except RuntimeError as e:
        print(e, file=sys.stderr)
        send("I could not pin the guide. Pin it yourself: press and hold the message above, then choose Pin. "
             "In a group or channel, make the bot an admin that can pin messages.")


_real_send = send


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

def handle_command(state: dict, now: dict, cmd: str, arg: str, send=send, at=None, pin=None, guide=None) -> None:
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
             f"{until_label(until, now)} SGT, starting now, I will send a GO whenever it is at or below "
             f"{threshold} min, and a quiet estimate when it is above.", keyboard=active_keyboard())
    elif cmd == "stop":
        was = state.get("active")
        state.clear()
        state["active"] = False
        send("Monitoring stopped." if was else "Monitoring was not on.", keyboard=idle_keyboard())
    elif cmd == "status":
        send(describe(state, now))
    elif cmd == "pin":
        (pin or send_and_pin)(GUIDE, keyboard=keyboard_for(state))
    else:  # /start, /help and anything else
        (guide or send)(HELP, keyboard=keyboard_for(state))


def poll(now: dict | None = None, send=send, get_updates=None, owner=None, pin=None, guide=None) -> bool:
    """Read new Telegram messages and return True if a chart check is due."""
    now = now or now_sgt()
    owner = owner if owner is not None else os.environ["TELEGRAM_CHAT_ID"]
    if guide is None and send is _real_send:
        guide = send_guide  # the guide goes out as HTML with the button keyboard
    state = load_state()
    offset = state.pop("offset", None)

    if get_updates is None:
        def get_updates(off):
            return telegram("getUpdates", {"offset": off, "timeout": 0, "allowed_updates": ["message"]})
    try:
        updates = get_updates(offset or 0)
    except RuntimeError as e:
        print(e, file=sys.stderr)  # for example a webhook is set on this bot
        updates = []

    if offset is None:
        # First run: skip any old backlog so stale commands are not obeyed.
        new_offset = max((u["update_id"] for u in updates), default=-1) + 1
    else:
        new_offset = offset
        for u in updates:
            new_offset = u["update_id"] + 1
            msg = u.get("message") or {}
            if str(msg.get("chat", {}).get("id")) != str(owner):
                continue  # ignore everyone except the owner
            text = msg.get("text")
            if "web_app_data" in msg:
                # Sent by the "Build a watch" mini app. Only a /monitor command is accepted from it,
                # and it goes through the same checks as a typed one.
                data = str((msg["web_app_data"] or {}).get("data", ""))[:200]
                parsed_app = parse_command(data)
                if not parsed_app or parsed_app[0] != "monitor":
                    continue
                text = data
            if not text:
                continue
            parsed = parse_command(text)
            if parsed:
                handle_command(state, now, *parsed, send=send, at=msg.get("date"), pin=pin, guide=guide)
            else:
                (guide or send)(HELP, keyboard=keyboard_for(state))

    due = False
    if state.get("active"):
        if now["epoch"] >= state["until"]:
            until = state["until"]
            state.clear()
            state["active"] = False
            send(f"Monitoring ended ({until_label(until, now)} reached). "
                 "Send /monitor <checkpoint> <direction> <minutes> <duration> to start again.",
                 keyboard=idle_keyboard())
        else:
            # Check once per interval even if this runs more often (for example every minute).
            # A new /monitor checks at once. Intervals line up with the clock: :00, :15, :30, :45 for 15.
            slot = now["epoch"] // (state.get("every", DEFAULT_EVERY) * 60)
            due = state.get("slot") != slot
            state["slot"] = slot
    state["offset"] = new_offset
    save_state(state)
    return due


# ---------- alert rules (same as the Worker) ----------

def apply_report(state: dict, report: dict, now: dict, send=send) -> str:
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
        send(f"GO: {label} is about {v} min ({when}), at or below your {state['threshold']} min.{trend}")
        return "alerted"
    # Otherwise just the estimate, quietly.
    send(f"{label}: about {v} min ({when}). Above your {state['threshold']} min, so I will keep checking.{trend}", silent=True)
    return "above"


def report(shot: str, now: dict | None = None, send=send, read=None) -> str:
    now = now or now_sgt()
    state = load_state()
    if not state.get("active"):
        return "ignored"
    if not shot:
        rep = {"ok": False, "error": "the capture step failed"}
    else:
        try:
            if read is None:
                import chart_reader
                read = chart_reader.read_chart
            minutes, hours = read(shot, state.get("checkpoint", "woodlands"), state["direction"])
            rep = {"ok": True, "minutes": minutes, "chart_hours": hours}
        except (ValueError, OSError) as e:
            rep = {"ok": False, "error": str(e)[:200]}
    result = apply_report(state, rep, now, send)
    save_state(state)
    print(f"Result: {result}")
    return result


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "poll":
        due = poll()
        print(f"Capture due: {due}")
        out = os.environ.get("GITHUB_OUTPUT")
        if out:
            with open(out, "a") as f:
                f.write(f"capture={'true' if due else 'false'}\n")
    elif cmd == "report":
        report(sys.argv[2] if len(sys.argv) > 2 else "")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
