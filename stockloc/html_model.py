"""离线立创 Html 里的元件坐标：位号、位置（毫米）、尺寸、旋转、在哪一面。

立创导出 HTML 时会把整块板的焊接数据塞在 ``window.files`` 里，其中
``bom_merge.data`` 是一个 JSON 字符串，里面 ``designator_info`` 的 ``top`` /
``bottom`` 两个数组就是每颗元件的真实位置（``ec.x`` / ``ec.y``，毫米；
``ec.dx`` / ``ec.dy`` 是它的外形尺寸；``ec.ang`` 是旋转角度）。

拿到这些数字，我们就能自己画一块**一比一**的板：板框来自 Gerber，元件按
这里的坐标和尺寸摆上去，选中某个位号时把对应的那颗点亮。比「只能看一张
截图」强，因为相机可以真的转起来。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

# HTML 里 ``window.files = {...}`` 后面那一大坨 JSON 的起点
_FILES = re.compile(r"window\.files\s*=\s*")
MAX_HTML_BYTES = 80 * 1024 * 1024


@dataclass(frozen=True)
class Component:
    """一颗元件：位号 + 板面坐标（毫米，原点左下）+ 外形尺寸（毫米）。

    ``mesh_uuid`` 指向离线 Html 里 ``__ENGING_OBJ_PRELOAD__`` 的三角网格
    （同一份 Html 里的 ``obj_mesh.parse_file`` 能读出来）：有位号就有模型，
    所以画出来是一比一的真 3D，而不是按封装估的方块。
    """

    ref: str
    x: float
    y: float
    width: float
    height: float
    rotation: float = 0.0
    side: str = "top"
    mesh_uuid: str = ""
    mesh_offset: tuple[float, float, float] = (0.0, 0.0, 0.0)

    @property
    def label(self) -> str:
        return self.ref


@dataclass
class HtmlModel:
    """一份离线 Html 里的板数据：元件列表 + 板名（拿来做标题）。"""

    board: str = ""
    pcb: str = ""
    components: list[Component] = None  # type: ignore[assignment]
    # 这份 Html 里带的三角网格（uuid → obj_mesh.Mesh）；元件按 mesh_uuid 取
    meshes: dict = None  # type: ignore[assignment]
    path: str = ""

    def __post_init__(self) -> None:
        if self.components is None:
            self.components = []
        if self.meshes is None:
            self.meshes = {}

    def refs(self) -> set[str]:
        return {item.ref.upper() for item in self.components}

    def by_ref(self, ref: str) -> list[Component]:
        key = str(ref or "").upper()
        return [item for item in self.components if item.ref.upper() == key]

    def summary(self) -> str:
        top = sum(1 for item in self.components if item.side == "top")
        bottom = len(self.components) - top
        return f"{len(self.components)} 颗（顶层 {top} / 底层 {bottom}）"


def parse(text: str) -> HtmlModel | None:
    """从 HTML 文本里读元件坐标 + 三维网格；读不到坐标返回 ``None``。"""
    model = _files_json(text)
    if model is None:
        return None
    inner = model.get("designator_info")
    if not isinstance(inner, list) or not inner:
        return None
    out = HtmlModel(
        board=str(model.get("file_info", {}).get("board") or ""),
        pcb=str(model.get("file_info", {}).get("pcb_name") or ""),
    )
    for group in inner:
        if not isinstance(group, dict):
            continue
        for side in ("top", "bottom"):
            for item in group.get(side) or []:
                part = _component(item, side)
                if part is not None:
                    out.components.append(part)
    if not out.components:
        return None
    try:
        from . import obj_mesh

        out.meshes = obj_mesh.parse_text(text)
    except Exception:  # noqa: BLE001 - 网格读不出来就退回方块，不影响看板
        out.meshes = {}
    return out


def parse_file(path) -> HtmlModel | None:
    """读一份离线 Html 文件里的元件坐标（连同里面的三维网格）。"""
    target = Path(str(path))
    try:
        if target.stat().st_size > MAX_HTML_BYTES:
            return None
        text = target.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    model = parse(text)
    if model is not None:
        model.path = str(target)
    return model


def _files_json(text: str) -> dict | None:
    """抠出 ``window.files`` 里 ``bom_merge.data`` 那一层（它自己还是个 JSON）。"""
    match = _FILES.search(text)
    if match is None:
        return None
    try:
        outer, _end = json.JSONDecoder().raw_decode(text, match.end())
    except ValueError:
        return None
    if not isinstance(outer, dict):
        return None
    raw = outer.get("bom_merge")
    if not isinstance(raw, str):
        return None
    try:
        merged = json.loads(raw)
        inner = json.loads(merged.get("data") or "{}")
    except (ValueError, TypeError):
        return None
    return inner if isinstance(inner, dict) else None


def _component(item: dict, side: str) -> Component | None:
    """``ec`` 里的 x/y 是毫米、dx/dy 是外形尺寸、ang 是旋转角度。

    ``model.uuid`` 指向同一份 Html 里的三维网格；``model.dx/dy/dz`` 是这个
    模型相对元件锚点的偏移（立创的模型原点不一定在元件中心）。
    """
    ref = str(item.get("des") or "").strip()
    if not ref:
        return None
    ec = item.get("ec") or {}
    if not isinstance(ec, dict):
        return None
    try:
        x = float(ec.get("x") or 0.0)
        y = float(ec.get("y") or 0.0)
    except (TypeError, ValueError):
        return None
    width = _number(ec.get("dx")) or 1.6
    height = _number(ec.get("dy")) or 0.8
    rotation = _number(ec.get("ang")) or 0.0
    # 立创给的是外框（含焊盘），缩到元件本体：差太远的话画出来像一整块砖头
    width = max(min(width * 0.72, 20.0), 0.3)
    height = max(min(height * 0.72, 20.0), 0.3)
    model = item.get("model") or {}
    mesh_uuid = ""
    offset = (0.0, 0.0, 0.0)
    if isinstance(model, dict):
        mesh_uuid = str(model.get("uuid") or "")
        offset = (
            _number(model.get("dx")) or 0.0,
            _number(model.get("dy")) or 0.0,
            _number(model.get("dz")) or 0.0,
        )
    return Component(
        ref=ref.upper(),
        x=x,
        y=y,
        width=width,
        height=height,
        rotation=rotation,
        side=side,
        mesh_uuid=mesh_uuid,
        mesh_offset=offset,
    )


def _number(value) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None
