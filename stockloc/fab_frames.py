"""Match rectangular Gerber legend outlines to known placements (board-local mm)."""

import math
from collections import defaultdict
from dataclasses import replace

from .gerber import SILK_BOTTOM, SILK_TOP


def _cell(x, y):
    return math.floor(x / 8), math.floor(y / 8)


def _near(index, x, y, radius):
    x0, y0 = _cell(x - radius, y - radius)
    x1, y1 = _cell(x + radius, y + radius)
    if (x1 - x0 + 1) * (y1 - y0 + 1) > len(index):
        return {item for (i, j), items in index.items() if x0 <= i <= x1 and y0 <= j <= y1 for item in items}
    return {item for i in range(x0, x1 + 1) for j in range(y0, y1 + 1)
            for item in index.get((i, j), ())}


def _frame(mark, lines, neighbors):
    angle = math.radians(mark.rotation)
    c, s = math.cos(angle), math.sin(angle)

    def local(x, y):
        dx, dy = x - mark.x, y - mark.y
        return dx * c + dy * s, dy * c - dx * s

    horizontal, vertical = [], []
    for a, b, pen in lines:
        u, v = local(*a)
        x, y = local(*b)
        reach = max(mark.width, mark.height) * 1.5 + .6
        if max(min(abs(u), abs(x)), min(abs(v), abs(y))) > reach:
            continue
        # A corner requires two straight arms aligned with the footprint axes.
        if abs(v - y) <= .02 * abs(u - x) and abs(u - x) > .07:
            horizontal.append(((v + y) / 2, min(u, x), max(u, x), pen))
        elif abs(u - x) <= .02 * abs(v - y) and abs(v - y) > .07:
            vertical.append(((u + x) / 2, min(v, y), max(v, y), pen))

    corners = defaultdict(set)
    for y, left, right, pen in horizontal:
        for x, bottom, top, pen2 in vertical:
            if abs(pen - pen2) > .01:
                continue
            # Endpoints, not infinite lines: don't turn text or crossing strokes
            # into an outline. Allow small rounded or clipped pin-1 corners.
            dx = x - right if x > 0 else left - x
            dy = y - top if y > 0 else bottom - y
            gap = min(.5, 4 * pen, .5 * min(mark.width, mark.height))
            if -.025 <= dx <= gap and -.025 <= dy <= gap:
                corners[x > 0, y > 0].add((x, y, pen))

    others = [local(other.x, other.y) for other in neighbors if other != mark]
    def corner_at(group, x, y, pen):
        return any(abs(a - x) < .035 and abs(b - y) < .035 and abs(q - pen) < .01
                   for a, b, q in group)

    best, best_error = None, math.inf
    for left, bottom, pen in corners[False, False]:
        for right, top, p in corners[True, True]:
            if abs(p - pen) > .01:
                continue
            w, h = right - left, top - bottom
            u, v = (left + right) / 2, (bottom + top) / 2
            if (abs(u) > .2 * w or abs(v) > .2 * h or
                    max(w, h) > 2 * max(mark.width, mark.height) + .6):
                continue
            if not (corner_at(corners[True, False], right, bottom, pen) and
                    corner_at(corners[False, True], left, top, pen)):
                continue
            if any(left <= a <= right and bottom <= b <= top for a, b in others):
                continue  # One big rectangle around a row is not a part outline.
            error = abs(u) / w + abs(v) / h + .1 * (abs(math.log(w / mark.width)) + abs(math.log(h / mark.height)))
            if error < best_error:
                best_error = error
                best = replace(mark, x=mark.x + u * c - v * s, y=mark.y + u * s + v * c, width=w, height=h)
    return best or mark


def silk_frames(marks, fab):
    """Prefer four consistent legend corners; ambiguous/absent outlines keep the pad box."""
    matched = {}
    for side, function in (('top', SILK_TOP), ('bottom', SILK_BOTTOM)):
        layer = fab.get(function)
        if not layer or not layer.strokes:
            continue
        ends, centers = defaultdict(set), defaultdict(set)
        for points, pen in layer.strokes:
            for a, b in zip(points, points[1:]):
                if math.dist(a, b) > .07:
                    segment = (a, b, pen)
                    ends[_cell(*a)].add(segment)
                    ends[_cell(*b)].add(segment)
        face = [mark for mark in marks if mark.side == side]
        for mark in face:
            centers[_cell(mark.x, mark.y)].add(mark)
        for mark in face:
            radius = math.hypot(mark.width, mark.height) + 1
            lines = _near(ends, mark.x, mark.y, radius)
            neighbors = _near(centers, mark.x, mark.y, radius)
            matched[mark] = _frame(mark, lines, neighbors)
    return tuple(matched.get(mark, mark) for mark in marks)
