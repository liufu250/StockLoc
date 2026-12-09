"""把档案攒成一块可画的 3D 板：板框（Gerber）+ 元件（离线 Html / 坐标文件）。

三样数据凑在一起才有「一比一」的板：

* **板框**来自制版文件（Gerber 包），毫米、原点在板子左下角；
* **元件位置**来自立创离线 Html（``html_model``：``ec.x/y`` 是毫米、
  ``ec.dx/dy`` 是外形、``ec.ang`` 是旋转），或者贴片机坐标文件；
* **尺寸**按位号对应的封装查表（Html 里给了外形就直接用）。

Html 的坐标是以导出时那个「基准点」为原点的，和 Gerber 的原点不一定重合；
两边都按「包围盒中心对齐」摆一次：板框和元件的中心重合，尺寸还是一比一。
只有 Html、没有板框时，用元件包围盒 + 一点边距当板形（总比没有好）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from . import gerber, html_model
from .machine import Placement
from .ui import model3d as model

# 没有板框时，元件包围盒外留的边距（毫米）
MARGIN_MM = 2.5


@dataclass
class BoardScene:
    """一块板的三维数据（都来自真实文件，尺寸一比一）。"""

    scene: model.Scene = field(default_factory=model.Scene)
    source: str = ""  # 数据从哪来（界面提示用）
    note: str = ""

    def has_parts(self) -> bool:
        return bool(self.scene.parts)

    def refs_in_rows(self, rows) -> set[str]:
        """清单里的位号（焊接行 → 位号集合），用来在 3D 上整片点亮。"""
        it = iter(rows or ())
        refs: set[str] = set()
        for row in it:
            for ref in getattr(row, "refs", ()) or ():
                if ref:
                    refs.add(str(ref).upper())
        return refs

    def has_board(self) -> bool:
        return bool(self.scene.outline)

    def summary(self) -> str:
        text = f"{self.scene.width:.0f}×{self.scene.height:.0f} mm"
        if self.scene.parts:
            top = sum(1 for part in self.scene.parts if part.side == "top")
            text += f" · {len(self.scene.parts)} 颗元件（顶层 {top}）"
        else:
            text += " · 只有板形（没有元件坐标）"
        return text

    def detail(self) -> str:
        """一句更完整的话（顶栏提示用）：板形 + 元件 + 数据来源。"""
        text = self.summary()
        if self.source:
            text += f" · {self.source}"
        return text


def build(
    board,
    *,
    fab=None,
    html=None,
    placements: tuple[Placement, ...] = (),
) -> BoardScene:
    """按有的数据攒一块板：``fab`` 是 Gerber 解析结果，``html`` 是元件列表。"""
    out = BoardScene()
    parts = _parts_from_html(html) if html is not None else []
    if not parts and placements:
        parts = _parts_from_placements(placements)
        out.source = "坐标文件"
    elif parts:
        out.source = f"立创 Html（{html.board or html.pcb}）"
    if fab is not None and fab.width > 0 and fab.height > 0:
        out.scene.outline = list(fab.outline) or [
            (0.0, 0.0),
            (fab.width, 0.0),
            (fab.width, fab.height),
            (0.0, fab.height),
        ]
        out.scene.width = fab.width
        out.scene.height = fab.height
        out.scene.thickness = model3d_thickness()
    else:
        _outline_from_parts(out.scene, parts)
    out.scene.parts = _aligned(out.scene, parts)
    if not out.scene.parts and not fab is not None:
        out.note = "只有元件坐标，没有板框"
    return out


def model3d_thickness() -> float:
    """板厚（毫米）：FR-4 常见 1.6，和 Gerber 无关。"""
    return 1.6


def _parts_from_html(html: html_model.HtmlModel | None) -> list[model.Part3D]:
    """Html 里的每颗元件：位置 + 旋转 + 它的三维网格（没有网格才退回方块）。

    网格是模型自己的局部坐标（原点常常是封装的锚点，不一定在几何中心），
    所以按包围盒中心把它对齐到元件位置上；Html 里那个 ``model.dx/dy`` 是立创
    编辑器画布上的偏移，不是板面坐标，套上去会把元件甩到板子外面。
    """
    if html is None:
        return []
    parts: list[model.Part3D] = []
    for item in html.components:
        size = (
            max(item.width, 0.3),
            max(item.height, 0.3),
            _height_for(item.width, item.height),
        )
        mesh = (html.meshes or {}).get(item.mesh_uuid) if item.mesh_uuid else None
        offset = (0.0, 0.0, 0.0)
        if mesh is not None and mesh.vertices:
            offset = (
                -(mesh.low[0] + mesh.high[0]) / 2,
                -(mesh.low[1] + mesh.high[1]) / 2,
                0.0,
            )
            size = (
                max(mesh.high[0] - mesh.low[0], 0.3),
                max(mesh.high[1] - mesh.low[1], 0.3),
                max(mesh.high[2] - mesh.low[2], 0.1),
            )
        parts.append(
            model.Part3D(
                ref=item.ref,
                x=item.x,
                y=item.y,
                size=size,
                rotation=item.rotation,
                side=item.side,
                mesh=mesh,
                offset=offset,
            )
        )
    return parts


def _parts_from_placements(placements) -> list[model.Part3D]:
    parts: list[model.Part3D] = []
    for index, item in enumerate(placements or ()):
        if item.x is None or item.y is None:
            continue
        size = model.part_size(item.footprint, item.value)
        parts.append(
            model.Part3D(
                ref=str(item.ref or "").upper() or f"#{index + 1}",
                x=float(item.x),
                y=float(item.y),
                size=size,
                rotation=float(item.rotation or 0.0),
                side="bottom" if item.side == "bottom" else "top",
            )
        )
    return parts


def _height_for(width: float, height: float) -> float:
    """Html 只给平面外形，高度按面积估：小元件薄、大元件厚（不超过 5 mm）。"""
    area = max(width * height, 0.09)
    return min(max(area / 10.0, 0.35), 5.0)


def _outline_from_parts(scene: model.Scene, parts) -> None:
    """没有板框：元件包围盒 + 边距当板形（尺寸还是真实的，形状只是近似）。"""
    if not parts:
        return
    xs = [part.x for part in parts]
    ys = [part.y for part in parts]
    min_x, max_x = min(xs) - MARGIN_MM, max(xs) + MARGIN_MM
    min_y, max_y = min(ys) - MARGIN_MM, max(ys) + MARGIN_MM
    scene.width = max(max_x - min_x, 1.0)
    scene.height = max(max_y - min_y, 1.0)
    scene.thickness = model3d_thickness()
    scene.outline = [
        (0.0, 0.0),
        (scene.width, 0.0),
        (scene.width, scene.height),
        (0.0, scene.height),
    ]
    for part in parts:
        part.x -= min_x
        part.y -= min_y


def _aligned(scene: model.Scene, parts) -> list[model.Part3D]:
    """有板框时：把元件整体平移，让它的包围盒中心落在板子中心。"""
    if not parts or not scene.outline:
        return parts
    xs = [part.x for part in parts]
    ys = [part.y for part in parts]
    dx = scene.width / 2 - (min(xs) + max(xs)) / 2
    dy = scene.height / 2 - (min(ys) + max(ys)) / 2
    if abs(dx) < 1e-6 and abs(dy) < 1e-6:
        return parts
    for part in parts:
        part.x += dx
        part.y += dy
    return parts


def load(store, board) -> BoardScene:
    """从板子档案里凑一块 3D 板：有 Gerber 就有板形，有 Html / 坐标就有元件。"""
    from . import board_files, html_match

    fab = None
    try:
        fab = board_files.fab(store, board)
    except Exception:  # noqa: BLE001 - 包坏了不该挡住看板
        fab = None
    html = None
    note = ""
    html_path = board_files.html_of(store, board)
    if html_path is not None:
        html = html_model.parse_file(html_path)
    if html is None and fab is not None:
        # 档案没记着 Html（或者没被传过）：按位号覆盖率去找那块板的那份导出
        # —— 文件名是立创起的，按名字找永远找不到；再按板形核一遍，别认错板
        refs = _refs_of(store, board)
        found = html_match.find(
            refs,
            html_match.candidates(store),
            board_size=_board_size(fab),
        )
        if found is not None:
            html = html_model.parse_file(found[0])
        elif refs:
            # 有位号却没找到对得上的 Html：说清楚是没找到，还是找到了但板形
            # 对不上（多半是制版文件传成了另一块板），不要假装这块板没元件
            loose = html_match.find(refs, html_match.candidates(store))
            if loose is not None:
                note = (
                    f"「{loose[0].name}」的位号对得上（{loose[1]:.0%}），"
                    "但里面的元件范围和这份板框对不上"
                    "（制版文件可能传成了另一块板），所以只画了板形"
                )
    placements = _placements_of(store, board)
    out = build(board, fab=fab, html=html, placements=placements)
    if note:
        out.note = note
    return out


def _refs_of(store, board) -> set[str]:
    """档案行里的位号（用来和 Html 里的位号比覆盖率）。"""
    refs: set[str] = set()
    for item in store.bom_board_items(board.id):
        for key in ("top", "bottom", "refs"):
            for ref in item.get(key) or []:
                if ref:
                    refs.add(str(ref).upper())
    return refs


def _board_size(fab) -> tuple[float, float] | None:
    """板框的宽高（毫米），用来核对 Html 的元件包围盒。"""
    if fab is None or fab.width <= 0 or fab.height <= 0:
        return None
    return (fab.width, fab.height)


def _placements_of(store, board) -> tuple[Placement, ...]:
    """档案带着坐标文件时，用它兜底（Html 没有坐标的板）。"""
    from . import board_files

    record = board.file(board_files.CPL)
    if not record:
        return ()
    path = board_files.cpl_of(store, board)
    if path is None:
        return ()
    try:
        from .machine import parse_placements, read_text

        data = parse_placements(read_text(path), path.name)
    except Exception:  # noqa: BLE001 - 坐标文件读坏了就当没有
        return ()
    return data.placements


__all__ = ["BoardScene", "build", "load", "gerber"]
