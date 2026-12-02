"""Turn an ASCII maze into world-space geometry (pixels)."""
import numpy as np

import config


def _center(cx, cy):
    return np.array([
        config.MARGIN + cx * config.CELL + config.CELL / 2.0,
        config.MARGIN + cy * config.CELL + config.CELL / 2.0,
    ])


def parse(ascii_map):
    """Return a dict with walls, holes, start, goal, grid size and window size.

    walls: list of (left, top, right, bottom)
    holes: list of (cx, cy) centers
    start/goal: (cx, cy) centers
    """
    rows = ascii_map.strip("\n").splitlines()
    h = len(rows)
    w = max(len(r) for r in rows)

    walls, holes = [], []
    start = goal = None
    for cy, row in enumerate(rows):
        for cx in range(w):
            ch = row[cx] if cx < len(row) else "#"
            if ch == "#":
                left = config.MARGIN + cx * config.CELL
                top = config.MARGIN + cy * config.CELL
                walls.append((left, top, left + config.CELL, top + config.CELL))
            elif ch == "o":
                holes.append(_center(cx, cy))
            elif ch == "S":
                start = _center(cx, cy)
            elif ch == "G":
                goal = _center(cx, cy)

    if start is None or goal is None:
        raise ValueError("maze must contain both an 'S' start and a 'G' goal")

    return {
        "walls": walls,
        "holes": holes,
        "start": start,
        "goal": goal,
        "cols": w,
        "rows": h,
        "size": (config.MARGIN * 2 + w * config.CELL,
                 config.MARGIN * 2 + h * config.CELL),
    }
