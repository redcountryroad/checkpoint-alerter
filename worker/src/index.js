// Cloudflare Worker: Telegram commands + scheduler + alert logic.
//
//   Telegram  --/monitor 60-->  POST /telegram   (webhook, secret-token checked)
//   Cron (every 15 min, 08:00-17:45 SGT) --> starts the GitHub capture workflow
//   GitHub workflow --> POST /report {minutes, chart_hours}  (shared secret)
//                   --> Worker messages Telegram when the time drops to the threshold
//
// Secrets (set with `wrangler secret put`, never in code):
//   TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, WEBHOOK_SECRET, REPORT_SECRET,
//   GITHUB_TOKEN, GITHUB_REPO ("owner/name")
// KV binding: STATE

const WINDOW_START = 8 * 60;          // 08:00 SGT, in minutes
const WINDOW_END = 17 * 60 + 45;      // 17:45 SGT
const MIN_THRESHOLD = 20;             // the chart axis starts at 20
const MAX_THRESHOLD = 100;            // ... and tops out at 100+
const MIN_DURATION = 15;              // shortest monitoring time, in minutes
const MAX_DURATION = 600;             // longest (the window is 9h45m anyway)
const STATE_KEY = "state";
const WORKFLOW_FILE = "capture-checkpoint.yml";

// ---------- helpers ----------

export function sgtNow(d = new Date()) {
  const s = new Date(d.getTime() + 8 * 3600 * 1000); // shift to UTC+8, read as UTC
  const minutes = s.getUTCHours() * 60 + s.getUTCMinutes();
  return {
    date: s.toISOString().slice(0, 10),
    minutes,
    hours: minutes / 60,
    label: clock(minutes / 60),
  };
}

export function tomorrow(dateStr) {
  const d = new Date(dateStr + "T00:00:00Z");
  d.setUTCDate(d.getUTCDate() + 1);
  return d.toISOString().slice(0, 10);
}

export function clock(hours) {
  const total = (Math.round(hours * 4) * 15) % (24 * 60); // nearest 15 min
  return `${String(Math.floor(total / 60)).padStart(2, "0")}:${String(total % 60).padStart(2, "0")}`;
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

// "90m", "2h", "1h30m" -> minutes, or null if invalid or out of range.
export function parseDuration(text) {
  const m = /^(?:(\d{1,2})h)?(?:(\d{1,3})m)?$/.exec(String(text).toLowerCase());
  if (!m || (!m[1] && !m[2])) return null;
  const total = Number(m[1] || 0) * 60 + Number(m[2] || 0);
  return total >= MIN_DURATION && total <= MAX_DURATION ? total : null;
}

// "60", "60 2h" or "60 for 90m" -> { threshold, duration } (duration null = until 17:45), or null.
export function parseMonitor(arg) {
  let parts = String(arg).toLowerCase().split(/\s+/).filter(Boolean);
  if (parts.length === 3 && parts[1] === "for") parts = [parts[0], parts[2]];
  if (parts.length < 1 || parts.length > 2) return null;
  const threshold = parseThreshold(parts[0]);
  if (threshold === null) return null;
  if (parts.length === 1) return { threshold, duration: null };
  const duration = parseDuration(parts[1]);
  return duration === null ? null : { threshold, duration };
}

// The last check slot, in minutes after midnight: a 15-minute slot, never after 17:45.
export function endMinute(start, duration) {
  if (duration === null) return WINDOW_END;
  return Math.min(Math.ceil((start + duration) / 15) * 15, WINDOW_END);
}

const HELP =
  "Commands:\n" +
  "/monitor <minutes> [duration] - tell me when Woodlands SG to JB is at or below that time. " +
  "Duration is optional: 90m, 2h or 1h30m (default: until 17:45). Examples: /monitor 60, /monitor 60 2h\n" +
  "/stop - stop monitoring\n" +
  "/status - show the current setting and latest reading";

async function loadState(env) {
  const raw = await env.STATE.get(STATE_KEY);
  return raw ? JSON.parse(raw) : { active: false };
}

async function saveState(env, state) {
  await env.STATE.put(STATE_KEY, JSON.stringify(state));
}

async function send(env, text) {
  try {
    const r = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/sendMessage`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chat_id: Number(env.TELEGRAM_CHAT_ID), text }),
    });
    if (!r.ok) console.error("Telegram sendMessage failed:", r.status);
  } catch {
    // Never log the error object: it can contain the request URL, which has the token.
    console.error("Telegram sendMessage failed (network)");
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

// Start a check, and tell the user once per day if GitHub refuses.
async function runCheck(env, state) {
  const err = await dispatchWorkflow(env);
  if (err && state.dispatchWarnedOn !== state.date) {
    state.dispatchWarnedOn = state.date;
    await saveState(env, state);
    await send(env, `Could not start the chart check (GitHub error: ${err}). The GitHub token may have expired.`);
  }
}

function describeState(state, now) {
  if (!state.active) return "Not monitoring. Send /monitor <minutes> to start.";
  const when = state.date === now.date ? "today" : `from ${state.date} 08:00`;
  const until = clock((state.until ?? WINDOW_END) / 60);
  let text = `Monitoring ${when}: alert when Woodlands SG to JB is at or below ${state.threshold} min (checks every 15 min, 08:00-${until} SGT).`;
  if (state.last) {
    const v = state.last.minutes >= 100 ? "100+" : state.last.minutes;
    text += `\nLatest: about ${v} min (chart time ~${state.last.chartTime}).`;
  } else {
    text += "\nNo reading yet.";
  }
  return text;
}

// ---------- Telegram commands ----------

async function handleCommand(env, ctx, cmd, arg) {
  const now = sgtNow();
  const state = await loadState(env);

  if (cmd === "monitor") {
    const parsed = parseMonitor(arg);
    if (parsed === null) {
      return send(env, `Please give a threshold from ${MIN_THRESHOLD} to ${MAX_THRESHOLD} minutes, and optionally how long to watch (${MIN_DURATION}m to 10h), e.g. /monitor 60 or /monitor 60 2h`);
    }
    const { threshold, duration } = parsed;
    const date = now.minutes > WINDOW_END ? tomorrow(now.date) : now.date;
    const start = date === now.date ? Math.max(now.minutes, WINDOW_START) : WINDOW_START;
    const until = endMinute(start, duration);
    const end = clock(until / 60);
    const next = { active: true, threshold, date, until, below: null };
    await saveState(env, next);
    if (date === now.date && now.minutes >= WINDOW_START) {
      await send(env, `Monitoring started: I will alert you when Woodlands SG to JB is at or below ${threshold} min. Checking now, then every 15 min until ${end}.`);
      ctx.waitUntil(runCheck(env, next));
    } else if (date === now.date) {
      await send(env, `Monitoring set for today at or below ${threshold} min. Checks start at 08:00 and run until ${end}.`);
    } else {
      await send(env, `It is past 17:45, so monitoring at or below ${threshold} min starts tomorrow at 08:00 and runs until ${end}.`);
    }
    return;
  }
  if (cmd === "stop") {
    await saveState(env, { active: false });
    return send(env, state.active ? "Monitoring stopped." : "Monitoring was not on.");
  }
  if (cmd === "status") return send(env, describeState(state, now));
  return send(env, HELP); // /start, /help and anything else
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
  const msg = update.message;
  // Ignore everyone except the owner's chat, silently.
  if (!msg || !msg.text || String(msg.chat?.id) !== String(env.TELEGRAM_CHAT_ID)) {
    return new Response("ok");
  }
  const parsed = parseCommand(msg.text);
  if (parsed) await handleCommand(env, ctx, parsed.cmd, parsed.arg);
  else await send(env, HELP);
  return new Response("ok");
}

// ---------- GitHub workflow report ----------

export async function applyReport(env, report, nowOverride) {
  const now = nowOverride || sgtNow();
  const state = await loadState(env);
  if (!state.active || state.date !== now.date) return "ignored";

  if (!report.ok) {
    if (!state.readWarned) {
      state.readWarned = true;
      await saveState(env, state);
      await send(env, `Could not read the chart: ${String(report.error || "unknown error").slice(0, 200)}`);
    }
    return "error";
  }
  const minutes = Number(report.minutes);
  const hours = Number(report.chart_hours);
  if (!Number.isFinite(minutes) || !Number.isFinite(hours)) return "bad report";
  state.readWarned = false;

  // A chart time more than 45 min old, or 20 min ahead, means the page is not current.
  const age = now.hours - hours;
  if (age < -0.34 || age > 0.75) {
    if (!state.staleWarned) {
      state.staleWarned = true;
      await saveState(env, state);
      await send(env, `The chart looks out of date (chart time ~${clock(hours)}, now ${now.label}). I will keep checking.`);
    }
    return "stale";
  }
  state.staleWarned = false;

  const below = minutes <= state.threshold;
  state.last = { minutes, chartTime: clock(hours), at: now.label };
  const shouldAlert = below && state.below !== true; // alert only on the drop
  state.below = below;
  await saveState(env, state);
  if (shouldAlert) {
    const v = minutes >= 100 ? "100+" : minutes;
    await send(env, `GO: Woodlands SG to JB is about ${v} min (chart time ~${clock(hours)}), at or below your ${state.threshold} min.`);
    return "alerted";
  }
  return below ? "still below" : "above";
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

  if (state.date < now.date) { // missed day: just switch off
    await saveState(env, { active: false });
    return;
  }
  if (state.date > now.date) return; // waiting for tomorrow

  const until = state.until ?? WINDOW_END;
  if (now.minutes > until) {
    await saveState(env, { active: false });
    await send(env, `Monitoring ended (${clock(until / 60)} passed). Send /monitor <minutes> to start again.`);
    return;
  }
  if (now.minutes >= WINDOW_START) await runCheck(env, state);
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
