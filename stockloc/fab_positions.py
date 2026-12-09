"""Component positions from the JSON payload of a flying-probe export."""

import json
import math
from collections import defaultdict
from dataclasses import dataclass


@dataclass(frozen=True)
class FabPosition:
    ref: str
    x: float
    y: float
    width: float
    height: float
    rotation: float
    side: str
    pad_center: tuple[float, float] | None = None


def _rows(table, *columns):
    if not isinstance(table, dict):
        return
    fields, rows = table.get('fields'), table.get('rows')
    if not isinstance(fields, list) or not isinstance(rows, list):
        return
    if any(fields.count(c) != 1 for c in columns):
        return
    indices = [fields.index(c) for c in columns]
    for row in rows:
        if isinstance(row, list) and len(row) == len(fields):
            yield tuple(row[i] for i in indices)


def _numbers(*values):
    if any(isinstance(v, bool) for v in values):
        return None
    try:
        nums = tuple(map(float, values))
    except (ValueError, TypeError, OverflowError):
        return None
    return nums if all(map(math.isfinite, nums)) else None


def parse_flying_probe(data: bytes) -> list[FabPosition]:
    """Return unmirrored Gerber coordinates (mm), source degrees and top/bottom.

    Width and height are measured along the component axes; pad_center and the
    original (x, y) are both in Gerber coordinates. No pins means no pad_center.
    """
    try:
        doc = json.loads(data)
    except (ValueError, UnicodeError, RecursionError):
        return []
    if not isinstance(doc, dict):
        return []
    scale = {'mm': 1.0, 'mil': 0.0254}.get(str(doc.get('lengthUnit')).strip().lower())
    if scale is None:
        return []

    pads = defaultdict(list)
    for name, *raw in _rows(doc.get('pins'), 'PIN_NAME', 'PIN_X', 'PIN_Y',
                            'PAD_SIZEX', 'PAD_SIZEY', 'PAD_ANGLE'):
        if not isinstance(name, str):
            continue
        ref, _, pin = name.strip().rpartition('_')
        nums = _numbers(*raw)
        if ref and pin and nums and nums[2] > 0 and nums[3] > 0:
            pads[ref].append(nums)

    components = []
    origins = defaultdict(set)
    for ref, layer, *raw in _rows(doc.get('components'), 'COMPONENT_NAME', 'LAYER',
                                  'X_COORDINATE', 'Y_COORDINATE', 'ANGLE'):
        nums = _numbers(*raw)
        if not isinstance(ref, str) or not ref.strip() or layer not in ('T', 'B') or not nums:
            continue
        ref = ref.strip()
        x, y, rotation = nums
        components.append((ref, layer, x, y, rotation))
        origins[ref].add((layer, x, y))

    result = []
    for ref, layer, x, y, rotation in components:
        angle = math.radians(rotation % 360)
        c, s = math.cos(angle), math.sin(angle)
        min_u = min_v = math.inf
        max_u = max_v = -math.inf
        # Unqualified pin names cannot distinguish panel copies at different origins.
        owned = pads.get(ref, ()) if len(origins[ref]) == 1 else ()
        for px, py, sx, sy, pad_angle in owned:
            # Rotate offsets into the component frame, then project the pad axes.
            dx, dy = (px - x) * scale, (py - y) * scale
            u, v = dx * c + dy * s, -dx * s + dy * c
            relative = math.radians(pad_angle % 360 - rotation % 360)
            a, b = abs(math.cos(relative)), abs(math.sin(relative))
            half_u = (sx * scale * a + sy * scale * b) / 2
            half_v = (sx * scale * b + sy * scale * a) / 2
            if all(map(math.isfinite, (u, v, half_u, half_v))):
                min_u, max_u = min(min_u, u - half_u), max(max_u, u + half_u)
                min_v, max_v = min(min_v, v - half_v), max(max_v, v + half_v)
        if math.isfinite(min_u):
            center_u, center_v = (min_u + max_u) / 2, (min_v + max_v) / 2
            width, height = max_u - min_u, max_v - min_v
            pad_center = (x * scale + center_u * c - center_v * s,
                          y * scale + center_u * s + center_v * c)
        else:
            width, height = 1.6, 1.0
            pad_center = None
        result.append(FabPosition(ref, x * scale, y * scale, width, height,
                                  rotation, 'top' if layer == 'T' else 'bottom',
                                  pad_center))
    return result
