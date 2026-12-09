"""离线立创 Html 里的真 3D 元件网格（``__ENGING_OBJ_PRELOAD__`` 那段 OBJ）。

立创导出「焊接辅助」Html 时，会把每个封装的三维模型（三角网格）一起塞进去：
一个 JSON，键是模型的 uuid，值是 OBJ 文本（``v`` 顶点、``f`` 面，掺着材质行）。
单位是毫米、Z 朝上，所以照着画就是**一比一的模型**，和立创自己 3D 里那套一样。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

# JSON 里那坨 OBJ 的起点（两份 Html 都这么写）
_OBJ = re.compile(r"window\.__ENGING_OBJ_PRELOAD__\s*=\s*")
MAX_HTML_BYTES = 80 * 1024 * 1024


@dataclass
class Mesh:
    """一个封装的三维网格（毫米，局部坐标：x/y 贴板面、z 朝上）。"""

    key: str = ""
    vertices: list[tuple[float, float, float]] = field(default_factory=list)
    faces: list[tuple[int, int, int]] = field(default_factory=list)
    color: tuple[float, float, float] = (0.78, 0.80, 0.84)
    low: tuple[float, float, float] = (0.0, 0.0, 0.0)
    high: tuple[float, float, float] = (0.0, 0.0, 0.0)

    def measure(self) -> None:
        if not self.vertices:
            return
        xs = [v[0] for v in self.vertices]
        ys = [v[1] for v in self.vertices]
        zs = [v[2] for v in self.vertices]
        self.low = (min(xs), min(ys), min(zs))
        self.high = (max(xs), max(ys), max(zs))

    def triangles(self):
        """(三个顶点, 法向) 的迭代器。"""
        verts = self.vertices
        for a, b, c in self.faces:
            va, vb, vc = verts[a], verts[b], verts[c]
            yield va, vb, vc, _normal(va, vb, vc)


def _normal(a, b, c) -> tuple[float, float, float]:
    ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
    nx = uy * vz - uz * vy
    ny = uz * vx - ux * vz
    nz = ux * vy - uy * vx
    length = (nx * nx + ny * ny + nz * nz) ** 0.5
    if length <= 1e-9:
        return (0.0, 0.0, 1.0)
    return (nx / length, ny / length, nz / length)


def parse_obj(text: str, key: str = "") -> Mesh:
    """OBJ 文本 → 三角网格（四边形面拆成两个三角，顶点索引按 1 起算）。"""
    mesh = Mesh(key=key)
    faces: list[tuple[int, int, int]] = []
    for line in text.splitlines():
        head = line[:2]
        if head == "v ":
            parts = line.split()
            if len(parts) >= 4:
                try:
                    mesh.vertices.append(
                        (float(parts[1]), float(parts[2]), float(parts[3]))
                    )
                except ValueError:
                    continue
        elif head == "f ":
            cells = line.split()[1:]
            indices: list[int] = []
            for cell in cells:
                index = cell.split("/")[0]
                try:
                    value = int(index)
                except ValueError:
                    continue
                indices.append(value - 1 if value > 0 else len(mesh.vertices) + value)
            for i in range(1, len(indices) - 1):
                faces.append((indices[0], indices[i], indices[i + 1]))
        elif line.startswith("Kd "):
            parts = line.split()
            if len(parts) >= 4:
                try:
                    mesh.color = (float(parts[1]), float(parts[2]), float(parts[3]))
                except ValueError:
                    pass
    mesh.faces = faces
    mesh.measure()
    return mesh


def parse_file(path) -> dict[str, Mesh]:
    """读一份离线 Html 里的全部模型网格（可能一个都没有）。"""
    target = str(path)
    try:
        import os

        if os.path.getsize(target) > MAX_HTML_BYTES:
            return {}
        with open(target, "r", encoding="utf-8", errors="ignore") as handle:
            text = handle.read()
    except OSError:
        return {}
    return parse_text(text)


def parse_text(text: str) -> dict[str, Mesh]:
    match = _OBJ.search(text)
    if match is None:
        return {}
    try:
        raw, _end = json.JSONDecoder().raw_decode(text, match.end())
    except ValueError:
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Mesh] = {}
    for key, body in raw.items():
        if not isinstance(body, str) or "v " not in body:
            continue
        mesh = parse_obj(body, key)
        if mesh.faces:
            out[key] = mesh
    return out
