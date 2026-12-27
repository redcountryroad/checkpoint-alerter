#!/usr/bin/env python3
"""Capture today's traffic panel from https://www.checkpoint.sg/week/ as a PNG.

Saves chart/YYYY-MM-DD/YYYY-MM-DD_HHMM.png (Singapore time). When run by the
GitHub workflow it also writes `shot=<path>` to $GITHUB_OUTPUT.
"""
import os
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

URL = "https://www.checkpoint.sg/week/"
SGT = ZoneInfo("Asia/Singapore")
REPO_ROOT = Path(__file__).resolve().parent.parent
CAPTURES_DIR = REPO_ROOT / "chart"

# The page has one `.wrapper` per day (3 days back to 3 days ahead). Each holds a
# `.header` like "TRAFFIC ON SAT 26/12 AND SAME DAY LAST WEEK (MINS)" and an <img>
# with the SG TO JB and JB TO SG charts. Today's wrapper is picked by the date in
# its header. If the site changes its markup, adjust these two selectors
# (browser DevTools -> Inspect the panel).
DAY_WRAPPER = ".wrapper"
DAY_HEADER = ".header"
WEEKDAYS = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]
# Fallback clip (x, y, width, height) in CSS pixels, used if today's panel is missing.
FALLBACK_CLIP = {"x": 0, "y": 0, "width": 1280, "height": 1400}
VIEWPORT = {"width": 1280, "height": 1600}


def capture(out_path: Path, today: date) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            viewport=VIEWPORT,
            # The site serves the chart as a small (~427px) image. Rendering at 3x
            # gives a smoothly upscaled PNG that chart_reader.py can read reliably.
            device_scale_factor=3,
            timezone_id="Asia/Singapore",
            locale="en-SG",
        )
        page = context.new_page()
        page.goto(URL, wait_until="networkidle", timeout=60_000)
        # The charts are <img> files: wait until they have all loaded.
        try:
            page.wait_for_function(
                "() => { const i = [...document.querySelectorAll('.wrapper img')];"
                " return i.length > 0 && i.every(x => x.complete && x.naturalWidth > 0); }",
                timeout=30_000,
            )
        except PlaywrightTimeout:
            print("warning: chart images did not finish loading", file=sys.stderr)

        # Today's panel, found by the date in its header, e.g. "SAT 26/12".
        label = f"{WEEKDAYS[today.weekday()]} {today:%d/%m}"
        panel = page.locator(DAY_WRAPPER).filter(
            has=page.locator(DAY_HEADER, has_text=f"TRAFFIC ON {label}")
        ).first
        if panel.count() and panel.is_visible():
            print(f"Capturing panel: TRAFFIC ON {label}")
            panel.screenshot(path=str(out_path))
        else:
            print(f"No panel for {label}; using clipped viewport fallback", file=sys.stderr)
            page.screenshot(path=str(out_path), clip=FALLBACK_CLIP, full_page=True)

        browser.close()


def main() -> int:
    now = datetime.now(SGT)
    out_path = CAPTURES_DIR / f"{now:%Y-%m-%d}" / f"{now:%Y-%m-%d_%H%M}.png"
    print(f"Capturing at {now:%Y-%m-%d %H:%M} SGT")
    capture(out_path, now.date())
    rel = out_path.relative_to(REPO_ROOT)
    print(f"Saved {rel}")
    # Tell the workflow which file to read and report.
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"shot={rel}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
