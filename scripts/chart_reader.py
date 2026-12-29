#!/usr/bin/env python3
"""Read the latest Woodlands and Tuas values, both directions, from a chart image.

It only reads an image file you give it. It never contacts any website.

  python3 scripts/chart_reader.py chart/2026-12-27/2026-12-27_1205.png [woodlands/sgjb tuas/jbsg ...]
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
    gap_max = max(6, round(0.03 * w))  # just after midnight the line's end dots sit on the y-axis
    for x in range(w):
        start = last = None   # first and last dark pixel of the current run
        for y in range(h + 1):
            if y < h and is_dark(px[x, y]):
                if start is None:
                    start = y
                last = y
                continue
            if start is not None and y < h and y - last <= gap_max:
                continue  # a dot or line crossing the axis: keep the run going
            if start is None:
                continue
            length, y, start = last - start + 1, last + 1, None
            if length < 0.12 * w:
                continue
            top, scale = y - length, length / 155.0
            # the run includes the 12AM tick, so look a few pixels up for the x-axis
            end = y - 1
            # a chart line lying on the axis (traffic at the 20 minute floor) can
            # hide a few pixels of it, so accept a nearly complete dark row
            span = int(100 * scale)
            base = next((b for b in range(end, end - int(12 * scale) - 2, -1)
                         if x + span < w and sum(is_dark(px[x + i, b]) for i in range(span)) >= 0.9 * span), None)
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


# The chart has two graphs: SG to JB on top, JB to SG below. Each has a red
# Woodlands line and a black Tuas line.
DIRECTIONS = {"sgjb": ("SG to JB", 0), "jbsg": ("JB to SG", 1)}
CHECKPOINTS = {"woodlands": "Woodlands", "tuas": "Tuas"}


def is_black(c):
    # the dotted "1 week ago" Tuas line is grey, so it fails this test
    return max(c) < 80


def read_panel(px, w, h, p, checkpoint="woodlands"):
    """Read the last point of one checkpoint's solid line in one graph."""
    s = p["scale"]
    right = min(w, int(p["x0"] + 24.2 * p["hour_px"]))
    ys = range(max(0, int(p["top"] - 4 * s)), min(h, int(p["base"] + 4 * s)))
    red = {}
    for x in range(int(p["x0"]) + 2, right):
        col = [y for y in ys if is_solid_red(px[x, y])]
        if col:
            red[x] = col
    if checkpoint == "woodlands":
        if not red:
            raise ValueError("No solid red line found.")
        last = max(red)
        cx = min(red, key=lambda x: abs(x - (last - 3 * s)))  # centre of the end dot
        cy = (min(red[cx]) + max(red[cx])) / 2
    else:
        # Both lines end at the same time, so find the end from the red line, then
        # read the black line in that column. The black axis sits at the bottom,
        # so ignore it: a line on the axis means 20 minutes (the chart floor).
        if not red:
            raise ValueError("No solid red line found, so the chart end could not be located.")
        last = max(red)
        cx = last - 3 * s
        axis = p["base"] - round(5 * s)
        top = max(0, int(p["top"] - 4 * s))

        def black_in(x):
            return [y for y in range(top, int(axis)) if is_black(px[x, y])]

        near = [x for x in range(int(cx - 8 * s), min(w, int(cx + 8 * s)))
                if x > p["x0"] + 2 and black_in(x)]
        if near:
            cx = max(near) - 3 * s  # centre of the end dot, as for the red line
            if cx < p["x0"] + 5 * s:
                cx = max(near) - s  # the dot sits on the black y-axis (just after midnight): read its right edge
            col = black_in(int(round(cx)))
            cy = (min(col) + max(col)) / 2 if col else p["base"]
        else:
            cy = p["base"]
    minutes = 20 + (p["base"] - cy) / (p["base"] - p["top"]) * 80
    hours = (cx - p["x0"]) / p["hour_px"]
    return round(minutes), hours


def load_panels(source):
    im = Image.open(source).convert("RGB")
    px, (w, h) = im.load(), im.size
    panels = find_panels(px, w, h)
    if len(panels) != 2:
        raise ValueError("I need the whole chart (both graphs), as a screenshot or saved image.")
    return px, w, h, panels


def read_chart(source, checkpoint="woodlands", direction="sgjb"):
    """Return (minutes, chart_hours) for one checkpoint and direction."""
    px, w, h, panels = load_panels(source)
    return read_panel(px, w, h, panels[DIRECTIONS[direction][1]], checkpoint)


def read_all(source):
    """Read every checkpoint and direction. Returns (readings, errors), keyed "checkpoint/direction"."""
    px, w, h, panels = load_panels(source)
    readings, errors = {}, {}
    for cp in CHECKPOINTS:
        for key, (_, index) in DIRECTIONS.items():
            try:
                readings[f"{cp}/{key}"] = read_panel(px, w, h, panels[index], cp)
            except ValueError as e:
                errors[f"{cp}/{key}"] = str(e)
    return readings, errors


def clock(hours):
    total = int(round(hours * 4) * 15) % (24 * 60)  # nearest 15 minutes
    return f"{total // 60:02d}:{total % 60:02d}"


def main():
    wanted = sys.argv[2:]
    if len(sys.argv) < 2 or any(
        k.split("/")[0] not in CHECKPOINTS or k.split("/")[-1] not in DIRECTIONS for k in wanted
    ):
        sys.exit(__doc__)
    path = Path(sys.argv[1])
    try:
        readings, errors = read_all(path)
    except (ValueError, OSError) as e:
        sys.exit(f"Could not read {path.name}: {e}")
    for key in wanted or list(readings) + list(errors):
        cp, d = key.split("/")
        label = f"{CHECKPOINTS[cp]} {DIRECTIONS[d][0]}"
        if key not in readings:
            print(f"{label}: could not read ({errors[key]})")
            continue
        minutes, hours = readings[key]
        value = "100+" if minutes >= 100 else str(minutes)
        print(f"{label}: about {value} min (chart time ~{clock(hours)})")


if __name__ == "__main__":
    main()
