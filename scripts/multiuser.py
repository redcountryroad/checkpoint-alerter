#!/usr/bin/env python3
"""Users, invites, private state and Telegram plumbing for the GitHub-only mode.

standalone.py holds the rules (parsing, messages, alert logic) and calls run_poll and run_report
from here. Nobody is added by hand. The admin (TELEGRAM_CHAT_ID) creates invite links; a person who
opens one and presses Start joins, and then has their own watch, alerts and keyboard. One chart
capture serves everybody, so the load on the chart site does not grow with the number of users.

State is a JSON file in a PRIVATE repo (ARCHIVE_REPO, written with ARCHIVE_TOKEN through the contents
API, never cloned). It holds Telegram chat IDs, so it must never be in a public repo: without a private
repo configured only the admin can use the bot and invites are switched off.

Environment: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID (the admin), ARCHIVE_TOKEN, ARCHIVE_REPO,
optional MAX_USERS (default 100). Nothing here prints chat IDs, names or tokens.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import standalone as core

REPO_ROOT = Path(__file__).resolve().parent.parent
LEGACY_FILE = REPO_ROOT / "state" / "monitor.json"   # the old single-user state (a public file)
STATE_PATH = "bot/state.json"                         # inside the private repo
MAX_USERS = int(os.environ.get("MAX_USERS") or 100)
RETRIES = 3                                           # a failed read is retried on the next runs, this many times
INVITE_TTL = 7 * 24 * 3600                            # a single-use link stops working after 7 days
CODE_RE = re.compile(r"[A-Za-z0-9_-]{6,64}")
BOT = {"name": "github-actions[bot]", "email": "41898282+github-actions[bot]@users.noreply.github.com"}
ADMIN_COMMANDS = {"invite", "invitemode", "users", "kick", "pinall", "admin"}
ADMIN_ONLY_COMMANDS = ADMIN_COMMANDS | {"pin"}   # for everyone else these just show the guide

ADMIN_HELP = (
    "Admin commands\n"
    "/invite - make an invite link (single-use by default, or the reusable link)\n"
    "/invite rotate - new reusable link; the old one stops working\n"
    "/invitemode single or /invitemode reusable - choose which kind /invite makes\n"
    "/users - how many people have joined, and who is watching\n"
    "/kick <id> - remove a person (the id is shown by /users)\n"
    "/pinall - post the guide and pin it in everyone's chat (new people get it pinned when they join)\n"
    f"The bot holds up to {MAX_USERS} people."
)


# ---------- Telegram ----------

class TelegramError(RuntimeError):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


class Bot:
    """The Telegram Bot API. Errors never include the URL (it holds the token)."""

    def __init__(self, token=None):
        self.token = token or os.environ["TELEGRAM_BOT_TOKEN"]

    def call(self, method, params):
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{self.token}/{method}",
            data=json.dumps(params).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)["result"]
        except urllib.error.HTTPError as e:
            raise TelegramError(f"Telegram {method} failed (HTTP {e.code})", e.code) from None
        except (urllib.error.URLError, ValueError, KeyError):
            raise TelegramError(f"Telegram {method} failed") from None

    def send(self, chat, text, silent=False, keyboard=None) -> bool:
        """Send a message. Returns False only if the person blocked the bot (so we can stop sending)."""
        params = {"chat_id": int(chat), "text": text, "disable_notification": silent}
        if keyboard:
            params["reply_markup"] = keyboard
        try:
            self.call("sendMessage", params)
            time.sleep(0.05)  # stay well under Telegram's limit of about 30 messages a second
            return True
        except TelegramError as e:
            print(e, file=sys.stderr)
            return e.code != 403

    def send_guide(self, chat, text=None, keyboard=None):
        """The guide as HTML with the button keyboard. Returns the message id."""
        try:
            r = self.call("sendMessage", {"chat_id": int(chat), "text": text or core.GUIDE, "parse_mode": "HTML",
                                          "reply_markup": keyboard or core.idle_keyboard(chat)})
            return r.get("message_id")
        except TelegramError as e:
            print(e, file=sys.stderr)
            return None

    def pin(self, chat, message_id) -> bool:
        try:
            self.call("pinChatMessage", {"chat_id": int(chat), "message_id": message_id, "disable_notification": True})
            return True
        except TelegramError as e:
            print(e, file=sys.stderr)
            return False

    def get_updates(self, offset):
        return self.call("getUpdates", {"offset": offset, "timeout": 0, "allowed_updates": ["message"]})

    def username(self):
        return self.call("getMe", {})["username"]


# ---------- state ----------

def fresh() -> dict:
    return {"offset": None, "users": {}, "invite": {"mode": "single", "reusable": None, "codes": {}}}


def normalise(data: dict) -> dict:
    base = fresh()
    base.update(data)
    base["invite"] = {**fresh()["invite"], **(base.get("invite") or {})}
    for user in base["users"].values():
        user.setdefault("session", {})
    return base


def from_legacy(old: dict, key: str) -> dict:
    """Turn the old single-user state file into the new shape, keeping the offset and any live watch."""
    data = fresh()
    data["offset"] = old.get("offset")
    session = {k: v for k, v in old.items() if k != "offset"}
    data["users"][key] = {"joined": int(time.time()), "name": "", "session": session}
    return data


def dump(data: dict) -> str:
    return json.dumps(data, indent=2, sort_keys=True) + "\n"


class FileStore:
    """The state in a local file. Public if the repo is public, so only the admin is allowed (no IDs stored)."""
    private = False

    def __init__(self, path):
        self.path = Path(path)
        self._text = None

    def load(self) -> dict:
        try:
            self._text = self.path.read_text()
            raw = json.loads(self._text)
        except (OSError, ValueError):
            self._text, raw = None, {}
        if "users" not in raw:
            raw = from_legacy(raw, "owner") if raw else fresh()
        return normalise(raw)

    def save(self, data: dict) -> None:
        text = dump(data)
        if text == self._text:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(text)
        self._text = text


class GitHubStore:
    """The state as one file in a private repo, read and written through the contents API."""
    private = True

    def __init__(self, repo, token, path=STATE_PATH, seed=None):
        self.repo, self.token, self.path, self.seed = repo, token, path, seed
        self.sha = None
        self._text = None

    def _api(self, method, body=None):
        req = urllib.request.Request(
            f"https://api.github.com/repos/{self.repo}/contents/{self.path}",
            data=json.dumps(body).encode() if body is not None else None,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "checkpoint-state",
            },
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            raise StoreError(f"state store {method} failed (HTTP {e.code})", e.code) from None
        except (urllib.error.URLError, ValueError):
            raise StoreError(f"state store {method} failed", None) from None

    def load(self) -> dict:
        try:
            r = self._api("GET")
        except StoreError as e:
            if e.code != 404:
                raise
            self.sha, self._text = None, None
            return normalise(self.seed() if self.seed else fresh())
        self.sha = r["sha"]
        self._text = base64.b64decode(r["content"]).decode()
        return normalise(json.loads(self._text))

    def save(self, data: dict) -> None:
        text = dump(data)
        if text == self._text:
            return
        body = {"message": "Update bot state", "content": base64.b64encode(text.encode()).decode(),
                "committer": BOT, "author": BOT}
        for attempt in (1, 2):
            if self.sha:
                body["sha"] = self.sha
            try:
                r = self._api("PUT", body)
                break
            except StoreError as e:
                if e.code not in (409, 422) or attempt == 2:
                    raise
                try:  # someone wrote in between: pick up the new version id and try once more
                    self.sha = self._api("GET")["sha"]
                except StoreError as e2:
                    if e2.code != 404:
                        raise
                    self.sha = None
                    body.pop("sha", None)
        self.sha = r["content"]["sha"]
        self._text = text


class StoreError(RuntimeError):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


def open_store(admin: str):
    token, repo = os.environ.get("ARCHIVE_TOKEN"), os.environ.get("ARCHIVE_REPO")
    if token and repo:
        def seed():
            try:
                return from_legacy(json.loads(LEGACY_FILE.read_text()), str(admin))
            except (OSError, ValueError):
                return fresh()
        return GitHubStore(repo, token, seed=seed)
    return FileStore(LEGACY_FILE)


def key_of(chat_id, store, admin) -> str:
    return str(chat_id) if store.private else "owner"


def chat_of(key, admin) -> str:
    return str(admin) if key == "owner" else key


# ---------- invites ----------

def new_code() -> str:
    return secrets.token_urlsafe(9)  # 12 characters, about 72 bits


def hash_code(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def prune_codes(invite: dict, now_epoch: int) -> None:
    for h, e in list(invite["codes"].items()):
        expired = now_epoch - e["created"] > INVITE_TTL
        used_long_ago = e.get("used") and now_epoch - e.get("used_at", 0) > 86400
        if expired or used_long_ago:
            del invite["codes"][h]


def redeem(invite: dict, code: str, now_epoch: int) -> bool:
    """True if the code lets someone in. A single-use code is spent by this call."""
    entry = invite["codes"].get(hash_code(code))
    if entry and not entry.get("used") and now_epoch - entry["created"] < INVITE_TTL:
        entry["used"], entry["used_at"] = True, now_epoch
        return True
    reusable = invite.get("reusable")
    return bool(invite["mode"] == "reusable" and reusable and hmac.compare_digest(code, reusable))


def new_user(now: dict, name: str) -> dict:
    return {"joined": now["epoch"], "name": name, "session": {}}


# ---------- one message ----------

def make_send(ctx, user, chat):
    def send(text, silent=False, keyboard=None):
        if not ctx.bot.send(chat, text, silent, keyboard):
            user["blocked"] = True       # they blocked the bot: stop sending, and free the place
            user["session"] = {"active": False}
    return send


def handle_message(ctx, msg: dict) -> None:
    chat = msg.get("chat") or {}
    chat_id = str(chat.get("id", ""))
    if not chat_id:
        return
    is_admin = chat_id == ctx.admin
    if not is_admin and (not ctx.store.private or chat.get("type") != "private"):
        return  # strangers are ignored, and so is everything except private chats
    text = msg.get("text")
    if "web_app_data" in msg:
        # Sent by the "Build a watch" mini app. Only a /monitor command is accepted from it,
        # and it goes through the same checks as a typed one.
        data = str((msg["web_app_data"] or {}).get("data", ""))[:200]
        parsed_app = core.parse_command(data)
        if not parsed_app or parsed_app[0] != "monitor":
            return
        text = data
    if not text:
        return
    parsed = core.parse_command(text)
    key = key_of(chat_id, ctx.store, ctx.admin)
    name = ((msg.get("from") or {}).get("first_name") or "")[:30] if ctx.store.private else ""
    user = ctx.data["users"].get(key)

    if user is None:
        if is_admin:
            user = ctx.data["users"][key] = new_user(ctx.now, name)
        elif parsed and parsed[0] == "start":
            join(ctx, chat_id, name, parsed[1])
            return
        else:
            return
    if name and not user.get("name"):
        user["name"] = name

    send = make_send(ctx, user, chat_id)
    guide_text = core.GUIDE if is_admin else core.GUIDE_USER  # /pin is not listed for invited people
    guide = lambda text=None, keyboard=None: ctx.bot.send_guide(chat_id, guide_text, keyboard)

    def pin(text=None, keyboard=None):
        message_id = ctx.bot.send_guide(chat_id, text or core.GUIDE, keyboard)
        if message_id is None or not ctx.bot.pin(chat_id, message_id):
            send("I could not pin the guide. Pin it yourself: press and hold the message above, then choose Pin.")

    if not parsed:
        guide(None, core.keyboard_for(user["session"], chat_id))
        return
    cmd, arg = parsed
    if cmd in ADMIN_ONLY_COMMANDS and not is_admin:
        guide(None, core.keyboard_for(user["session"], chat_id))  # not allowed: they just get the guide
    elif cmd in ADMIN_COMMANDS:
        admin_command(ctx, send, cmd, arg)
    elif cmd == "forget":
        if is_admin:
            send("You are the admin, so you cannot leave. Use /stop to end your watch.")
        else:
            ctx.data["users"].pop(key, None)
            ctx.bot.send(chat_id, "Done. Your watch is stopped and your data is deleted. "
                                  "To use the bot again you need a new invite link.",
                         keyboard={"remove_keyboard": True})
    else:
        core.handle_command(user["session"], ctx.now, cmd, arg, send=send, at=msg.get("date"),
                            pin=pin, guide=guide, chat_id=chat_id)


def join(ctx, chat_id: str, name: str, arg: str) -> None:
    if not ctx.store.private:
        ctx.bot.send(chat_id, "This bot is private.")
        return
    parts = arg.split()
    code = parts[0] if parts else ""
    if not CODE_RE.fullmatch(code):
        ctx.bot.send(chat_id, "This bot is private. Open the invite link you were given.")
        return
    if len(ctx.data["users"]) >= MAX_USERS:
        ctx.bot.send(chat_id, "The bot is full right now. Ask the person who invited you.")
        return
    if not redeem(ctx.data["invite"], code, ctx.now["epoch"]):
        ctx.bot.send(chat_id, "That invite link is not valid. It may already have been used, or it has "
                              "expired. Ask for a new one.")
        return
    ctx.data["users"][chat_id] = new_user(ctx.now, name)
    ctx.bot.send(chat_id, "Welcome. You can now watch the Woodlands and Tuas causeway travel times: "
                          "your own watch, your own alerts.")
    message_id = ctx.bot.send_guide(chat_id, core.GUIDE_USER, core.idle_keyboard(chat_id))
    if message_id is not None:
        ctx.bot.pin(chat_id, message_id)  # the guide stays at the top of their chat


# ---------- admin ----------

def bot_username(ctx) -> str:
    if not ctx.data.get("bot_username"):
        ctx.data["bot_username"] = ctx.bot.username()
    return ctx.data["bot_username"]


def admin_command(ctx, send, cmd: str, arg: str) -> None:
    if not ctx.store.private:
        send("Invites need a private place to keep the user list, so they are switched off. Set the "
             "ARCHIVE_TOKEN and ARCHIVE_REPO secrets (a private repo) to turn them on.")
        return
    data, invite, users = ctx.data, ctx.data["invite"], ctx.data["users"]
    if cmd == "admin":
        send(ADMIN_HELP)
    elif cmd == "invitemode":
        mode = arg.strip().lower()
        if mode in ("single", "reusable"):
            if mode != invite["mode"] and mode == "single":
                invite["reusable"] = None  # the reusable link stops working
            invite["mode"] = mode
        text = ("Invite mode: single-use. Each /invite makes a link that works once, for 7 days."
                if invite["mode"] == "single" else
                "Invite mode: reusable. /invite shows one link that anyone can use until you rotate it "
                "(/invite rotate) or switch back to single-use (/invitemode single).")
        send(text)
    elif cmd == "invite":
        if len(users) >= MAX_USERS:
            send(f"The bot already holds {MAX_USERS} people. Use /kick <id> to make room.")
            return
        if invite["mode"] == "reusable":
            if arg.strip().lower() == "rotate" or not invite.get("reusable"):
                invite["reusable"] = new_code()
            code, kind = invite["reusable"], "Reusable: anyone who has it can join until you rotate it."
        else:
            prune_codes(invite, ctx.now["epoch"])
            code = new_code()
            invite["codes"][hash_code(code)] = {"created": ctx.now["epoch"], "used": False}
            kind = "Single-use: it works for one person, for 7 days."
        send(f"https://t.me/{bot_username(ctx)}?start={code}\n{kind}")
    elif cmd == "users":
        lines = []
        for key, u in users.items():
            s = u.get("session") or {}
            watching = (f"watching {core.label_of(s)} at or below {s['threshold']} min"
                        if s.get("active") else "idle")
            who = u.get("name") or "(no name)"
            tag = " (you)" if chat_of(key, ctx.admin) == ctx.admin else ""
            lines.append(f"{who}{tag} - id {chat_of(key, ctx.admin)} - {watching}")
        header = f"{len(users)} of {MAX_USERS} places used. Invite mode: {invite['mode']}."
        chunk = header
        for line in lines:  # Telegram messages are limited to 4096 characters
            if len(chunk) + len(line) + 1 > 3500:
                send(chunk)
                chunk = ""
            chunk += ("\n" if chunk else "") + line
        send(chunk)
    elif cmd == "kick":
        target = arg.strip()
        if not target.isdigit() or target == ctx.admin or target not in users:
            send("Send /kick followed by a person's id from /users. You cannot remove yourself.")
            return
        users.pop(target)
        ctx.bot.send(target, "You have been removed from this bot.", keyboard={"remove_keyboard": True})
        send("Removed.")
    elif cmd == "pinall":
        done = 0
        for key, u in users.items():
            guide = core.GUIDE if key == ctx.admin else core.GUIDE_USER
            message_id = ctx.bot.send_guide(key, guide, core.keyboard_for(u["session"], key))
            done += message_id is not None and ctx.bot.pin(key, message_id)
        send(f"Guide posted and pinned for {done} of {len(users)} people.")


# ---------- the two steps the workflow runs ----------

def run_poll(now=None, store=None, bot=None, admin=None) -> bool:
    """Read new messages for everyone, end watches that are over, and say whether a chart check is due."""
    now = now or core.now_sgt()
    admin = str(admin if admin is not None else os.environ["TELEGRAM_CHAT_ID"])
    store = store or open_store(admin)
    bot = bot or Bot()
    data = store.load()
    ctx = SimpleNamespace(data=data, store=store, bot=bot, now=now, admin=admin)

    offset = data.get("offset")
    try:
        updates = bot.get_updates(offset or 0)
    except TelegramError as e:
        print(e, file=sys.stderr)  # for example a webhook is set on this bot
        updates = []
    if offset is None:
        # First run: skip any old backlog so stale commands are not obeyed.
        new_offset = max((u["update_id"] for u in updates), default=-1) + 1
    else:
        new_offset = offset
        for u in updates:
            new_offset = u["update_id"] + 1
            handle_message(ctx, u.get("message") or {})

    due = False
    for key, user in list(data["users"].items()):
        session = user["session"]
        if not session.get("active"):
            continue
        chat = chat_of(key, admin)
        if now["epoch"] >= session["until"]:
            until = session["until"]
            user["session"] = {"active": False}
            make_send(ctx, user, chat)(
                f"Monitoring ended ({core.until_label(until, now)} reached). "
                "Send /monitor <checkpoint> <direction> <minutes> <duration> to start again.",
                keyboard=core.idle_keyboard(chat))
            continue
        # Check once per interval even if this runs more often (for example every minute). A new
        # /monitor checks at once. Intervals line up with the clock: :00, :15, :30, :45 for 15.
        slot = now["epoch"] // (session.get("every", core.DEFAULT_EVERY) * 60)
        if session.get("slot") != slot:
            session["slot"] = slot
            session["due"] = True
            session["tries"] = 0
        if session.get("due"):  # new this slot, or a failed read waiting for its retry
            due = True
    drop_blocked(data, admin)
    data["offset"] = new_offset
    store.save(data)
    return due


def drop_blocked(data: dict, admin: str) -> None:
    for key in [k for k, u in data["users"].items() if u.get("blocked") and chat_of(k, admin) != admin]:
        del data["users"][key]


def run_report(shot: str, now=None, store=None, bot=None, admin=None, reader=None) -> dict:
    """Read the chart once and send every user whose check is due their own estimate or GO."""
    now = now or core.now_sgt()
    admin = str(admin if admin is not None else os.environ["TELEGRAM_CHAT_ID"])
    store = store or open_store(admin)
    bot = bot or Bot()
    data = store.load()
    ctx = SimpleNamespace(data=data, store=store, bot=bot, now=now, admin=admin)
    users = data["users"]
    due = [k for k, u in users.items() if u["session"].get("active") and u["session"].get("due")]
    for u in users.values():  # a flag left on a stopped watch means nothing
        if not u["session"].get("active"):
            u["session"].pop("due", None)
    results = {}
    if due:
        readings, errors, failure = {}, {}, None
        if not shot:
            failure = "the capture step failed"
        else:
            try:
                if reader is None:
                    import chart_reader
                    reader = chart_reader.read_all
                readings, errors = reader(shot)
            except (ValueError, OSError) as e:
                failure = str(e)[:200]
        for key in due:
            user = users[key]
            session = user["session"]
            session["due"] = False
            line = f"{session.get('checkpoint', 'woodlands')}/{session['direction']}"
            if failure:
                rep = {"ok": False, "error": failure}
            elif line in readings:
                minutes, hours = readings[line]
                rep = {"ok": True, "minutes": minutes, "chart_hours": hours}
            else:
                rep = {"ok": False, "error": errors.get(line, "no reading")}
            result = core.apply_report(session, rep, now, make_send(ctx, user, chat_of(key, admin)))
            if result == "error" and session.get("tries", 0) < RETRIES:
                session["tries"] = session.get("tries", 0) + 1
                session["due"] = True  # try again on the next run, not after a whole interval
                result = "retry"
            results[result] = results.get(result, 0) + 1
    drop_blocked(data, admin)
    store.save(data)
    print(f"Users checked: {sum(results.values())} {dict(results)}")  # counts only, never IDs
    return results
