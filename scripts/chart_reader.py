#!/usr/bin/env python3
"""Read the latest SG->JB Woodlands value from a chart image.

It only reads an image file you give it. It never contacts any website.

  python3 scripts/chart_reader.py chart/2026-12-27/2026-12-27_1205.png
"""
import sys
from pathlib import Path

from PIL import Image


def is_dark(c):
    return max(c) < 110


def is_solid_red(c):
    # the dotted "1 week ago" line is pink, so it fails the green/blue test
    return c[0] > 190 and c[1] < 90 and c[2] < 90


def clusters(values, gap=2):
    out = []
    for v in values:
        if out and v - out[-1][-1] <= gap:
            out[-1].append(v)
        else:
            out.append([v])
    return [sum(c) / len(c) for c in out]


def find_panels(px, w, h):
    """Find each plot by its y-axis plus the evenly spaced 2-hour ticks under its x-axis."""
    panels = []
    for x in range(w):
        run = 0
        for y in range(h + 1):
            if y < h and is_dark(px[x, y]):
                run += 1
                continue
            length, run = run, 0
            if length < 0.12 * w:
                continue
            top, scale = y - length, length / 155.0
            # the run includes the 12AM tick, so look a few pixels up for the x-axis
            end = y - 1
            base = next((b for b in range(end, end - int(12 * scale) - 2, -1)
                         if all(x + i < w and is_dark(px[x + i, b]) for i in range(int(100 * scale)))), None)
            if base is None:
                continue
            row = min(h - 1, base + max(2, round(4 * scale)))
            # ticks are thin and often grey after anti-aliasing, so allow a lighter tone here
            ticks = clusters([i for i in range(max(0, x - 2), w) if max(px[i, row]) < 170])
            if len(ticks) < 12:
                continue
            ticks = ticks[:12]
            gaps = [b - a for a, b in zip(ticks, ticks[1:])]
            step = (ticks[-1] - ticks[0]) / 11
            if step < 10 or any(abs(g - step) > max(2.5, 0.08 * step) for g in gaps):
                continue
            if any(abs(p["base"] - base) < 5 for p in panels):
                continue
            panels.append({"x0": ticks[0], "top": top, "base": base,
                           "hour_px": step / 2, "scale": (base - top) / 150.0})
    return sorted(panels, key=lambda p: p["top"])


def read_chart(source):
    im = Image.open(source).convert("RGB")
    px, (w, h) = im.load(), im.size
    panels = find_panels(px, w, h)
    if len(panels) != 2:
        raise ValueError("I need the whole chart (both graphs), as a screenshot or saved image.")
    p = panels[0]  # top graph is SG to JB
    s = p["scale"]
    right = min(w, int(p["x0"] + 24.2 * p["hour_px"]))
    ys = range(max(0, int(p["top"] - 4 * s)), min(h, int(p["base"] + 4 * s)))
    red = {}
    for x in range(int(p["x0"]) + 2, right):
        col = [y for y in ys if is_solid_red(px[x, y])]
        if col:
            red[x] = col
    if not red:
        raise ValueError("No solid red line found.")
    last = max(red)
    cx = min(red, key=lambda x: abs(x - (last - 3 * s)))  # centre of the end dot
    cy = (min(red[cx]) + max(red[cx])) / 2
    minutes = 20 + (p["base"] - cy) / (p["base"] - p["top"]) * 80
    hours = (cx - p["x0"]) / p["hour_px"]
    return round(minutes), hours


def clock(hours):
    total = int(round(hours * 4) * 15) % (24 * 60)  # nearest 15 minutes
    return f"{total // 60:02d}:{total % 60:02d}"


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    path = Path(sys.argv[1])
    try:
        minutes, hours = read_chart(path)
    except (ValueError, OSError) as e:
        sys.exit(f"Could not read {path.name}: {e}")
    value = "100+" if minutes >= 100 else str(minutes)
    print(f"Woodlands SG to JB: about {value} min (chart time ~{clock(hours)})")


if __name__ == "__main__":
    main()
