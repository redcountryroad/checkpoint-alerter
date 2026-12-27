#!/usr/bin/env python3
"""Read a captured chart (both directions) and report it to the Cloudflare Worker.

  python3 scripts/report.py chart/2026-12-27/2026-12-27_1205.png

The Worker decides whether to message Telegram. This script holds no Telegram
credentials. Environment (GitHub Actions secrets):
  WORKER_URL      base URL of the Worker
  REPORT_SECRET   shared secret the Worker checks on /report
An empty or missing image path reports a capture failure.
"""
import json
import os
import sys
import urllib.error
import urllib.request

import chart_reader


def post(payload: dict) -> None:
    req = urllib.request.Request(
        os.environ["WORKER_URL"].rstrip("/") + "/report",
        data=json.dumps(payload).encode(),
        headers={
            "Content-Type": "application/json",
            "X-Report-Secret": os.environ["REPORT_SECRET"],
            "User-Agent": "traffic-report",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            print(f"Reported to Worker: HTTP {r.status}")
    except urllib.error.HTTPError as e:
        # Print only the status: never the URL or headers.
        sys.exit(f"Worker rejected the report: HTTP {e.code}")
    except urllib.error.URLError:
        sys.exit("Could not reach the Worker.")


def main() -> None:
    path = sys.argv[1] if len(sys.argv) > 1 else ""
    if not path:
        post({"ok": False, "error": "the capture step failed"})
        return
    try:
        readings, errors = chart_reader.read_all(path)
    except (ValueError, OSError) as e:
        post({"ok": False, "error": str(e)[:200]})
        return
    # Send both directions; the Worker uses the one the user is monitoring.
    payload = {"ok": True,
               "readings": {k: {"minutes": m, "chart_hours": round(h, 3)} for k, (m, h) in readings.items()},
               "errors": {k: v[:200] for k, v in errors.items()}}
    for key, (minutes, hours) in readings.items():
        print(f"Read {key}: {minutes} min at chart hour {hours:.2f}")
    post(payload)


if __name__ == "__main__":
    main()
