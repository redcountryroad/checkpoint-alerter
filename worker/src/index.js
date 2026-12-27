// Cloudflare Worker: Telegram commands + scheduler + alert logic.
//
//   Telegram  --/monitor woodlands sgjb 60 2h-->  POST /telegram   (webhook, secret-token checked)
//   Cron (every 5 min) --> starts, at the interval you chose (5 to 60 min), the GitHub capture workflow, only while monitoring
//   GitHub workflow --> POST /report {readings}  (shared secret)
//                   --> Worker messages Telegram when the time drops to the threshold
//
// Secrets (set with `wrangler secret put`, never in code):
//   TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, WEBHOOK_SECRET, REPORT_SECRET,
//   GITHUB_TOKEN, GITHUB_REPO ("owner/name")
// KV binding: STATE

const MIN_THRESHOLD = 20;             // the chart axis starts at 20
const MAX_THRESHOLD = 100;            // ... and tops out at 100+
const MIN_DURATION = 15;              // shortest monitoring time, in minutes
const MAX_DURATION = 24 * 60;         // longest: 24 hours
const MIN_EVERY = 5;                  // how often to check and update: 5 to 60 minutes
const MAX_EVERY = 60;
const DEFAULT_EVERY = 15;             // the chart itself changes about every 15 minutes
const STATE_KEY = "state";
const WORKFLOW_FILE = "capture-checkpoint.yml";
const CHECKPOINTS = { woodlands: "Woodlands", tuas: "Tuas" };
const DIRECTIONS = { sgjb: "SG to JB", jbsg: "JB to SG" };

// ---------- helpers ----------

export function sgtNow(d = new Date()) {
  const s = new Date(d.getTime() + 8 * 3600 * 1000); // shift to UTC+8, read as UTC
  const minutes = s.getUTCHours() * 60 + s.getUTCMinutes();
  return {
    date: s.toISOString().slice(0, 10),
    minutes,
    hours: minutes / 60,
    label: clock(minutes / 60),
    epoch: Math.floor(d.getTime() / 1000),
  };
}

export function clock(hours) {
  const total = (Math.round(hours * 4) * 15) % (24 * 60); // nearest 15 min
  return `${String(Math.floor(total / 60)).padStart(2, "0")}:${String(total % 60).padStart(2, "0")}`;
}

// The end time in Singapore time, with the date when it is not today.
export function untilLabel(until, now) {
  const t = new Date(until * 1000 + 8 * 3600 * 1000); // shift to UTC+8, read as UTC
  const hhmm = `${String(t.getUTCHours()).padStart(2, "0")}:${String(t.getUTCMinutes()).padStart(2, "0")}`;
  if (t.toISOString().slice(0, 10) === now.date) return hhmm;
  return `${hhmm} on ${t.toUTCString().slice(0, 11).replace(",", "").trim()}`;
}

export function safeEqual(a, b) {
  a = String(a ?? "");
  b = String(b ?? "");
  let diff = a.length ^ b.length;
  const n = Math.max(a.length, b.length);
  for (let i = 0; i < n; i++) diff |= (a.charCodeAt(i) || 0) ^ (b.charCodeAt(i) || 0);
  return diff === 0;
}

export function parseCommand(text) {
  const m = /^\/(\w+)(?:@\w+)?\s*(.*)$/s.exec((text || "").trim());
  return m ? { cmd: m[1].toLowerCase(), arg: m[2].trim() } : null;
}

export function parseThreshold(arg) {
  if (!/^\d{1,3}$/.test(arg)) return null;
  const n = Number(arg);
  return n >= MIN_THRESHOLD && n <= MAX_THRESHOLD ? n : null;
}

export function parseCheckpoint(text) {
  const t = String(text).toLowerCase();
  return t in CHECKPOINTS ? t : null;
}

export function labelOf(state) {
  return `${CHECKPOINTS[state.checkpoint ?? "woodlands"]} ${DIRECTIONS[state.direction]}`;
}

// "sgjb", "SG-JB", "sg2jb" -> "sgjb"; "jbsg" likewise; anything else -> null.
export function parseDirection(text) {
  const t = String(text).toLowerCase().replace(/[-_]/g, "").replace(/2/g, "to").replace(/to/g, "");
  return t in DIRECTIONS ? t : null;
}

// "90m", "2h", "1h30m" -> minutes, or null if it is not a time span.
function parseSpan(text) {
  const m = /^(?:(\d{1,2})h)?(?:(\d{1,4})m)?$/.exec(String(text).toLowerCase());
  if (!m || (!m[1] && !m[2])) return null;
  return Number(m[1] || 0) * 60 + Number(m[2] || 0);
}

// How long to watch: 15 minutes to 24 hours, or null.
export function parseDuration(text) {
  const total = parseSpan(text);
  return total !== null && total >= MIN_DURATION && total <= MAX_DURATION ? total : null;
}

// How often to check and update: 5 to 60 minutes, or null.
export function parseEvery(text) {
  const total = parseSpan(text);
  return total !== null && total >= MIN_EVERY && total <= MAX_EVERY ? total : null;
}

// "woodlands sgjb 60 2h [30m]" -> { checkpoint, direction, threshold, duration, every }, or null.
// The words "for" and "every" are optional: "tuas jbsg 45 for 90m every 30m".
export function parseMonitor(arg) {
  const parts = String(arg).toLowerCase().split(/\s+/).filter((p) => p && p !== "for" && p !== "every");
  if (parts.length !== 4 && parts.length !== 5) return null;
  const checkpoint = parseCheckpoint(parts[0]);
  const direction = parseDirection(parts[1]);
  const threshold = parseThreshold(parts[2]);
  const duration = parseDuration(parts[3]);
  const every = parts.length === 5 ? parseEvery(parts[4]) : DEFAULT_EVERY;
  return [checkpoint, direction, threshold, duration, every].includes(null)
    ? null
    : { checkpoint, direction, threshold, duration, every };
}

// Sent as Telegram HTML: a tap on <code> text copies it. < and > are written as &lt; and &gt;.
const GUIDE = [
  "<b>Checkpoint Alerter guide</b>",
  "",
  "<b>Quick start:</b> tap /monitor below the message box, then pick the checkpoint, direction, minutes and duration from the buttons. No typing needed.",
  "",
  "<b>Or type it in one go:</b>",
  "<code>/monitor woodlands sgjb 60 2h</code>",
  "<code>/monitor tuas jbsg 45 90m</code>",
  "<code>/monitor tuas jbsg 45 90m 30m</code>",
  "Tap a command above to copy it, then change the numbers.",
  "",
  "<b>The parts</b>",
  "1. Checkpoint: woodlands (red line) or tuas (black line)",
  "2. Direction: sgjb (SG to JB) or jbsg (JB to SG)",
  "3. Minutes: 20 to 100. I alert you when the time is at or below this.",
  "4. Duration: how long to watch, like 90m, 2h or 1h30m (15 minutes to 24 hours)",
  "5. Update every (optional): how often I check and message you, from 5m to 60m, like 5m, 30m or 1h. Without it, every 15m.",
  "",
  "<b>Other commands</b>",
  "/status - show what I am watching and the latest reading",
  "/stop - stop watching",
  "/help - show this guide",
  "/pin - send this guide again and pin it in the chat",
  "",
  "<b>What you get</b>",
  "A message after every check, starting right away, every 15 minutes unless you chose another interval. " +
    "Whenever the time is at or below your number you get a GO alert, with sound, on every check. " +
    "While it is above your number you get a quiet estimate instead. " +
    "Times are read from the chart image, so they are approximate.",
].join("\n");

// The "Build a watch" mini app (docs/index.html on GitHub Pages). Set WEBAPP_URL to override;
// otherwise it is built from GITHUB_REPO ("owner/name"). Telegram only allows these buttons in a private chat.
export function webappUrl(env) {
  let url = String(env.WEBAPP_URL || "").trim();
  if (!url && String(env.GITHUB_REPO || "").includes("/")) {
    const [owner, name] = env.GITHUB_REPO.split("/");
    url = `https://${owner.toLowerCase()}.github.io/${name}/`;
  }
  return url.startsWith("https://") && Number(env.TELEGRAM_CHAT_ID) > 0 ? url : null;
}
const buildButton = (env) => {
  const url = webappUrl(env);
  return url ? [[{ text: "Build a watch", web_app: { url } }]] : [];
};

// Buttons under the message box. /monitor on its own opens the pick-from-buttons menu.
const idleKeyboard = (env) => ({
  keyboard: [...buildButton(env), ["/monitor"], ["/status", "/stop", "/help"]],
  resize_keyboard: true,
  is_persistent: true,
});
// While a watch is running: the commands that matter then, and the mini app for a new one.
const activeKeyboard = (env) => ({
  keyboard: [["/status", "/stop"], ...buildButton(env), ["/monitor", "/help"]],
  resize_keyboard: true,
  is_persistent: true,
});
const keyboardFor = (env, state) => (state.active ? activeKeyboard(env) : idleKeyboard(env));

async function loadState(env) {
  const raw = await env.STATE.get(STATE_KEY);
  return raw ? JSON.parse(raw) : { active: false };
}

async function saveState(env, state) {
  await env.STATE.put(STATE_KEY, JSON.stringify(state));
}

// Returns the sent message's id, or null if it failed.
async function telegram(env, method, params, withChat = true) {
  try {
    const r = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/${method}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(withChat ? { chat_id: Number(env.TELEGRAM_CHAT_ID), ...params } : params),
    });
    if (!r.ok) {
      console.error(`Telegram ${method} failed:`, r.status);
      return null;
    }
    const data = await r.json().catch(() => ({}));
    return data?.result?.message_id ?? true;
  } catch {
    // Never log the error object: it can contain the request URL, which has the token.
    console.error(`Telegram ${method} failed (network)`);
    return null;
  }
}

// silent = true delivers the message without a sound or buzz.
// keyboard replaces the button keyboard under the message box.
async function send(env, text, silent = false, keyboard = null) {
  const params = { text, disable_notification: silent };
  if (keyboard) params.reply_markup = keyboard;
  return telegram(env, "sendMessage", params);
}

// The guide, as HTML with the button keyboard. Returns the message id.
async function sendGuide(env, state = { active: false }) {
  return telegram(env, "sendMessage", { text: GUIDE, parse_mode: "HTML", reply_markup: keyboardFor(env, state) });
}

// Send the guide and pin it. In a group or channel the bot needs permission to pin.
async function sendAndPin(env, state) {
  const id = await sendGuide(env, state);
  const pinned = typeof id === "number" &&
    (await telegram(env, "pinChatMessage", { message_id: id, disable_notification: true }));
  if (!pinned) {
    await send(env, "I could not pin the guide. Pin it yourself: press and hold the message above, then choose Pin. " +
      "In a group or channel, make the bot an admin that can pin messages.");
  }
}

async function dispatchWorkflow(env) {
  try {
    const r = await fetch(
      `https://api.github.com/repos/${env.GITHUB_REPO}/actions/workflows/${WORKFLOW_FILE}/dispatches`,
      {
        method: "POST",
        headers: {
          Authorization: `Bearer ${env.GITHUB_TOKEN}`,
          Accept: "application/vnd.github+json",
          "X-GitHub-Api-Version": "2022-11-28",
          "User-Agent": "traffic-monitor-worker",
        },
        body: JSON.stringify({ ref: "main" }),
      },
    );
    if (r.status !== 204) console.error("GitHub dispatch failed:", r.status);
    return r.status === 204 ? null : r.status;
  } catch {
    console.error("GitHub dispatch failed (network)");
    return "network";
  }
}

// Start a check, and tell the user once per session if GitHub refuses.
async function runCheck(env, state) {
  const err = await dispatchWorkflow(env);
  if (err && !state.dispatchWarned) {
    state.dispatchWarned = true;
    await saveState(env, state);
    await send(env, `Could not start the chart check (GitHub error: ${err}). The GitHub token may have expired.`);
  }
}

function describeState(state, now) {
  if (!state.active) return "Not monitoring. Send /monitor <checkpoint> <direction> <minutes> <duration> [every] to start, e.g. /monitor woodlands sgjb 60 2h";
  let text = `Monitoring ${labelOf(state)}: alert when it is at or below ${state.threshold} min. A message every ${state.every ?? DEFAULT_EVERY} min until ${untilLabel(state.until, now)} SGT.`;
  if (state.last) {
    const v = state.last.minutes >= 100 ? "100+" : state.last.minutes;
    text += `\nLatest: about ${v} min (chart time ~${state.last.chartTime}).`;
  } else {
    text += "\nNo reading yet.";
  }
  return text;
}

// ---------- pick-from-buttons menu ----------

const THRESHOLD_CHOICES = [30, 40, 50, 60, 70, 80, 90, 100];
const DURATION_CHOICES = ["30m", "1h", "2h", "3h", "4h", "6h", "8h", "12h"];
const EVERY_CHOICES = ["5m", "10m", "15m", "30m", "1h"];

const chunk = (items, n) => Array.from({ length: Math.ceil(items.length / n) }, (_, i) => items.slice(i * n, i * n + n));
const menuData = (parts) => ["m", ...parts].join("|");

// parts = the choices made so far, in order: checkpoint, direction, minutes, duration. Returns { text, inline_keyboard }.
export function menu(parts) {
  const [cp, dir, mins, dur] = parts;
  let text, rows;
  if (parts.length === 0) {
    text = "Which checkpoint?";
    rows = [Object.entries(CHECKPOINTS).map(([k, v]) => ({ text: v, callback_data: menuData([k]) }))];
  } else if (parts.length === 1) {
    text = `${CHECKPOINTS[cp]}: which direction?`;
    rows = [Object.entries(DIRECTIONS).map(([k, v]) => ({ text: v, callback_data: menuData([cp, k]) }))];
  } else if (parts.length === 2) {
    text = `${CHECKPOINTS[cp]} ${DIRECTIONS[dir]}: alert me when the time is at or below…`;
    rows = chunk(THRESHOLD_CHOICES.map((n) => ({ text: `${n} min`, callback_data: menuData([cp, dir, n]) })), 4);
  } else if (parts.length === 3) {
    text = `${CHECKPOINTS[cp]} ${DIRECTIONS[dir]}, at or below ${mins} min: watch for how long?`;
    rows = chunk(DURATION_CHOICES.map((d) => ({ text: d, callback_data: menuData([cp, dir, mins, d]) })), 4);
  } else {
    text = `${CHECKPOINTS[cp]} ${DIRECTIONS[dir]}, at or below ${mins} min, for ${dur}: check and message me every…`;
    // Only intervals no longer than the time being watched make sense.
    const fits = EVERY_CHOICES.filter((e) => parseEvery(e) <= parseDuration(dur));
    rows = chunk(fits.map((e) => ({ text: e, callback_data: menuData([cp, dir, mins, dur, e]) })), 5);
  }
  const nav = [];
  if (parts.length > 0) nav.push({ text: "« Back", callback_data: menuData(parts.slice(0, -1)) });
  nav.push({ text: "Cancel", callback_data: "x" });
  return { text, inline_keyboard: [...rows, nav] };
}

// Check each choice in order. Returns the valid parts, or null if the button is out of date.
export function parseMenuParts(parts) {
  if (parts.length > 5) return null;
  if (parts.length > 0 && parseCheckpoint(parts[0]) === null) return null;
  if (parts.length > 1 && parseDirection(parts[1]) === null) return null;
  if (parts.length > 2 && parseThreshold(parts[2]) === null) return null;
  if (parts.length > 3 && parseDuration(parts[3]) === null) return null;
  if (parts.length > 4 && (parseEvery(parts[4]) === null || parseEvery(parts[4]) > parseDuration(parts[3]))) return null;
  return parts;
}

async function openMenu(env) {
  const m = menu([]);
  return telegram(env, "sendMessage", { text: m.text, reply_markup: { inline_keyboard: m.inline_keyboard } });
}

async function handleCallback(env, ctx, cq) {
  await telegram(env, "answerCallbackQuery", { callback_query_id: cq.id }, false);
  const messageId = cq.message.message_id;
  const edit = (text, inline_keyboard) =>
    telegram(env, "editMessageText", {
      message_id: messageId,
      text,
      reply_markup: { inline_keyboard: inline_keyboard || [] },
    });
  const data = String(cq.data || "");
  if (data === "x") return edit("Cancelled. Send /monitor to start again.");
  const parts = data.startsWith("m") ? parseMenuParts(data.split("|").slice(1).filter((p) => p !== "")) : null;
  if (parts === null) return edit("That menu is out of date. Send /monitor to start again.");
  if (parts.length < 5) {
    const m = menu(parts);
    return edit(m.text, m.inline_keyboard);
  }
  const [checkpoint, direction, threshold, duration, every] = parts;
  const text = await startMonitor(env, ctx, {
    checkpoint,
    direction,
    threshold: Number(threshold),
    duration: parseDuration(duration),
    every: parseEvery(every),
  });
  await edit(text);
  // The inline menu cannot change the button keyboard, so send a short quiet message that does.
  return send(env, "Use /status or /stop any time.", true, activeKeyboard(env));
}

// ---------- Telegram commands ----------

// Save the new session, start a check now, and return the confirmation text.
async function startMonitor(env, ctx, { checkpoint, direction, threshold, duration, every }, sentAt) {
  const now = sgtNow();
  const until = (sentAt || now.epoch) + duration * 60; // counted from when you sent it
  // slot: the check starting now counts as this interval's check, so the cron does not repeat it.
  const next = { active: true, checkpoint, direction, threshold, until, every, slot: Math.floor(now.epoch / (every * 60)), below: null };
  await saveState(env, next);
  ctx.waitUntil(runCheck(env, next));
  return `Monitoring started: ${CHECKPOINTS[checkpoint]} ${DIRECTIONS[direction]}. Every ${every} min until ${untilLabel(until, now)} SGT, starting now, I will send a GO whenever it is at or below ${threshold} min, and a quiet estimate when it is above.`;
}

async function handleCommand(env, ctx, cmd, arg, sentAt) {
  const now = sgtNow();
  const state = await loadState(env);

  if (cmd === "monitor") {
    if (arg === "") return openMenu(env); // no typing: pick from buttons
    const parsed = parseMonitor(arg);
    if (parsed === null) {
      return send(env, "Please send a checkpoint, a direction, a time and a duration, for example /monitor woodlands sgjb 60 2h\n" +
        "Checkpoint: woodlands or tuas. Direction: sgjb or jbsg. Minutes: 20 to 100. Duration: 15m to 24h (like 90m, 2h or 1h30m).\n" +
        "Optional last part, how often to check and message you: 5m to 60m, like /monitor woodlands sgjb 60 2h 30m. Without it, every 15m.\n" +
        "Or send /monitor on its own and pick from buttons.");
    }
    if (parsed.every > parsed.duration) {
      return send(env, `The update interval (${parsed.every}m) cannot be longer than the time you are watching (${parsed.duration}m).`);
    }
    return send(env, await startMonitor(env, ctx, parsed, sentAt), false, activeKeyboard(env));
  }
  if (cmd === "stop") {
    await saveState(env, { active: false });
    return send(env, state.active ? "Monitoring stopped." : "Monitoring was not on.", false, idleKeyboard(env));
  }
  if (cmd === "status") return send(env, describeState(state, now));
  if (cmd === "pin") return sendAndPin(env, state);
  return sendGuide(env, state); // /start, /help and anything else
}

async function handleTelegram(request, env, ctx) {
  if (!safeEqual(request.headers.get("X-Telegram-Bot-Api-Secret-Token"), env.WEBHOOK_SECRET)) {
    return new Response("forbidden", { status: 403 });
  }
  let update;
  try {
    update = await request.json();
  } catch {
    return new Response("bad request", { status: 400 });
  }
  const cq = update.callback_query;
  if (cq) {
    // Button taps: only from the owner's chat.
    if (String(cq.message?.chat?.id) === String(env.TELEGRAM_CHAT_ID)) await handleCallback(env, ctx, cq);
    return new Response("ok");
  }
  const msg = update.message;
  // Ignore everyone except the owner's chat, silently.
  if (!msg || String(msg.chat?.id) !== String(env.TELEGRAM_CHAT_ID)) {
    return new Response("ok");
  }
  let text = msg.text;
  if (msg.web_app_data) {
    // Sent by the "Build a watch" mini app. Only a /monitor command is accepted from it,
    // and it goes through the same checks as a typed one.
    const data = String(msg.web_app_data.data ?? "").slice(0, 200);
    if (parseCommand(data)?.cmd !== "monitor") return new Response("ok");
    text = data;
  }
  if (!text) return new Response("ok");
  const parsed = parseCommand(text);
  if (parsed) await handleCommand(env, ctx, parsed.cmd, parsed.arg, msg.date);
  else await sendGuide(env, await loadState(env));
  return new Response("ok");
}

// ---------- GitHub workflow report ----------

// report = { ok, readings: { "woodlands/sgjb": {minutes, chart_hours}, ... }, errors: { "tuas/jbsg": "..." }, error }
export async function applyReport(env, report, nowOverride) {
  const now = nowOverride || sgtNow();
  const state = await loadState(env);
  if (!state.active) return "ignored";
  const label = labelOf(state);
  const key = `${state.checkpoint ?? "woodlands"}/${state.direction}`;

  const reading = report.ok ? report.readings?.[key] : null;
  if (!reading) {
    const why = !report.ok ? report.error : report.errors?.[key];
    if (!state.readWarned) {
      state.readWarned = true;
      await saveState(env, state);
      await send(env, `Could not read the chart: ${String(why || "unknown error").slice(0, 200)}`);
    }
    return "error";
  }
  const minutes = Number(reading.minutes);
  const hours = Number(reading.chart_hours);
  if (!Number.isFinite(minutes) || !Number.isFinite(hours)) return "bad report";
  state.readWarned = false;

  // A chart time more than 45 min old, or 20 min ahead, means the page is not current.
  const age = ((now.hours - hours + 12) % 24 + 24) % 24 - 12; // wraps around midnight
  if (age < -0.34 || age > 0.75) {
    if (!state.staleWarned) {
      state.staleWarned = true;
      await saveState(env, state);
      await send(env, `The chart looks out of date (chart time ~${clock(hours)}, now ${now.label}). I will keep checking.`);
    }
    return "stale";
  }
  state.staleWarned = false;

  const previous = state.last?.minutes;
  const below = minutes <= state.threshold;
  state.last = { minutes, chartTime: clock(hours), at: now.label };
  state.below = below;
  await saveState(env, state);
  const v = minutes >= 100 ? "100+" : minutes;
  const when = `chart time ~${clock(hours)}`;
  let trend = "";
  if (previous !== undefined && minutes < 100 && previous < 100) {
    trend = minutes === previous
      ? " Same as the last check."
      : ` ${Math.abs(minutes - previous)} min ${minutes > previous ? "higher" : "lower"} than the last check.`;
  }
  if (below) {
    // The condition is met: a GO, with sound, on every check.
    await send(env, `GO: ${label} is about ${v} min (${when}), at or below your ${state.threshold} min.${trend}`);
    return "alerted";
  }
  // Otherwise just the estimate, quietly.
  await send(env, `${label}: about ${v} min (${when}). Above your ${state.threshold} min, so I will keep checking.${trend}`, true);
  return "above";
}

async function handleReport(request, env) {
  if (!safeEqual(request.headers.get("X-Report-Secret"), env.REPORT_SECRET)) {
    return new Response("forbidden", { status: 403 });
  }
  let report;
  try {
    report = await request.json();
  } catch {
    return new Response("bad request", { status: 400 });
  }
  const result = await applyReport(env, report);
  return new Response(result);
}

// ---------- cron ----------

export async function scheduled(env) {
  const now = sgtNow();
  const state = await loadState(env);
  if (!state.active) return;

  if (now.epoch >= state.until) {
    await saveState(env, { active: false });
    await send(env, `Monitoring ended (${untilLabel(state.until, now)} reached). Send /monitor <checkpoint> <direction> <minutes> <duration> to start again.`, false, idleKeyboard(env));
    return;
  }
  // Check once per interval, lined up with the clock (:00, :15, :30, :45 for 15 minutes),
  // even though the cron runs every 5 minutes.
  const slot = Math.floor(now.epoch / ((state.every ?? DEFAULT_EVERY) * 60));
  if (state.slot === slot) return;
  state.slot = slot;
  await saveState(env, state);
  await runCheck(env, state);
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    if (request.method === "POST" && url.pathname === "/telegram") return handleTelegram(request, env, ctx);
    if (request.method === "POST" && url.pathname === "/report") return handleReport(request, env);
    return new Response("not found", { status: 404 });
  },
  async scheduled(event, env, ctx) {
    ctx.waitUntil(scheduled(env));
  },
};
