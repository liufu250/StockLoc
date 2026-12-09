"""制版文件（嘉立创下单的 Gerber 压缩包）→ 光板 3D 图的数据。

Gerber（RS-274X）里**只有图形**：板框、铜箔、阻焊、丝印、钻孔。位号在丝印层
是「画出来的线段」，不是文本对象，硬猜容易认错，所以这里不猜位号 —— 位号
依旧来自明确的结构化记录：BOM、坐标文件或随包的飞针元件表。Gerber X2 的
``%TO.C,<位号>%`` 属性只作提示，不由图形反推清单。

这里只做「读文件 → 归一化的几何」这一步，不含 Qt：

- ``load_fab(path)``：读 zip / 目录 / 单个 Gerber 文件，返回 ``Fabrication``；
- ``Fabrication``：板框多边形、各层走线/区域/焊盘，单位统一毫米（Gerber 是
  Y 朝上，交给画图那边再翻）。

画图在 ``ui/gerber_view.py``。
"""

from __future__ import annotations

import math
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from .fab_positions import FabPosition, parse_flying_probe

INCH = 25.4
# 一轮圆弧折成多少段：5° 一段，肉眼看不出棱角，几十条弧也画得动
ARC_STEP = math.radians(5.0)
# 单个 zip 里最多读多少成员（防止误选了个大压缩包卡住界面）
MAX_MEMBERS = 128
MAX_TEXT = 64 * 1024 * 1024
_FLYING_PROBE = "flyingprobetesting.json"

# 层归一化：铜箔、丝印、阻焊、板框
COPPER_TOP = "copper_top"
COPPER_BOTTOM = "copper_bottom"
SILK_TOP = "silk_top"
SILK_BOTTOM = "silk_bottom"
MASK_TOP = "mask_top"
MASK_BOTTOM = "mask_bottom"
OUTLINE = "outline"
DRILL = "drill"

_LAYER_NAMES = {
    COPPER_TOP: "顶层铜箔",
    COPPER_BOTTOM: "底层铜箔",
    SILK_TOP: "顶层丝印",
    SILK_BOTTOM: "底层丝印",
    MASK_TOP: "顶层阻焊",
    MASK_BOTTOM: "底层阻焊",
    OUTLINE: "板框",
    DRILL: "钻孔",
}

# 文件后缀 → 层。嘉立创下单包是 .GTL/.GBL/.GTS…，立创 EDA 导出也有这些后缀。
_EXT_LAYERS = {
    ".gtl": COPPER_TOP,
    ".cmp": COPPER_TOP,
    ".top": COPPER_TOP,
    ".cu": COPPER_TOP,
    ".gbl": COPPER_BOTTOM,
    ".sol": COPPER_BOTTOM,
    ".bot": COPPER_BOTTOM,
    ".gto": SILK_TOP,
    ".sst": SILK_TOP,
    ".smt": SILK_TOP,
    ".plc": SILK_TOP,
    ".gbo": SILK_BOTTOM,
    ".ssb": SILK_BOTTOM,
    ".smb": SILK_BOTTOM,
    ".gts": MASK_TOP,
    ".stc": MASK_TOP,
    ".smd": MASK_TOP,
    ".gbs": MASK_BOTTOM,
    ".sts": MASK_BOTTOM,
    ".gko": OUTLINE,
    ".gm1": OUTLINE,
    ".gml": OUTLINE,
    ".gm2": OUTLINE,
    ".out": OUTLINE,
    ".oln": OUTLINE,
    ".drl": DRILL,
    ".xln": DRILL,
    ".nc": DRILL,
}

# 文件名里的中文/英文关键词（立创 EDA 导出的名字带中文，后缀是 .gbr）
_NAME_LAYERS = (
    ("板框", OUTLINE),
    ("外形", OUTLINE),
    ("outline", OUTLINE),
    ("profile", OUTLINE),
    ("顶层线路", COPPER_TOP),
    ("顶层铜", COPPER_TOP),
    ("top copper", COPPER_TOP),
    ("底层线路", COPPER_BOTTOM),
    ("底层铜", COPPER_BOTTOM),
    ("bottom copper", COPPER_BOTTOM),
    ("顶层丝印", SILK_TOP),
    ("top silk", SILK_TOP),
    ("顶层字符", SILK_TOP),
    ("底层丝印", SILK_BOTTOM),
    ("bottom silk", SILK_BOTTOM),
    ("底层字符", SILK_BOTTOM),
    ("顶层阻焊", MASK_TOP),
    ("top mask", MASK_TOP),
    ("顶层开窗", MASK_TOP),
    ("底层阻焊", MASK_BOTTOM),
    ("bottom mask", MASK_BOTTOM),
    ("底层开窗", MASK_BOTTOM),
    ("钻孔", DRILL),
    ("drill", DRILL),
)


def layer_name(function: str) -> str:
    """层的中文名（界面提示用）。"""
    return _LAYER_NAMES.get(function, function)


@dataclass
class Layer:
    """一层 Gerber：走线（有宽度）、填充区域、焊盘闪光。"""

    function: str = ""
    name: str = ""
    strokes: list[tuple[list[tuple[float, float]], float]] = field(
        default_factory=list
    )
    regions: list[list[tuple[float, float]]] = field(default_factory=list)
    flashes: list[tuple[float, float, str, float, float, int, float]] = field(
        default_factory=list
    )
    operations: list[tuple[str, object, bool]] = field(default_factory=list)
    clears: int = 0
    # Gerber X2 的元件属性（``%TO.C,R8%``）出现过：说明这份导出带了位号信息
    has_refdes: bool = False

    def empty(self) -> bool:
        if self.operations:
            return not self.operations
        return not (self.strokes or self.regions or self.flashes)


@dataclass
class Fabrication:
    """一份制版文件（一个 zip 打包的多层）。单位毫米，坐标已归到原点。"""

    source: str = ""
    layers: dict[str, Layer] = field(default_factory=dict)
    outline: list[tuple[float, float]] = field(default_factory=list)
    holes: list[list[tuple[float, float]]] = field(default_factory=list)
    drills: list[tuple[float, float, float]] = field(default_factory=list)
    # 有没有出现 Gerber X2 的位号属性（嘉立创的导出基本没有，只做提示）
    has_refdes: bool = False
    width: float = 0.0
    height: float = 0.0
    # Gerber 坐标归到板框左下角时减掉的原坐标，用于和 CPL 对齐。
    origin_x: float = 0.0
    origin_y: float = 0.0
    warnings: list[str] = field(default_factory=list)
    # 飞针元件表与 CPL 一样保留 Gerber 原始坐标，不跟随光板平移。
    positions: list[FabPosition] = field(default_factory=list)

    def get(self, function: str) -> Layer | None:
        return self.layers.get(function)

    def has(self, function: str) -> bool:
        layer = self.layers.get(function)
        if function == DRILL:
            return bool(self.drills) or (layer is not None and bool(self.holes))
        return layer is not None and not layer.empty()

    def summary(self) -> str:
        """一句话：多大、有哪些层、有没有板框（板子库卡片提示用）。"""
        size = [f"{mm:.3f}".rstrip("0").rstrip(".") for mm in (self.width, self.height)]
        parts = [f"{'×'.join(size)} mm"]
        names = [
            layer_name(fn) for fn in (COPPER_TOP, SILK_TOP, MASK_TOP)
            if self.has(fn)
        ]
        if names:
            parts.append("、".join(names))
        if not self.outline:
            parts.append("没找到板框，按图形范围算外形")
        if self.has_refdes:
            parts.append("带位号属性")
        return " · ".join(parts)


# ---------------- 文件名 → 层 ----------------
def guess_layer(name: str) -> str:
    """按文件名判层：先看后缀，再看中文/英文关键词。"""
    text = str(name or "").strip().lower()
    suffix = Path(text).suffix
    if suffix in _EXT_LAYERS:
        return _EXT_LAYERS[suffix]
    for keyword, function in _NAME_LAYERS:
        if keyword in text:
            return function
    return ""


_FILE_FUNCTION = re.compile(
    r"(?:%\s*|\bG04\s+#@!\s*)TF\.FileFunction\s*,([^*%]+)\*", re.I
)


def _function_from_attr(value: str) -> str:
    """FileFunction 的字段值。L2 可以是内层，只有 Bot 才是底面。"""
    head, *fields = (item.strip().lower() for item in value.split(","))
    if head == "profile":
        return OUTLINE
    if head == "drill":
        return DRILL
    sides = {"copper": (COPPER_TOP, COPPER_BOTTOM), "legend": (SILK_TOP, SILK_BOTTOM),
             "soldermask": (MASK_TOP, MASK_BOTTOM)}.get(head)
    if sides is None or "inr" in fields or "inner" in fields:
        return ""
    if "bot" in fields or "bottom" in fields:
        return sides[1]
    if "top" in fields or (head == "copper" and "l1" in fields):
        return sides[0]
    return ""


# ---------------- Gerber 解析 ----------------
_NUM_RE = re.compile(r"[XYIJ]-?\d+")


class _Aperture:
    """一个光圈定义：形状 + 尺寸。"""

    __slots__ = ("shape", "w", "h", "sides", "rotation")

    def __init__(
        self,
        shape: str,
        w: float,
        h: float = 0.0,
        sides: int = 0,
        rotation: float = 0.0,
    ):
        self.shape = shape
        self.w = w
        self.h = h or w
        self.sides = sides
        self.rotation = rotation


def _macro_parts(commands, modifiers, unit):
    """将样板用到的实心 AM 图元编译成局部毫米几何；不支持的宏整枚跳过。"""
    def value(word):
        var = re.fullmatch(r"(0-)?\$([1-9]\d*)", word.strip())
        if var:
            number = modifiers[int(var[2]) - 1]
            return -number if var[1] else number
        return float(word)

    def point(x, y, degrees):
        angle = math.radians(degrees)
        c, s = math.cos(angle), math.sin(angle)
        return (x * c - y * s) * unit, (x * s + y * c) * unit

    parts = []
    try:
        for command in commands:
            kind, exposure, *args = map(value, command.split(","))
            if exposure != 1:  # 宏内透明不等于擦除整层，不能当作 LPC 来画
                return []
            if kind == 1 and len(args) in (3, 4):  # 圆
                d, x, y, *rotation = args
                centre = point(x, y, rotation[0] if rotation else 0)
                flash = (*centre, "circle", d * unit, d * unit, 0, 0)
            elif kind == 21:  # 中心矩形
                w, h, x, y, rotation = args
                flash = (*point(x, y, rotation), "rect", w * unit, h * unit, 0, rotation)
            elif kind == 20:  # 矢量线为平头矩形，旋转中心是宏原点
                width, x1, y1, x2, y2, rotation = args
                centre = point((x1 + x2) / 2, (y1 + y2) / 2, rotation)
                dx, dy = x2 - x1, y2 - y1
                angle = math.degrees(math.atan2(dy, dx)) + rotation
                flash = (*centre, "rect", math.hypot(dx, dy) * unit, width * unit, 0, angle)
            elif kind == 4:  # 封闭轮廓，最后一对坐标重复起点
                count, *coords, rotation = args
                if count < 3 or len(coords) != 2 * (count + 1) or coords[:2] != coords[-2:]:
                    return []
                points = [point(x, y, rotation) for x, y in zip(coords[:-2:2], coords[1:-2:2])]
                parts.append(("region", points))
                continue
            else:
                return []
            parts.append(("flash", flash))
    except (ValueError, IndexError):  # 不解释任意 AM 表达式，也不留下半枚焊盘
        return []
    return parts


class _GerberParser:
    """RS-274X 的一个够用子集：线性/圆弧、区域填充、焊盘闪光、光圈。"""

    def __init__(self, layer: Layer) -> None:
        self.layer = layer
        self.x = 0.0
        self.y = 0.0
        self.scale = 1e-6  # 毫米
        self.unit = 1.0  # 毫米倍率
        self.interp = 1  # 1 直线、2 顺时针、3 逆时针
        self.apertures: dict[int, _Aperture] = {}
        self.macros: dict[str, list[str]] = {}
        self.macro_parts: dict[int, list] = {}
        self.aperture = 0
        self.region_mode = False
        self.contour: list[tuple[float, float]] = []
        self.contours: list[list[tuple[float, float]]] = []
        self.clear = False
        self.has_refdes = False

    # -- 参数命令（%...%） --
    def param(self, body: str) -> None:
        words = [word.strip() for word in body.split("*") if word.strip()]
        if not words:
            return
        if words[0][:2].upper() == "AM":
            self.macros[words[0][2:]] = words[1:]
            return
        for text in words:
            code = text[:2].upper()
            if code == "FS":
                match = re.search(r"X(\d)(\d)", text)
                if match:
                    self.scale = 10.0 ** (-int(match.group(2)))
            elif code == "MO":
                self.unit = INCH if "IN" in text.upper() else 1.0
            elif code == "AD":
                self._aperture_def(text[2:])
            elif code == "LP":
                self.clear = "C" in text[2:3].upper()
            elif code == "TO" and ".C," in text.upper():
                self.has_refdes = True

    def _aperture_def(self, body: str) -> None:
        match = re.fullmatch(r"D(\d+)([A-Za-z_.$][\w.$-]*)(?:,([\d.+Xx-]+))?", body)
        if not match:
            return
        number = int(match.group(1))
        name = match.group(2)
        try:
            values = list(map(float, re.split("[Xx]", match[3]))) if match[3] else []
        except ValueError:
            return
        if name in self.macros:
            self.macro_parts[number] = _macro_parts(self.macros[name], values, self.unit)
            return
        shape = name.upper()
        if not values:
            return
        scale = self.unit
        dia = values[0] * scale
        if shape == "C":
            self.apertures[number] = _Aperture("circle", dia)
        elif shape == "R":
            high = values[1] * scale if len(values) > 1 else dia
            rotation = values[2] if len(values) > 2 else 0.0
            self.apertures[number] = _Aperture("rect", dia, high, rotation=rotation)
        elif shape == "O":
            high = values[1] * scale if len(values) > 1 else dia
            rotation = values[2] if len(values) > 2 else 0.0
            self.apertures[number] = _Aperture(
                "obround", dia, high, rotation=rotation
            )
        elif shape == "P":
            sides = int(values[1]) if len(values) > 1 else 3
            rotation = values[2] if len(values) > 2 else 0.0
            self.apertures[number] = _Aperture(
                "polygon", dia, dia, max(sides, 3), rotation
            )

    # -- 坐标 --
    def _value(self, text: str, axis: str) -> float | None:
        match = re.search(rf"{axis}(-?\d+)", text)
        if not match:
            return None
        return int(match.group(1)) * self.scale * self.unit

    # -- 图画命令（以 * 结尾） --
    def command(self, text: str) -> None:
        text = text.strip()
        if not text:
            return
        upper = text.upper()
        if upper.startswith("G04"):
            return
        if upper.startswith("G36"):
            self.region_mode = True
            self.contours = []
            self.contour = []
            return
        if upper.startswith("G37"):
            self.region_mode = False
            self._close_contour()
            for contour in self.contours:
                if len(contour) >= 3:
                    self._add_region(contour)
            self.contours = []
            self.contour = []
            return
        for code, mode in (("G01", 1), ("G02", 2), ("G03", 3)):
            if upper.startswith(code):
                self.interp = mode
                text = text[len(code):].strip()
                upper = text.upper()
                break
        if not upper or upper in ("G74", "G75", "G54", "G55"):
            return
        # 结尾的 Dnn：1/2/3 是动作（画线/移动/闪光），其余是选光圈
        match = re.search(r"D(\d+)$", upper)
        code = 1
        if match is not None:
            number = int(match.group(1))
            text = text[: match.start()].strip()
            upper = text.upper()
            if number in (1, 2, 3):
                code = number
            else:
                self.aperture = number
                return
        if not _NUM_RE.search(upper):
            return
        nx = self._value(upper, "X")
        ny = self._value(upper, "Y")
        target_x = self.x if nx is None else nx
        target_y = self.y if ny is None else ny
        if code == 2:
            self._move(target_x, target_y)
        elif code == 1:
            self._draw(upper, target_x, target_y)
        else:
            self._flash(target_x, target_y)
            self.x, self.y = target_x, target_y

    def _move(self, x: float, y: float) -> None:
        if self.region_mode and self.contour:
            self._close_contour()
        self.x, self.y = x, y

    def _close_contour(self) -> None:
        if len(self.contour) >= 3:
            self.contours.append(self.contour)
        self.contour = [(self.x, self.y)] if self.region_mode else []

    def _draw(self, text: str, x: float, y: float) -> None:
        points = self._arc_points(text, x, y)
        if self.region_mode:
            if not self.contour:
                self.contour = [(self.x, self.y)]
            self.contour.extend(points[1:])
        else:
            self._add_stroke(points)
        self.x, self.y = x, y

    def _arc_points(self, text: str, x: float, y: float) -> list[tuple[float, float]]:
        """直线原样返回；圆弧按 ``ARC_STEP`` 折成折线。"""
        start = (self.x, self.y)
        if self.interp == 1:
            return [start, (x, y)]
        ci = self._value(text.upper(), "I")
        cj = self._value(text.upper(), "J")
        cx = self.x + (ci or 0.0)
        cy = self.y + (cj or 0.0)
        radius = math.hypot(start[0] - cx, start[1] - cy)
        if radius < 1e-9:
            return [start, (x, y)]
        a0 = math.atan2(start[1] - cy, start[0] - cx)
        a1 = math.atan2(y - cy, x - cx)
        if self.interp == 2:  # 顺时针
            while a1 >= a0:
                a1 -= 2 * math.pi
        else:  # 逆时针
            while a1 <= a0:
                a1 += 2 * math.pi
        steps = max(int(abs(a1 - a0) / ARC_STEP), 1)
        out = [start]
        for index in range(1, steps + 1):
            angle = a0 + (a1 - a0) * index / steps
            out.append((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
        out[-1] = (x, y)
        return out

    def _add_stroke(self, points: list[tuple[float, float]]) -> None:
        aperture = self.apertures.get(self.aperture)
        width = aperture.w if aperture is not None else 0.15
        feature = (points, width)
        self.layer.operations.append(("stroke", feature, self.clear))
        if self.clear:
            self.layer.clears += 1
            return
        if len(points) < 2:
            points = [points[0], points[0]]
        self.layer.strokes.append(feature)

    def _add_region(self, contour: list[tuple[float, float]]) -> None:
        points = _simplify(contour)
        if len(points) < 3:
            return
        self.layer.operations.append(("region", points, self.clear))
        if self.clear:
            self.layer.clears += 1
            return
        self.layer.regions.append(points)

    def _flash(self, x: float, y: float) -> None:
        if self.aperture in self.macro_parts:
            for kind, feature in self.macro_parts[self.aperture]:
                if kind == "region":
                    self._add_region([(x + dx, y + dy) for dx, dy in feature])
                else:
                    dx, dy, *shape = feature
                    self._add_flash((x + dx, y + dy, *shape))
            return
        aperture = self.apertures.get(self.aperture)
        if aperture is None:
            if self.clear:
                self.layer.clears += 1
            return
        self._add_flash((
            x,
            y,
            aperture.shape,
            aperture.w,
            aperture.h,
            aperture.sides,
            aperture.rotation,
        ))

    def _add_flash(self, feature) -> None:
        self.layer.operations.append(("flash", feature, self.clear))
        if self.clear:
            self.layer.clears += 1
            return
        self.layer.flashes.append(feature)


def parse_gerber(text: str, function: str = "", name: str = "") -> Layer:
    """解析一层 Gerber 文本。看不懂的行跳过，不抛异常。"""
    layer = Layer(function=function, name=name)
    parser = _GerberParser(layer)
    for index, block in enumerate(text.split("%")):
        if index % 2:
            parser.param(block)  # AM 的多个 * 图元同属一个 %...% 定义
        else:
            for command in block.split("*"):
                parser.command(command)
    if parser.has_refdes:
        layer.has_refdes = True
    return layer


# ---------------- Excellon 钻孔 ----------------
def parse_excellon(text: str) -> tuple[list[tuple[float, float, float]], bool]:
    """返回圆孔的毫米孔位/孔径以及原文件是否英制；铣槽见 Fabrication.holes。"""
    holes, _, inch = _parse_excellon(text)
    return holes, inch


def _parse_excellon(text: str):
    tools: dict[int, float] = {}
    holes: list[tuple[float, float, float]] = []
    slots: list[list[tuple[float, float]]] = []
    current = (0.0, 0.0)
    unit = 1.0
    inch = False
    tool = 0
    in_header = False
    digits = 3
    integer_digits = 3
    trailing_zero_suppression = False

    def point(words, previous):
        nx, ny = (_drill_value(words, axis, unit, digits, integer_digits,
                               trailing_zero_suppression) for axis in "XY")
        if nx is None and ny is None:
            return None
        return (previous[0] if nx is None else nx, previous[1] if ny is None else ny)

    for raw in text.splitlines():
        line = raw.partition(";")[0].strip()
        if not line:
            continue
        upper = line.upper()
        if upper.startswith("M48"):
            in_header = True
            continue
        if upper in ("%", "M95"):
            in_header = False
            continue
        if upper.startswith("METRIC"):
            unit, inch = 1.0, False
            fixed = re.search(r"(\d+):(\d+)", upper)
            decimal = re.search(r"(\d+)\.(\d+)", upper)
            integer_digits, digits = (
                (int(fixed.group(1)), int(fixed.group(2)))
                if fixed
                else (len(decimal.group(1)), len(decimal.group(2)))
                if decimal
                else (3, 3)
            )
            trailing_zero_suppression = bool(re.search(r"(?:^|,)TZ(?:,|$)", upper))
            continue
        if upper.startswith("INCH"):
            unit, inch = INCH, True
            fixed = re.search(r"(\d+):(\d+)", upper)
            decimal = re.search(r"(\d+)\.(\d+)", upper)
            integer_digits, digits = (
                (int(fixed.group(1)), int(fixed.group(2)))
                if fixed
                else (len(decimal.group(1)), len(decimal.group(2)))
                if decimal
                else (2, 4)
            )
            trailing_zero_suppression = bool(re.search(r"(?:^|,)TZ(?:,|$)", upper))
            continue
        if upper.startswith("T") and "C" in upper and in_header:
            match = re.match(r"T(\d+).*?C([-0-9.]+)", upper)
            if match:
                tools[int(match.group(1))] = float(match.group(2)) * unit
            continue
        match = re.match(r"^T(\d+)$", upper)
        if match:
            tool = int(match.group(1))
            continue
        if upper.startswith(("X", "Y", "G85")):
            before, cycle, after = upper.partition("G85")
            start = point(before, current)
            diameter = tools.get(tool, 0.3 * unit)
            if cycle:
                start = start or current
                end = point(after, start)
                if end is None:
                    continue
                current = end
                if start != end:
                    slots.append(_slot_outline(start, end, diameter))
                else:
                    holes.append((*end, diameter))
                continue
            if start is not None:
                current = start
                holes.append((*start, diameter))
    return holes, slots, inch


def _slot_outline(start, end, diameter):
    """圆刀从 start 走到 end 的外边界；与板框一样，由绘图端闭合。"""
    angle = math.atan2(end[1] - start[1], end[0] - start[0])
    radius = diameter / 2
    points = []
    for (x, y), a in ((end, angle - math.pi / 2), (start, angle + math.pi / 2)):
        b = a + math.pi
        # 两个切点之间按全局 5° 刻度采样，斜槽也保留 0/90/180/270° 极值。
        steps = range(math.floor(a / ARC_STEP) + 1, math.ceil(b / ARC_STEP))
        for t in (a, *(i * ARC_STEP for i in steps), b):
            points.append((x + radius * math.cos(t), y + radius * math.sin(t)))
    return _simplify(points)


def _drill_value(
    text: str,
    axis: str,
    unit: float,
    digits: int,
    integer_digits: int,
    trailing_zero_suppression: bool,
) -> float | None:
    match = re.search(rf"{axis}([+-]?(?:\d+(?:\.\d*)?|\.\d+))", text)
    if not match:
        return None
    raw = match.group(1)
    if "." in raw:
        return float(raw) * unit
    try:
        value = int(raw)
    except ValueError:
        return None
    if trailing_zero_suppression:
        value *= 10 ** max(integer_digits + digits - len(raw.lstrip("+-")), 0)
    return value / 10**digits * unit


# ---------------- 读文件 ----------------
def _decode(data: bytes) -> str:
    for encoding in ("utf-8", "gb18030", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return ""


def _members(path: Path) -> list[tuple[str, bytes]]:
    """列出要解析的成员：zip 里解压，目录里遍历，单文件就一个。"""
    out: list[tuple[str, bytes]] = []
    if path.is_dir():
        for child in sorted(path.iterdir()):
            if child.is_file() and child.stat().st_size <= MAX_TEXT:
                out.append((child.name, child.read_bytes()))
            if len(out) >= MAX_MEMBERS:
                break
        return out
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            for info in archive.infolist():
                if info.is_dir() or info.file_size > MAX_TEXT:
                    continue
                base = Path(info.filename).name
                if base.startswith(".") or "__MACOSX" in info.filename:
                    continue
                suffix = Path(base).suffix.lower()
                if base.lower() == _FLYING_PROBE or suffix in (".gbr", ".txt"):
                    out.append((base, archive.read(info)))
                elif suffix in _EXT_LAYERS:
                    out.append((base, archive.read(info)))
                if len(out) >= MAX_MEMBERS:
                    break
        return out
    out.append((path.name, path.read_bytes()[:MAX_TEXT]))
    return out


def load_fab(path) -> Fabrication:
    """读一份制版文件：zip 压缩包、解压后的目录、或单个 Gerber/钻孔文件。"""
    target = Path(str(path))
    fab = Fabrication(source=target.name)
    if not target.exists():
        fab.warnings.append(f"找不到文件：{target.name}")
        return fab
    members = _members(target)
    if not members:
        fab.warnings.append(f"{target.name} 里没找到 Gerber 文件")
        return fab
    for name, data in members:
        lower = name.lower()
        if lower == _FLYING_PROBE:
            fab.positions.extend(parse_flying_probe(data))
            continue
        text = _decode(data)
        if not text:
            continue
        is_drill = lower.endswith((".drl", ".xln", ".nc")) or lower.endswith(".txt")
        if is_drill and _looks_like_drill(text):
            holes, slots, _ = _parse_excellon(text)
            if holes or slots:
                fab.drills.extend(holes)
                fab.holes.extend(slots)
                fab.layers.setdefault(
                    DRILL, Layer(function=DRILL, name=name)
                )
            continue
        attr = _FILE_FUNCTION.search(text)
        function = _function_from_attr(attr[1]) if attr else guess_layer(name)
        if not function:
            continue
        layer = parse_gerber(text, function=function, name=name)
        if layer.empty():
            continue
        if function == DRILL:
            continue
        existing = fab.layers.get(function)
        if existing is not None:
            _merge(existing, layer)
        else:
            fab.layers[function] = layer
    # 嘉立创的 Via 分表可能是 PTH 总表的子集，同一实体孔只挖一次。
    fab.drills = list(dict.fromkeys(fab.drills))
    _finish(fab)
    return fab


def _looks_like_drill(text: str) -> bool:
    head = text[:800].upper()
    return "M48" in head or ("T1C" in head and "X" in head)


def _merge(into: Layer, other: Layer) -> None:
    into.operations.extend(other.operations)
    into.strokes.extend(other.strokes)
    into.regions.extend(other.regions)
    into.flashes.extend(other.flashes)
    into.clears += other.clears


def _finish(fab: Fabrication) -> None:
    """定外形、量尺寸、把坐标平移到原点。"""
    outline = fab.layers.get(OUTLINE)
    picked, holes = _largest_contour(outline) if outline is not None else ([], [])
    if picked:
        fab.outline = picked
        fab.holes.extend(holes)
    if outline is not None:
        extra = stray_loops(outline)
        if extra:
            fab.warnings.append(
                f"板框里有 {extra} 块不相连的外形（拼板？），只画了最大那一块"
            )
    fab.has_refdes = any(layer.has_refdes for layer in fab.layers.values())
    bbox = None
    if fab.outline:
        bbox = _outline_bbox(fab.outline)
    if bbox is None:
        bbox = _bbox(fab)
    if bbox is None:
        fab.width = fab.height = 0.0
        return
    min_x, min_y, max_x, max_y = bbox
    fab.origin_x = min_x
    fab.origin_y = min_y
    fab.width = max(max_x - min_x, 0.0)
    fab.height = max(max_y - min_y, 0.0)
    fab.layers = {fn: _shift(layer, min_x, min_y) for fn, layer in fab.layers.items()}
    fab.outline = [(x - min_x, y - min_y) for x, y in fab.outline]
    fab.holes = [
        [(x - min_x, y - min_y) for x, y in hole] for hole in fab.holes
    ]
    fab.drills = [(x - min_x, y - min_y, d) for x, y, d in fab.drills]


def _bbox(fab: Fabrication) -> tuple[float, float, float, float] | None:
    xs: list[float] = []
    ys: list[float] = []
    for layer in fab.layers.values():
        for points, width in layer.strokes:
            radius = width / 2
            for x, y in points:
                xs.extend((x - radius, x + radius))
                ys.extend((y - radius, y + radius))
        for points in layer.regions:
            for x, y in points:
                xs.append(x)
                ys.append(y)
        for x, y, shape, w, h, sides, rotation in layer.flashes:
            if shape == "polygon" and sides >= 3:
                radius = w / 2
                dx = dy = radius
            else:
                angle = math.radians(rotation)
                dx = (abs(w * math.cos(angle)) + abs(h * math.sin(angle))) / 2
                dy = (abs(w * math.sin(angle)) + abs(h * math.cos(angle))) / 2
            xs.extend((x - dx, x + dx))
            ys.extend((y - dy, y + dy))
    for hole in fab.holes:
        for x, y in hole:
            xs.append(x)
            ys.append(y)
    for x, y, dia in fab.drills:
        xs.extend((x - dia / 2, x + dia / 2))
        ys.extend((y - dia / 2, y + dia / 2))
    if not xs or not ys:
        return None
    return min(xs), min(ys), max(xs), max(ys)


def _outline_bbox(
    points: list[tuple[float, float]],
) -> tuple[float, float, float, float]:
    xs = [x for x, _y in points]
    ys = [y for _x, y in points]
    return min(xs), min(ys), max(xs), max(ys)


def _largest_contour(
    layer: Layer,
) -> tuple[list[tuple[float, float]], list[list[tuple[float, float]]]]:
    """板框层里挑出外形多边形，顺便把里面的挖空（板孔）也找出来。

    嘉立创下单包里的板框经常是**一段一段的线**（每段一个 ``D02`` + ``D01``），
    不是一条闭合的多段线，更不是填充区域；只挑「最长的那条多段线」会挑到
    圆角上的一小段弧，整块板就只剩一条斜条。所以先把线段按端点接成闭环，
    再按面积挑最大的那个当外形。
    """
    loops = _outline_loops(layer)
    if not loops:
        return [], []
    areas = [abs(_area(points)) for points in loops]
    biggest = max(range(len(loops)), key=lambda index: areas[index])
    outline = loops[biggest]
    holes = [
        points
        for index, points in enumerate(loops)
        if index != biggest and _inside(outline, points)
    ]
    return outline, holes


def stray_loops(layer: Layer) -> int:
    """板框层里「既不是外形、也不在外形里面」的闭环个数（拼板常见）。"""
    loops = _outline_loops(layer)
    if len(loops) <= 1:
        return 0
    areas = [abs(_area(points)) for points in loops]
    biggest = max(range(len(loops)), key=lambda index: areas[index])
    outline = loops[biggest]
    return len(
        [
            index
            for index, points in enumerate(loops)
            if index != biggest and not _inside(outline, points)
        ]
    )


def _outline_loops(layer: Layer) -> list[list[tuple[float, float]]]:
    """把板框层里的线段接成闭环；填充区域本身就是一个环，直接收下。

    嘉立创下单包里的板框是一段段独立的线（圆角处还是圆弧），而且**顺序是乱的**
    —— 按「谁接谁的尾巴」贪心接只能接出几段，接不到一起。所以这里按端点建图，
    从每条边两边各走一遍，走回起点就是一块闭合的外形。
    """
    loops: list[list[tuple[float, float]]] = [
        _simplify(region) for region in layer.regions if len(region) >= 3
    ]
    loops.extend(_walk_loops(layer.strokes))
    return [
        points
        for points in loops
        if len(points) >= 3 and abs(_area(points)) > 1e-6
    ]


# 端点接线的容差（毫米）。1 µm：既能把 1e-5 mm 精度的端点认成同一个点，
# 又不会把两颗焊盘的边误接在一起。
_JOIN_TOL = 2e-3


def _node_key(point: tuple[float, float]) -> tuple[int, int]:
    return (round(point[0] / _JOIN_TOL), round(point[1] / _JOIN_TOL))


def _walk_loops(
    strokes,
) -> list[list[tuple[float, float]]]:
    """按端点把线段接成闭环（每条边两边各走一遍，走回起点才算闭环）。"""
    ends: dict[tuple[int, int], list[tuple[int, bool]]] = {}
    for index, (points, _width) in enumerate(strokes):
        if len(points) < 2:
            continue
        ends.setdefault(_node_key(points[0]), []).append((index, False))
        ends.setdefault(_node_key(points[-1]), []).append((index, True))
    used: set[int] = set()
    loops: list[list[tuple[float, float]]] = []
    for index, (points, _width) in enumerate(strokes):
        if index in used or len(points) < 2:
            continue
        start = points[0]
        chain = list(points)
        used.add(index)
        current = points[-1]
        while True:
            if _near(current, start):
                break
            step = _next_edge(ends, used, current)
            if step is None:
                chain = []  # 断开的线：不是板框
                break
            index2, reverse = step
            used.add(index2)
            points2 = strokes[index2][0]
            piece = list(reversed(points2)) if reverse else list(points2)
            chain.extend(piece[1:])
            current = chain[-1]
        if chain:
            loops.append(_simplify(chain))
    return loops


def _next_edge(ends, used: set[int], point: tuple[float, float]):
    """从 ``point`` 出发、还没用过的下一条边（哪个都行，板框不该分叉）。"""
    for index, reverse in ends.get(_node_key(point), ()):
        if index in used:
            continue
        return (index, reverse)
    return None


def _near(left: tuple[float, float], right: tuple[float, float]) -> bool:
    return (
        abs(left[0] - right[0]) <= _JOIN_TOL and abs(left[1] - right[1]) <= _JOIN_TOL
    )


def _inside(
    outline: list[tuple[float, float]], points: list[tuple[float, float]]
) -> bool:
    """环里的点是不是都在外形里面（板孔就是这样）。"""
    centre = (
        sum(x for x, _y in points) / len(points),
        sum(y for _x, y in points) / len(points),
    )
    return _point_in(outline, centre)


def _point_in(polygon: list[tuple[float, float]], point: tuple[float, float]) -> bool:
    """射线法：点在外形多边形里面吗。"""
    x, y = point
    inside = False
    count = len(polygon)
    j = count - 1
    for i in range(count):
        xi, yi = polygon[i]
        xj, yj = polygon[j]
        if (yi > y) != (yj > y):
            cross = (xj - xi) * (y - yi) / (yj - yi) + xi
            if x < cross:
                inside = not inside
        j = i
    return inside


def _simplify(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """去掉重复点，闭合路径的收尾点也去掉（画的时候自己闭合）。"""
    out: list[tuple[float, float]] = []
    for point in points:
        if not out:
            out.append(point)
            continue
        last = out[-1]
        if abs(point[0] - last[0]) > 1e-6 or abs(point[1] - last[1]) > 1e-6:
            out.append(point)
    if len(out) > 3 and out[0] == out[-1]:
        out.pop()
    return out


def _area(points: list[tuple[float, float]]) -> float:
    total = 0.0
    for index, (x, y) in enumerate(points):
        nx, ny = points[(index + 1) % len(points)]
        total += x * ny - nx * y
    return total / 2.0


def _shift(layer: Layer, dx: float, dy: float) -> Layer:
    moved = Layer(function=layer.function, name=layer.name, clears=layer.clears)
    moved.has_refdes = layer.has_refdes
    for kind, feature, clear in layer.operations:
        if kind == "stroke":
            points, width = feature
            shifted = ([(x - dx, y - dy) for x, y in points], width)
        elif kind == "region":
            shifted = [(x - dx, y - dy) for x, y in feature]
        else:
            x, y, shape, w, h, sides, rotation = feature
            shifted = (x - dx, y - dy, shape, w, h, sides, rotation)
        moved.operations.append((kind, shifted, clear))
    moved.strokes = [
        ([(x - dx, y - dy) for x, y in points], width)
        for points, width in layer.strokes
    ]
    moved.regions = [
        [(x - dx, y - dy) for x, y in points] for points in layer.regions
    ]
    moved.flashes = [
        (x - dx, y - dy, shape, w, h, sides, rotation)
        for x, y, shape, w, h, sides, rotation in layer.flashes
    ]
    return moved
