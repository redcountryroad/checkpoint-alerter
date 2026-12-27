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
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

SGT = timezone(timedelta(hours=8))
STATE_FILE = Path(__file__).resolve().parent.parent / "state" / "monitor.json"

WINDOW_START = 8 * 60          # 08:00 SGT, in minutes
WINDOW_END = 17 * 60 + 45      # 17:45 SGT: the last check, then monitoring ends
GRACE_END = 17 * 60 + 55       # a run that starts a little late still counts
MIN_THRESHOLD = 20             # the chart axis starts at 20
MAX_THRESHOLD = 100            # ... and tops out at 100+

HELP = (
    "Commands:\n"
    "/monitor <minutes> - watch SG to JB today and tell me when Woodlands is at or below that time (e.g. /monitor 60)\n"
    "/stop - stop monitoring\n"
    "/status - show the current setting and latest reading"
)


# ---------- helpers ----------

def now_sgt() -> dict:
    n = datetime.now(SGT)
    minutes = n.hour * 60 + n.minute
    return {"date": n.strftime("%Y-%m-%d"), "minutes": minutes, "hours": minutes / 60,
            "label": clock(minutes / 60)}


def tomorrow(date_str: str) -> str:
    return (datetime.strptime(date_str, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")


def clock(hours: float) -> str:
    total = int(round(hours * 4) * 15) % (24 * 60)  # nearest 15 minutes
    return f"{total // 60:02d}:{total % 60:02d}"


def parse_command(text: str):
    m = re.match(r"^/(\w+)(?:@\w+)?\s*(.*)$", (text or "").strip(), re.S)
    return (m.group(1).lower(), m.group(2).strip()) if m else None


def parse_threshold(arg: str):
    if not re.fullmatch(r"\d{1,3}", arg):
        return None
    n = int(arg)
    return n if MIN_THRESHOLD <= n <= MAX_THRESHOLD else None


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


def send(text: str) -> None:
    try:
        telegram("sendMessage", {"chat_id": int(os.environ["TELEGRAM_CHAT_ID"]), "text": text})
    except RuntimeError as e:
        print(e, file=sys.stderr)


def describe(state: dict, now: dict) -> str:
    if not state.get("active"):
        return "Not monitoring. Send /monitor <minutes> to start."
    when = "today" if state["date"] == now["date"] else f"from {state['date']} 08:00"
    text = (f"Monitoring {when}: alert when Woodlands SG to JB is at or below "
            f"{state['threshold']} min (checks every 15 min, 08:00-17:45 SGT).")
    last = state.get("last")
    if last:
        v = "100+" if last["minutes"] >= 100 else last["minutes"]
        text += f"\nLatest: about {v} min (chart time ~{last['chartTime']})."
    else:
        text += "\nNo reading yet."
    return text


# ---------- Telegram commands ----------

def handle_command(state: dict, now: dict, cmd: str, arg: str, send=send) -> None:
    if cmd == "monitor":
        threshold = parse_threshold(arg)
        if threshold is None:
            send(f"Please give a number from {MIN_THRESHOLD} to {MAX_THRESHOLD}, e.g. /monitor 60")
            return
        date = tomorrow(now["date"]) if now["minutes"] > WINDOW_END else now["date"]
        state.clear()
        state.update({"active": True, "threshold": threshold, "date": date, "below": None})
        if date == now["date"] and now["minutes"] >= WINDOW_START:
            send(f"Monitoring started: I will alert you when Woodlands SG to JB is at or below "
                 f"{threshold} min. Checking now, then every 15 min until 17:45.")
        elif date == now["date"]:
            send(f"Monitoring set for today at or below {threshold} min. Checks start at 08:00.")
        else:
            send(f"It is past 17:45, so monitoring at or below {threshold} min starts tomorrow at 08:00.")
    elif cmd == "stop":
        was = state.get("active")
        state.clear()
        state["active"] = False
        send("Monitoring stopped." if was else "Monitoring was not on.")
    elif cmd == "status":
        send(describe(state, now))
    else:
        send(HELP)


def poll(now: dict | None = None, send=send, get_updates=None, owner=None) -> bool:
    """Read new Telegram messages and return True if a chart check is due."""
    now = now or now_sgt()
    owner = owner if owner is not None else os.environ["TELEGRAM_CHAT_ID"]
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
            if str(msg.get("chat", {}).get("id")) != str(owner) or not msg.get("text"):
                continue  # ignore everyone except the owner
            parsed = parse_command(msg["text"])
            if parsed:
                handle_command(state, now, *parsed, send=send)
            else:
                send(HELP)

    due = False
    if state.get("active"):
        if state["date"] < now["date"]:
            state.clear()
            state["active"] = False
        elif state["date"] == now["date"]:
            if now["minutes"] > GRACE_END:
                state.clear()
                state["active"] = False
                send("Monitoring ended for today (17:45 passed). Send /monitor <minutes> to start again.")
            else:
                due = now["minutes"] >= WINDOW_START
    state["offset"] = new_offset
    save_state(state)
    return due


# ---------- alert rules (same as the Worker) ----------

def apply_report(state: dict, report: dict, now: dict, send=send) -> str:
    if not state.get("active") or state.get("date") != now["date"]:
        return "ignored"

    if not report.get("ok"):
        if not state.get("readWarned"):
            state["readWarned"] = True
            send(f"Could not read the chart: {str(report.get('error') or 'unknown error')[:200]}")
        return "error"
    minutes, hours = float(report["minutes"]), float(report["chart_hours"])
    state["readWarned"] = False

    # A chart time more than 45 min old, or 20 min ahead, means the page is not current.
    age = now["hours"] - hours
    if age < -0.34 or age > 0.75:
        if not state.get("staleWarned"):
            state["staleWarned"] = True
            send(f"The chart looks out of date (chart time ~{clock(hours)}, now {now['label']}). I will keep checking.")
        return "stale"
    state["staleWarned"] = False

    minutes = int(minutes)
    below = minutes <= state["threshold"]
    state["last"] = {"minutes": minutes, "chartTime": clock(hours), "at": now["label"]}
    should_alert = below and state.get("below") is not True  # alert only on the drop
    state["below"] = below
    if should_alert:
        v = "100+" if minutes >= 100 else minutes
        send(f"GO: Woodlands SG to JB is about {v} min (chart time ~{clock(hours)}), "
             f"at or below your {state['threshold']} min.")
        return "alerted"
    return "still below" if below else "above"


def report(shot: str, now: dict | None = None, send=send, read=None) -> str:
    now = now or now_sgt()
    state = load_state()
    if not shot:
        rep = {"ok": False, "error": "the capture step failed"}
    else:
        try:
            if read is None:
                import chart_reader
                read = chart_reader.read_chart
            minutes, hours = read(shot)
            rep = {"ok": True, "minutes": minutes, "chart_hours": hours}
        except (ValueError, OSError) as e:
            rep = {"ok": False, "error": str(e)[:200]}
    result = apply_report(state, rep, now, send)
    # The last slot of the day: end the session.
    if state.get("active") and state["date"] == now["date"] and now["minutes"] >= WINDOW_END:
        offset = state.get("offset")
        state.clear()
        state.update({"active": False, "offset": offset})
        send("Monitoring ended for today (17:45 reached). Send /monitor <minutes> to start again.")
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
