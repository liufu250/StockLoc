"""标签预览与打印。"""

from __future__ import annotations

import json
import re

from PySide6.QtCore import QMarginsF, QRectF, QSettings, QSizeF, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QPageLayout,
    QPageSize,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtPrintSupport import QPrinter, QPrinterInfo
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..bom import display_pn as format_pn
from ..printing import printer_online
from ..store import Slot, spec_lines

BLACK = QColor("#000000")

LABEL_TEMPLATE_CHOICES = (
    ("pn_spec", "大号料号 + 规格"),
    ("pn_lcsc", "大号料号 + 立创编号"),
    ("full", "完整信息"),
)
DEFAULT_LABEL_TEMPLATE = "pn_spec"
DEFAULT_PAPER_PROFILE = {
    "name": "20×10 mm",
    "width_mm": 20.0,
    "height_mm": 10.0,
    "gap_mm": 2.0,
    "builtin": True,
}


def label_template_key(value: object) -> str:
    key = str(value or "")
    return key if key in dict(LABEL_TEMPLATE_CHOICES) else DEFAULT_LABEL_TEMPLATE


def load_paper_profiles(settings: QSettings) -> list[dict]:
    """读入命名纸型；保留一个不能删除的 20×10 mm 常用规格。"""
    default = dict(DEFAULT_PAPER_PROFILE)
    default["saved"] = True
    try:
        saved = json.loads(str(settings.value("paper_profiles", "") or ""))
    except (TypeError, ValueError):
        saved = []

    profiles = [default]
    if not isinstance(saved, list):
        return profiles
    for item in saved:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        try:
            width = float(item["width_mm"])
            height = float(item["height_mm"])
            gap = float(item.get("gap_mm", 2.0))
        except (KeyError, TypeError, ValueError):
            continue
        if not name or not (5 <= width <= 80 and 5 <= height <= 80 and 0 <= gap <= 5):
            continue
        profile = {
            "name": name,
            "width_mm": width,
            "height_mm": height,
            "gap_mm": gap,
            "builtin": (
                name == default["name"]
                and width == 20
                and height == 10
                and gap == default["gap_mm"]
            ),
            "saved": True,
        }
        if profile["builtin"]:
            profiles[0] = profile
        elif not any(p["name"].casefold() == name.casefold() for p in profiles):
            profiles.append(profile)
    return profiles


def save_paper_profiles(settings: QSettings, profiles: list[dict]) -> None:
    settings.setValue("paper_profiles", json.dumps(profiles, ensure_ascii=False))
    settings.sync()

IC_PREFIX = re.compile(r"^IC-", re.IGNORECASE)


def display_pn(pn: str) -> str:
    """标签上的料号：芯片去掉 IC- 前缀，电阻的 R 单位显示成 Ω。"""
    return format_pn(IC_PREFIX.sub("", pn.strip()))


# 嘉立创（立创商城）常见分类 -> 标签右下角短角标
JLC_TAGS = {
    "电阻": "贴片电阻",
    "插件电阻": "电阻",
    "热敏电阻": "NTC",
    "PTC热敏电阻": "PTC",
    "光敏电阻": "光敏",
    "压敏电阻": "MOV",
    "电位器": "POT",
    "电容": "MLCC",
    "铝电解电容": "ECAP",
    "钽电容": "TANT",
    "薄膜电容": "FILM",
    "电感": "IND",
    "磁珠": "BEAD",
    "变压器": "XFMR",
    "晶振": "XTAL",
    "滤波器": "FILTER",
    "二极管": "DIO",
    "肖特基二极管": "肖特基",
    "快恢复二极管": "FRD",
    "稳压二极管": "ZENER",
    "TVS": "TVS",
    "整流桥": "BRIDGE",
    "红外二极管": "红外",
    "光电器件": "LED",
    "三极管": "BJT",
    "MOS": "MOS",
    "IGBT": "IGBT",
    "可控硅": "SCR",
    "光耦": "OPTO",
    "隔离器件": "ISO",
    "单片机": "MCU",
    "集成电路": "IC",
    "DC-DC": "DCDC",
    "LDO": "LDO",
    "运放": "OPAMP",
    "比较器": "COMP",
    "ADC/DAC": "ADC",
    "电压基准": "VREF",
    "存储器": "MEM",
    "逻辑芯片": "LOGIC",
    "接口芯片": "INTF",
    "驱动芯片": "DRV",
    "射频芯片": "RF",
    "触摸芯片": "TOUCH",
    "连接器": "CONN",
    "开关": "SW",
    "继电器": "RELAY",
    "保险丝": "FUSE",
    "自恢复保险丝": "PTC",
    "传感器": "SENSOR",
    "电池": "BAT",
    "蜂鸣器": "BUZZER",
    "麦克风": "MIC",
    "扬声器": "SPK",
    "电机": "MOTOR",
    "天线": "ANT",
    "线材": "CABLE",
    "结构件": "MECH",
    "模块": "MODULE",
}

# 越靠前越具体；先匹配细分类型，再落到“二极管 / 电容 / 芯片”等大类。
CATEGORY_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("单片机", ("MCU", "单片机", "STM32", "ESP32", "GD32", "RP2040", "ATMEGA", "PIC16", "PIC18")),
    ("LDO", ("LDO", "低压差", "线性稳压")),
    (
        "DC-DC",
        (
            "DCDC", "DC-DC", "DC/DC", "BUCK", "BOOST", "开关电源",
            "降压电源", "升压电源", "降压芯片", "升压芯片",
            "降压模块", "升压模块", "降压转换", "升压转换",
        ),
    ),
    ("运放", ("运放", "运算放大", "OPAMP", "OP-AMP", "电流检测放大", "仪表放大")),
    ("比较器", ("比较器", "COMPARATOR")),
    ("ADC/DAC", ("ADC", "DAC", "模数转换", "数模转换", "数据转换")),
    ("电压基准", ("电压基准", "基准电压", "VREF")),
    ("存储器", ("存储器", "存储芯片", "存储", "EEPROM", "FLASH", "SRAM", "DRAM", "NAND")),
    ("逻辑芯片", ("逻辑芯片", "逻辑电路", "逻辑", "门电路", "74HC", "74LS", "74AHC", "CD40")),
    (
        "接口芯片",
        (
            "接口芯片", "转串口", "收发器", "电平转换", "RS485", "RS232",
            "RS422", "CAN收发", "CAN控制", "USB转", "I2C", "SPI", "UART",
        ),
    ),
    ("驱动芯片", ("驱动芯片", "驱动器", "栅极驱动", "电机驱动", "LED驱动", "MOS驱动")),
    (
        "射频芯片",
        ("射频", "无线", "蓝牙", "WIFI", "LORA", "ZIGBEE", "GPS", "GNSS", "4G", "5G", "NFC"),
    ),
    ("光耦", ("光耦", "OPTOCOUPLER")),
    ("隔离器件", ("隔离器", "数字隔离", "隔离式")),
    ("自恢复保险丝", ("自恢复", "PPTC")),
    ("PTC热敏电阻", ("PTC",)),
    ("热敏电阻", ("热敏", "NTC")),
    ("压敏电阻", ("压敏", "MOV")),
    ("电位器", ("电位器", "可调电阻")),
    ("插件电阻", ("插件电阻", "直插电阻", "色环电阻")),
    ("光敏电阻", ("光敏电阻",)),
    ("电阻", ("电阻", "RESISTOR")),
    ("铝电解电容", ("铝电解", "电解电容", "ECAP")),
    ("钽电容", ("钽电容", "TANT")),
    ("薄膜电容", ("薄膜", "FILM")),
    ("电容", ("MLCC", "陶瓷电容", "贴片电容", "电容", "CAPACITOR")),
    ("磁珠", ("磁珠", "FERRITE", "BEAD")),
    ("电感", ("电感", "线圈")),
    ("变压器", ("变压器", "TRANSFORMER", "XFMR")),
    ("晶振", ("晶振", "晶体", "XTAL", "OSC")),
    ("滤波器", ("滤波器", "FILTER")),
    ("保险丝", ("保险丝", "FUSE")),
    ("肖特基二极管", ("肖特基", "SCHOTTKY", "SBD")),
    ("快恢复二极管", ("快恢复", "FRD")),
    ("稳压二极管", ("稳压二极管", "齐纳", "ZENER")),
    ("TVS", ("TVS", "瞬态抑制", "ESD")),
    ("整流桥", ("整流桥", "桥堆", "BRIDGE")),
    ("光电器件", ("LED", "发光", "光电器件")),
    ("二极管", ("二极管",)),
    ("MOS", ("MOS", "MOSFET", "场效应")),
    ("IGBT", ("IGBT",)),
    ("可控硅", ("可控硅", "TRIAC")),
    ("三极管", ("三极管", "BJT")),
    ("触摸芯片", ("触摸芯片", "触摸IC", "触摸按键芯片")),
    ("集成电路", ("芯片", "集成电路")),
    (
        "连接器",
        (
            "连接器", "排针", "排母", "母座", "插座", "端子", "USB", "TYPE-C",
            "CONNECTOR", "CONN", "HEADER", "SOCKET", "FPC", "HDMI",
        ),
    ),
    ("开关", ("开关", "SWITCH", "按钮", "按键")),
    ("继电器", ("继电器", "RELAY")),
    (
        "传感器",
        (
            "传感器", "温度", "湿度", "压力", "霍尔", "电流传感", "电压传感",
            "加速度", "陀螺仪", "光敏", "触摸", "气体",
        ),
    ),
    ("蜂鸣器", ("蜂鸣器", "BUZZER")),
    ("麦克风", ("麦克风", "咪头")),
    ("扬声器", ("扬声器", "喇叭", "SPEAKER")),
    ("电机", ("电机", "马达", "风扇", "MOTOR")),
    ("天线", ("天线", "ANTENNA")),
    ("电池", ("电池", "BATTERY", "BAT")),
    ("模块", ("模块", "MODULE", "开发板")),
    ("线材", ("数据线", "导线", "线材", "CABLE")),
    (
        "结构件",
        (
            "结构件", "螺丝", "螺母", "铜柱", "平垫", "外壳", "散热", "导热",
            "双面胶", "扎带", "热缩", "标签纸", "泡棉", "磁铁", "MECH",
        ),
    ),
)

IR_TOKEN_RE = re.compile(r"(?<![A-Z])IR(?:LED|D)?(?![A-Z])", re.IGNORECASE)


def jlc_category(name: str, pn: str = "") -> str:
    """按立创常见分类给元件归类，返回中文分类名；先细分再落到大类。"""
    n = name or ""
    p = (pn or "").upper()
    text = f"{n} {p}"
    upper = text.upper()

    # 红外传感器优先归传感器，避免被 IR 料号抢走。
    if "传感器" in text:
        return "传感器"
    # 只有立创编号/料号时也能识别 IR 系列；红外传感器仍归传感器。
    if IR_TOKEN_RE.search(text):
        return "红外二极管"
    if "红外" in text and any(
        key in text for key in ("二极管", "发射", "接收", "LED", "IRED", "IRLED")
    ):
        return "红外二极管"

    for category, keywords in CATEGORY_RULES:
        if any(keyword.upper() in upper for keyword in keywords):
            return category

    if p.startswith(("IC-", "MCU-")):
        return "集成电路"
    return ""


def label_tag(slot: Slot) -> str:
    """右下角的短类型角标：MCU / MLCC / RES …"""
    return JLC_TAGS.get(jlc_category(slot.name, slot.pn), "")


UI_FONT_FAMILIES = ["Microsoft YaHei UI", "PingFang SC", "Helvetica Neue"]


def _font(size: float, bold: bool = False) -> QFont:
    f = QFont()
    f.setFamilies(UI_FONT_FAMILIES)
    f.setPixelSize(max(1, int(size)))
    f.setBold(bold)
    return f


def _fit_font(text: str, width: float, max_size: float, min_size: float) -> QFont:
    size = max_size
    while size > min_size:
        f = _font(size, bold=True)
        if QFontMetricsF(f).horizontalAdvance(text) <= width:
            return f
        size *= 0.93
    return _font(min_size, bold=True)


BREAK_CHARS = " -_/"


def _wrap_text(text: str, font: QFont, width: float) -> list[str]:
    """把文本拆成不超过 width 的若干行；优先在空格/-/_/处断。"""
    text = (text or "").strip()
    if not text:
        return [""]
    if width <= 0:
        return [text]
    metrics = QFontMetricsF(font)
    lines: list[str] = []
    current = ""
    for ch in text:
        candidate = current + ch
        if not current or metrics.horizontalAdvance(candidate) <= width:
            current = candidate
            continue
        cut = max(current.rfind(sep) for sep in BREAK_CHARS) + 1
        if 0 < cut < len(current):
            lines.append(current[:cut].rstrip())
            current = current[cut:] + ch
        else:
            lines.append(current.rstrip())
            current = ch
    if current:
        lines.append(current.rstrip())

    # 极窄标签或单个字符超宽时，兜底逐字符拆开，保证每行尽量不超宽。
    result: list[str] = []
    for line in lines:
        line = line.strip()
        while len(line) > 1 and metrics.horizontalAdvance(line) > width:
            cut = 1
            while (
                cut < len(line)
                and metrics.horizontalAdvance(line[: cut + 1]) <= width
            ):
                cut += 1
            result.append(line[:cut])
            line = line[cut:]
        if line:
            result.append(line)
    return result or [""]


def _fit_wrapped(
    text: str,
    width: float,
    height: float,
    max_size: float,
    min_size: float,
) -> tuple[QFont, list[str]]:
    """从大往小找能放进 width×height 的折行方案。"""
    size = max(1.0, max_size)
    min_size = max(1.0, min_size)
    if size < min_size:
        size = min_size
    while True:
        font = _font(size, bold=True)
        lines = _wrap_text(text, font, width)
        total_h = QFontMetricsF(font).height() * 1.02 * len(lines)
        if total_h <= height or size <= min_size:
            return font, lines
        size = max(min_size, size * 0.93)


def draw_label(
    painter: QPainter,
    rect: QRectF,
    slot: Slot,
    template: str = DEFAULT_LABEL_TEMPLATE,
    show_sequence: bool = False,
) -> None:
    """在 rect 内绘制标签；所有尺寸按 rect 的比例算，打印/预览共用。"""
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setRenderHint(QPainter.TextAntialiasing, True)
    painter.fillRect(rect, Qt.white)
    painter.setPen(BLACK)

    template = label_template_key(template)
    w, h = rect.width(), rect.height()
    if template != "full" or (h > 0 and w / h >= 1.8):
        _draw_compact_label(painter, rect, slot, template, show_sequence)
        painter.restore()
        return

    pad_x = w * 0.05
    pad_y = h * 0.055
    left = rect.x() + pad_x
    inner_w = w - pad_x * 2
    inner_h = h - pad_y * 2

    text = display_pn(slot.pn) or "—"
    spec = slot.spec
    lcsc = slot.lcsc.strip()
    tag = label_tag(slot)
    spec_parts = spec_lines(spec, slot.voltage)
    lines = [" ".join(spec_parts)] if spec_parts else []
    if template == "pn_lcsc":
        lines = [f"立创 {lcsc}" if lcsc else "暂无立创编号"]

    loc_h = inner_h * 0.16
    lcsc_h = inner_h * 0.12 if lcsc and template == "full" else 0.0
    line_h = inner_h * 0.17
    spec_h = line_h * len(lines)
    max_spec_h = inner_h - loc_h - lcsc_h - inner_h * 0.34
    if spec_h > max_spec_h and lines:
        line_h = max_spec_h / len(lines)
        spec_h = line_h * len(lines)
    pn_h = inner_h - loc_h - lcsc_h - spec_h

    pn_rect = QRectF(left, rect.y() + pad_y, inner_w, pn_h)
    pn_font, pn_lines = _fit_wrapped(text, inner_w, pn_h, pn_h * 1.1, h * 0.10)
    pn_metrics = QFontMetricsF(pn_font)
    pn_line_h = max(1.0, pn_metrics.height() * 1.02)
    pn_y = pn_rect.y() + max(0.0, (pn_h - pn_line_h * len(pn_lines)) / 2)
    painter.save()
    painter.setClipRect(pn_rect)
    painter.setFont(pn_font)
    for line in pn_lines:
        painter.drawText(QRectF(left, pn_y, inner_w, pn_line_h), Qt.AlignCenter, line)
        pn_y += pn_line_h
    painter.restore()

    y = rect.y() + pad_y + pn_h
    for line in lines:
        line_rect = QRectF(left, y, inner_w, line_h)
        painter.setFont(_fit_font(line, inner_w, line_h * 0.84, h * 0.09))
        painter.drawText(line_rect, Qt.AlignCenter, line)
        y += line_h

    if lcsc and template == "full":
        lcsc_rect = QRectF(left, y, inner_w, lcsc_h)
        lcsc_text = f"立创 {lcsc}"
        painter.setFont(_fit_font(lcsc_text, inner_w, lcsc_h * 0.85, h * 0.08))
        painter.drawText(lcsc_rect, Qt.AlignCenter, lcsc_text)

    bottom = QRectF(left, rect.bottom() - pad_y - loc_h, inner_w, loc_h)
    loc_text = f"{slot.number} · {slot.label}" if show_sequence else slot.label
    painter.setFont(_fit_font(loc_text, inner_w * 0.58 if tag else inner_w, loc_h * 0.9, h * 0.08))
    painter.drawText(bottom, Qt.AlignLeft | Qt.AlignVCenter, loc_text)
    if tag and tag.upper() not in text.upper():
        painter.setFont(_fit_font(tag, inner_w * 0.38, h * 0.115, h * 0.085))
        painter.drawText(bottom, Qt.AlignRight | Qt.AlignVCenter, tag)
    painter.restore()


def _draw_compact_label(
    painter: QPainter,
    rect: QRectF,
    slot: Slot,
    template: str,
    show_sequence: bool,
) -> None:
    """宽标签上突出料号，底部按模板放规格、立创编号和序号。"""
    w, h = rect.width(), rect.height()
    left = rect.x() + w * 0.05
    inner_w = w * 0.9
    pn = display_pn(slot.pn) or "—"
    tag = label_tag(slot)
    footer_h = h * 0.19 if show_sequence or tag else 0.0
    pn_h = h * 0.55 if footer_h else h * 0.64
    detail_h = h * 0.21 if footer_h else h * 0.28
    pn_rect = QRectF(left, rect.y() + h * 0.02, inner_w, pn_h)
    painter.save()
    painter.setClipRect(pn_rect)
    painter.setFont(_fit_font(pn, inner_w, pn_h * 0.82, h * 0.14))
    painter.drawText(pn_rect, Qt.AlignCenter, pn)
    painter.restore()

    spec_parts = spec_lines(slot.spec, slot.voltage)
    tolerance = re.search(r"\d+(?:\.\d+)?\s*%", slot.note)
    if tolerance and tolerance.group().replace(" ", "") not in " ".join(spec_parts):
        spec_parts.append(tolerance.group().replace(" ", ""))
    lcsc = slot.lcsc.strip()
    if template == "pn_lcsc":
        detail = f"立创 {lcsc}" if lcsc else "暂无立创编号"
    else:
        details = list(spec_parts)
        if template == "full" and lcsc:
            details.append(f"立创 {lcsc}")
        detail = " · ".join(details) or slot.label
    detail_rect = QRectF(left, rect.y() + h * 0.58, inner_w, detail_h)
    painter.save()
    painter.setClipRect(detail_rect)
    painter.setFont(_fit_font(detail, inner_w, detail_h * 0.9, h * 0.11))
    painter.drawText(detail_rect, Qt.AlignCenter, detail)
    painter.restore()

    footer = QRectF(left, rect.y() + h * 0.80, inner_w, footer_h)
    if show_sequence:
        sequence_rect = QRectF(footer.x(), footer.y(), inner_w * 0.2, footer.height())
        painter.setFont(_fit_font(str(slot.number), sequence_rect.width(), h * 0.15, h * 0.10))
        painter.drawText(sequence_rect, Qt.AlignLeft | Qt.AlignVCenter, str(slot.number))
    if tag and tag.upper() not in pn.upper():
        tag_rect = QRectF(footer.x() + inner_w * 0.4, footer.y(), inner_w * 0.6, footer.height())
        painter.setFont(_fit_font(tag, tag_rect.width(), h * 0.15, h * 0.10))
        painter.drawText(tag_rect, Qt.AlignRight | Qt.AlignVCenter, tag)


# 打印位图的超采样倍数：先在 4 倍画布上排版，再按 4×4 面积平均成打印机分辨率。
# 2×2 只有 5 级灰度，1bit 化后斜线和中文笔画仍有明显台阶；4×4 有 17 级，边缘更平顺。
PRINT_SUPERSAMPLE = 4


def render_label_gray(
    slot: Slot,
    width: int,
    height: int,
    dpi: int,
    supersample: int = PRINT_SUPERSAMPLE,
    offset_x_mm: float = 0.0,
    offset_y_mm: float = 0.0,
    template: str = DEFAULT_LABEL_TEMPLATE,
    show_sequence: bool = False,
) -> QImage:
    """把标签渲染成 width×height 的灰度图（超采样后按面积平均）。

    BLE 打印再阈值成 1bit；USB 打印直接把这张灰度图交给驱动做半色调。
    """
    width = max(1, int(width))
    height = max(1, int(height))
    scale = max(1, int(supersample))
    image = QImage(width * scale, height * scale, QImage.Format_Grayscale8)
    if image.isNull():
        raise RuntimeError("标签位图分配失败")

    # 让 QFont 按目标 dpi 计算字号，和 QPrinter 实际打印一致。
    dpm = int(round(dpi / 0.0254))
    image.setDotsPerMeterX(dpm)
    image.setDotsPerMeterY(dpm)
    image.fill(Qt.white)
    painter = QPainter(image)
    painter.scale(scale, scale)
    painter.translate(offset_x_mm / 25.4 * dpi, offset_y_mm / 25.4 * dpi)
    draw_label(painter, QRectF(0, 0, width, height), slot, template, show_sequence)
    painter.end()

    area = scale * scale
    pixels = bytes(image.constBits())
    stride = image.bytesPerLine()
    gray = bytearray(width * height)
    for y in range(height):
        for x in range(width):
            total = 0
            left = x * scale
            for dy in range(scale):
                base = (y * scale + dy) * stride + left
                total += sum(pixels[base : base + scale])
            gray[y * width + x] = total // area
    return QImage(bytes(gray), width, height, width, QImage.Format_Grayscale8).copy()


# 打印时的灰度 → 黑白处理。auto 对 USB 保留灰度交给驱动半色调，蓝牙则按阈值。
HALFTONE_CHOICES = (
    ("auto", "自动（推荐）"),
    ("threshold", "清晰阈值"),
    ("floyd", "误差扩散"),
    ("bayer", "有序抖动"),
)
HALFTONE_LABELS = dict(HALFTONE_CHOICES)
DEFAULT_HALFTONE = "auto"


def halftone_key(value: object) -> str:
    """把设置里存的算法名收敛到有效值，认不出回「自动」。"""
    key = str(value or "").lower()
    return key if key in HALFTONE_LABELS else DEFAULT_HALFTONE

_BAYER8 = (
    0, 48, 12, 60, 3, 51, 15, 63,
    32, 16, 44, 28, 35, 19, 47, 31,
    8, 56, 4, 52, 11, 59, 7, 55,
    40, 24, 36, 20, 43, 27, 39, 23,
    2, 50, 14, 62, 1, 49, 13, 61,
    34, 18, 46, 30, 33, 17, 45, 29,
    10, 58, 6, 54, 9, 57, 5, 53,
    42, 26, 38, 22, 41, 25, 37, 21,
)


def halftone_image(image: QImage, algorithm: str) -> QImage:
    """把灰度图转成 0（黑）/ 255（白）；auto 原样返回。

    BLE 打印机只收 1bit，auto 会再走清晰阈值；USB 由驱动做半色调。
    """
    key = (algorithm or DEFAULT_HALFTONE).lower()
    if key in ("auto", "smooth", "gray"):
        return image

    width, height = image.width(), image.height()
    stride = image.bytesPerLine()
    source = bytes(image.constBits())
    out = bytearray(width * height)

    if key == "floyd":
        work = [float(source[y * stride + x]) for y in range(height) for x in range(width)]
        for y in range(height):
            row = y * width
            for x in range(width):
                index = row + x
                value = work[index]
                black = value < 128
                out[index] = 0 if black else 255
                error = value - (0 if black else 255)
                if x + 1 < width:
                    work[index + 1] += error * 7 / 16
                if y + 1 < height:
                    below = index + width
                    if x > 0:
                        work[below - 1] += error * 3 / 16
                    work[below] += error * 5 / 16
                    if x + 1 < width:
                        work[below + 1] += error / 16
    elif key == "bayer":
        for y in range(height):
            row = y * width
            matrix_row = (y & 7) * 8
            for x in range(width):
                limit = (_BAYER8[matrix_row + (x & 7)] + 0.5) / 64 * 255
                out[row + x] = 0 if source[y * stride + x] < limit else 255
    else:
        for y in range(height):
            row = y * width
            for x in range(width):
                out[row + x] = 0 if source[y * stride + x] < 128 else 255

    return QImage(bytes(out), width, height, width, QImage.Format_Grayscale8).copy()


def _prepare_usb_image(image: QImage, algorithm: str) -> QImage:
    """USB 驱动路径按打印方向补偿左右镜像；蓝牙位图方向不变。"""
    return halftone_image(image, algorithm).mirrored(True, False)


class LabelPreview(QWidget):
    def __init__(self, slot: Slot, parent: QWidget | None = None):
        super().__init__(parent)
        self.slot = slot
        self.ratio = 20 / 10
        self.template = DEFAULT_LABEL_TEMPLATE
        self.show_sequence = False
        self.setMinimumSize(300, 240)

    def update_label(
        self,
        slot: Slot,
        width_mm: float,
        height_mm: float,
        template: str = DEFAULT_LABEL_TEMPLATE,
        show_sequence: bool = False,
    ) -> None:
        self.slot = slot
        self.ratio = width_mm / height_mm
        self.template = label_template_key(template)
        self.show_sequence = show_sequence
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        area = QRectF(self.rect()).adjusted(18, 18, -18, -18)
        w = area.width()
        h = w / self.ratio
        if h > area.height():
            h = area.height()
            w = h * self.ratio
        rect = QRectF(
            area.x() + (area.width() - w) / 2,
            area.y() + (area.height() - h) / 2,
            w,
            h,
        )
        p.setPen(QPen(QColor("#cfd6e2"), 1))
        p.setBrush(QColor("#ffffff"))
        p.drawRect(rect)
        draw_label(p, rect, self.slot, self.template, self.show_sequence)


class LabelPanel(QWidget):
    def __init__(self, slot: Slot, parent: QWidget | None = None):
        super().__init__(parent)
        self.slot = slot
        self.settings = QSettings("stockloc", "label")
        self._preconnect_tried = False
        self._loading_paper = False
        self.setFixedWidth(300)

        self.paper_profiles = load_paper_profiles(self.settings)
        saved_name = str(self.settings.value("paper_profile_name", "") or "")
        selected = next(
            (p for p in self.paper_profiles if p["name"] == saved_name), None
        )
        if selected:
            width, height, gap = selected["width_mm"], selected["height_mm"], selected["gap_mm"]
        else:
            width = float(self.settings.value("width", 20))
            height = float(self.settings.value("height", 10))
            gap = float(self.settings.value("gap", 2.0) or 0.0)

        self.preview = LabelPreview(slot)
        self.preview.setMinimumSize(280, 210)

        self.width_box = QDoubleSpinBox()
        self.width_box.setRange(5, 80)
        self.width_box.setDecimals(1)
        self.width_box.setSingleStep(0.5)
        self.width_box.setValue(width)
        self.width_box.setSuffix(" mm")
        self.width_box.setFixedWidth(92)

        self.height_box = QDoubleSpinBox()
        self.height_box.setRange(5, 80)
        self.height_box.setDecimals(1)
        self.height_box.setSingleStep(0.5)
        self.height_box.setValue(height)
        self.height_box.setSuffix(" mm")
        self.height_box.setFixedWidth(92)

        self.gap_box = QDoubleSpinBox()
        self.gap_box.setRange(0, 5)
        self.gap_box.setDecimals(1)
        self.gap_box.setSingleStep(0.5)
        self.gap_box.setValue(gap)
        self.gap_box.setSuffix(" mm")
        self.gap_box.setFixedWidth(92)

        self.paper_profile_combo = QComboBox()
        self.paper_profile_combo.setMinimumWidth(140)
        self.paper_profile_combo.currentIndexChanged.connect(self._apply_paper_profile)
        self.save_paper_btn = QPushButton("存纸型")
        self.save_paper_btn.clicked.connect(self._save_paper_profile)
        self.delete_paper_btn = QPushButton("删除")
        self.delete_paper_btn.clicked.connect(self._delete_paper_profile)

        self.template_combo = QComboBox()
        self.template_combo.setMinimumWidth(140)
        for key, label in LABEL_TEMPLATE_CHOICES:
            self.template_combo.addItem(label, key)
        template = label_template_key(self.settings.value("label_template", DEFAULT_LABEL_TEMPLATE))
        self.template_combo.setCurrentIndex(max(0, self.template_combo.findData(template)))
        self.sequence_check = QCheckBox("显示序号")
        self.sequence_check.setChecked(
            str(self.settings.value("show_sequence", "false")).lower() == "true"
        )

        self.swap_btn = QPushButton("交换宽高")
        self.swap_btn.clicked.connect(self._swap)

        profile_row = QHBoxLayout()
        profile_row.setSpacing(6)
        profile_row.addWidget(self.paper_profile_combo, 1)
        profile_row.addWidget(self.save_paper_btn)
        profile_row.addWidget(self.delete_paper_btn)

        size_row = QHBoxLayout()
        size_row.setSpacing(6)
        size_row.addWidget(self.width_box)
        size_row.addWidget(QLabel("×"))
        size_row.addWidget(self.height_box)
        size_row.addStretch(1)

        template_row = QHBoxLayout()
        template_row.setSpacing(6)
        template_row.addWidget(self.template_combo, 1)
        template_row.addWidget(self.sequence_check)

        swap_row = QHBoxLayout()
        swap_row.addWidget(self.swap_btn)
        swap_row.addStretch(1)

        self.size_info = QLabel("")
        self.size_info.setObjectName("hint")

        self.printer_info = QLabel("")
        self.printer_info.setObjectName("hint")
        self.printer_info.setWordWrap(True)

        self.status = QLabel("")
        self.status.setObjectName("hint")
        self.status.setWordWrap(True)

        size_form = QFormLayout()
        size_form.setContentsMargins(0, 0, 0, 0)
        size_form.setSpacing(8)
        size_form.addRow("纸型", profile_row)
        size_form.addRow("尺寸", size_row)
        size_form.addRow("间隙", self.gap_box)
        size_form.addRow("模板", template_row)
        size_form.addRow("", swap_row)

        self.print_btn = QPushButton("打印")
        self.print_btn.setObjectName("accent")
        self.settings_btn = QPushButton("打印设置…")
        self.print_btn.clicked.connect(self.print_label)
        self.settings_btn.clicked.connect(self.open_settings)
        self.print_btn.setEnabled(bool(slot.pn.strip()))

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addWidget(self.print_btn)
        buttons.addWidget(self.settings_btn)
        buttons.addStretch(1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addLayout(size_form)
        layout.addWidget(self.preview, 1)
        layout.addWidget(self.size_info)
        layout.addWidget(self.printer_info)
        layout.addLayout(buttons)
        layout.addWidget(self.status)

        self._refresh_paper_combo()
        for widget in (self.width_box, self.height_box, self.gap_box):
            widget.valueChanged.connect(self._refresh)
            widget.valueChanged.connect(self._remember)
        self.template_combo.currentIndexChanged.connect(self._remember_template)
        self.sequence_check.toggled.connect(self._remember_template)
        self._refresh()
        self.refresh_printer_info()
        QTimer.singleShot(0, self._preconnect)

    def _current_paper_values(self) -> dict:
        return {
            "width_mm": self.width_box.value(),
            "height_mm": self.height_box.value(),
            "gap_mm": self.gap_box.value(),
        }

    def _profile_text(self, profile: dict) -> str:
        if profile.get("temporary"):
            return f"当前尺寸 {profile['width_mm']:g}×{profile['height_mm']:g} mm"
        return f"{profile['name']} · {profile['width_mm']:g}×{profile['height_mm']:g} mm"

    def _refresh_paper_combo(self) -> None:
        values = self._current_paper_values()
        selected_name = str(self.settings.value("paper_profile_name", "") or "")
        def matches_values(profile: dict) -> bool:
            return (
                abs(profile["width_mm"] - values["width_mm"]) < 0.05
                and abs(profile["height_mm"] - values["height_mm"]) < 0.05
                and abs(profile["gap_mm"] - values["gap_mm"]) < 0.05
            )
        match = next(
            (
                p for p in self.paper_profiles
                if p["name"] == selected_name and matches_values(p)
            ),
            None,
        ) or next((p for p in self.paper_profiles if matches_values(p)), None)
        profiles = list(self.paper_profiles)
        if match is None:
            match = {
                "name": "",
                **values,
                "builtin": False,
                "saved": False,
                "temporary": True,
            }
            profiles.append(match)

        self._loading_paper = True
        self.paper_profile_combo.blockSignals(True)
        self.paper_profile_combo.clear()
        selected_index = 0
        for index, profile in enumerate(profiles):
            self.paper_profile_combo.addItem(
                self._profile_text(profile), json.dumps(profile, ensure_ascii=False)
            )
            if profile is match:
                selected_index = index
        self.paper_profile_combo.setCurrentIndex(selected_index)
        self.paper_profile_combo.blockSignals(False)
        self._loading_paper = False
        self.delete_paper_btn.setEnabled(bool(match.get("saved") and not match.get("builtin")))
        self.settings.setValue("paper_profile_name", match["name"] if match.get("saved") else "")

    def _selected_paper_profile(self) -> dict | None:
        raw = self.paper_profile_combo.currentData()
        try:
            profile = json.loads(str(raw or ""))
        except (TypeError, ValueError):
            return None
        return profile if isinstance(profile, dict) else None

    def _apply_paper_profile(self, index: int) -> None:
        if self._loading_paper or index < 0:
            return
        profile = self._selected_paper_profile()
        if not profile:
            return
        self._loading_paper = True
        self.width_box.setValue(float(profile["width_mm"]))
        self.height_box.setValue(float(profile["height_mm"]))
        self.gap_box.setValue(float(profile["gap_mm"]))
        self._loading_paper = False
        self.settings.setValue("width", self.width_box.value())
        self.settings.setValue("height", self.height_box.value())
        self.settings.setValue("gap", self.gap_box.value())
        active_name = profile["name"] if profile.get("saved") else ""
        self.settings.setValue("paper_profile_name", active_name)
        self.settings.sync()
        self.delete_paper_btn.setEnabled(bool(profile.get("saved") and not profile.get("builtin")))
        self._refresh()

    def _save_paper_profile(self) -> None:
        current = self._selected_paper_profile() or {}
        default_name = current.get("name") or (
            f"{self.width_box.value():g}×{self.height_box.value():g} mm"
        )
        name, ok = QInputDialog.getText(self, "保存纸型", "纸型名称", text=default_name)
        name = name.strip()
        if not ok or not name:
            return
        existing = next(
            (p for p in self.paper_profiles if p["name"].casefold() == name.casefold()),
            None,
        )
        if existing and existing.get("builtin"):
            QMessageBox.warning(self, "名称已占用", "内置纸型不能覆盖，请换一个名称。")
            return
        if existing and QMessageBox.question(self, "覆盖纸型", f"「{name}」已存在，要覆盖吗？") != QMessageBox.Yes:
            return
        profile = {
            "name": name,
            **self._current_paper_values(),
            "builtin": False,
            "saved": True,
        }
        profiles = [p for p in self.paper_profiles if p["name"].casefold() != name.casefold()]
        profiles.append(profile)
        self.paper_profiles = profiles
        save_paper_profiles(self.settings, [p for p in profiles if not p.get("builtin")])
        self._refresh_paper_combo()
        for index in range(self.paper_profile_combo.count()):
            p = json.loads(self.paper_profile_combo.itemData(index))
            if p.get("name") == name:
                self.paper_profile_combo.setCurrentIndex(index)
                break
        self.settings.setValue("paper_profile_name", name)
        self.settings.sync()

    def _delete_paper_profile(self) -> None:
        profile = self._selected_paper_profile()
        if not profile or profile.get("builtin") or not profile.get("saved"):
            return
        if QMessageBox.question(self, "删除纸型", f"确定删除「{profile['name']}」吗？") != QMessageBox.Yes:
            return
        self.paper_profiles = [p for p in self.paper_profiles if p["name"] != profile["name"]]
        save_paper_profiles(self.settings, [p for p in self.paper_profiles if not p.get("builtin")])
        self.settings.setValue("paper_profile_name", "")
        self._refresh_paper_combo()
        self.settings.sync()

    def _remember_template(self, *_args) -> None:
        self.settings.setValue(
            "label_template", label_template_key(self.template_combo.currentData())
        )
        self.settings.setValue("show_sequence", self.sequence_check.isChecked())
        self.settings.sync()
        self._refresh()

    def set_slot(self, slot: Slot) -> None:
        self.slot = slot
        self.preview.update_label(
            slot, self.width_box.value(), self.height_box.value(),
            self.template_combo.currentData(), self.sequence_check.isChecked(),
        )
        self.print_btn.setEnabled(bool(slot.pn.strip()))
        if slot.pn.strip():
            QTimer.singleShot(0, self._preconnect)

    def _preconnect(self) -> None:
        """打开标签面板就先连蓝牙，等点打印时链路通常已就绪。"""
        self.settings.sync()
        if str(self.settings.value("transport", "bt")).lower() != "bt":
            return
        address = str(self.settings.value("ble_address", ""))
        if not address or not self.slot.pn.strip():
            return
        from .printer_ble import get_ble_session

        session = get_ble_session()
        if session.manual_disconnected or session.is_ready(address):
            return
        if self._preconnect_tried:
            return
        self._preconnect_tried = True
        session.connect_device(address)


    # ---------------- 参数 ----------------
    def _swap(self) -> None:
        w, h = self.width_box.value(), self.height_box.value()
        self.width_box.setValue(h)
        self.height_box.setValue(w)

    def _refresh(self) -> None:
        self.preview.update_label(
            self.slot,
            self.width_box.value(),
            self.height_box.value(),
            self.template_combo.currentData(),
            self.sequence_check.isChecked(),
        )
        self._update_size_info()

    def _current_dpi(self) -> int:
        return int(self.settings.value("dpi", 203))

    def _current_halftone(self) -> str:
        return halftone_key(self.settings.value("halftone", DEFAULT_HALFTONE))

    def _update_size_info(self) -> None:
        dpi = self._current_dpi()
        width = int(round(self.width_box.value() / 25.4 * dpi))
        height = int(round(self.height_box.value() / 25.4 * dpi))
        algo = HALFTONE_LABELS[self._current_halftone()]
        self.size_info.setText(
            f"输出 {width} × {height} 点 · {dpi} dpi · 抗锯齿 {algo}"
        )

    def _remember(self) -> None:
        if self._loading_paper:
            return
        self.settings.setValue("width", self.width_box.value())
        self.settings.setValue("height", self.height_box.value())
        self.settings.setValue("gap", self.gap_box.value())
        self._refresh_paper_combo()
        self.settings.sync()

    def refresh_printer_info(self) -> None:
        dpi = self._current_dpi()
        transport = str(self.settings.value("transport", "bt")).lower()
        if transport == "usb":
            name = str(self.settings.value("printer", "")) or QPrinterInfo.defaultPrinterName()
            if not name:
                self.printer_info.setText("打印机：未设置（点「打印设置…」）")
                return
            missing = "" if not QPrinterInfo.printerInfo(name).isNull() else "（找不到）"
            self.printer_info.setText(f"打印机：{name}{missing} · USB · {dpi} dpi")
            return

        address = str(self.settings.value("ble_address", ""))
        if not address:
            self.printer_info.setText("打印机：未设置（点「打印设置…」）")
            return
        name = str(self.settings.value("ble_name", "")) or address
        self.printer_info.setText(f"打印机：{name} · 蓝牙 BLE · {dpi} dpi")

    def open_settings(self) -> None:
        from .print_settings import PrintSettingsDialog

        if PrintSettingsDialog(self).exec() == QDialog.Accepted:
            self.settings.sync()
            self.gap_box.setValue(float(self.settings.value("gap", self.gap_box.value()) or 0.0))
            self.refresh_printer_info()
            self._update_size_info()
            self._preconnect_tried = False
            self._preconnect()

    # ---------------- 打印 ----------------
    def print_label(self) -> None:
        self.settings.sync()
        transport = str(self.settings.value("transport", "bt")).lower()
        dpi = self._current_dpi()
        offset_x = float(self.settings.value("offset_x", 0.0) or 0.0)
        offset_y = float(self.settings.value("offset_y", 0.0) or 0.0)
        copies = max(1, int(self.settings.value("copies", 1) or 1))
        halftone = self._current_halftone()
        template = label_template_key(self.template_combo.currentData())
        show_sequence = self.sequence_check.isChecked()

        if transport == "usb":
            from .printer_link import get_printer_link

            link = get_printer_link()
            if (
                link.transport == "usb"
                and not link.usb_connected
                and not link.usb_error
            ):
                QMessageBox.critical(
                    self,
                    "USB 打印机已断开",
                    "请先在窗口右上角点「连接」，或打开打印设置重新检测 USB 打印机。",
                )
                return
            name = str(self.settings.value("printer", "")) or QPrinterInfo.defaultPrinterName()
            if not name:
                QMessageBox.critical(
                    self,
                    "没有打印机",
                    "还没有选择 USB 打印机，任务已取消。\n点「打印设置…」选择。",
                )
                return
            online, reason = printer_online(name)
            if not online:
                QMessageBox.critical(
                    self,
                    "打印机不在线",
                    f"打印机「{name}」{reason}，任务已取消。\n"
                    "检查电源、USB 线和系统打印队列（是否被暂停或脱机）。",
                )
                return
            target = name
            error_hint = "检查打印机电源、USB 线和系统打印队列。"

            def send() -> None:
                self._print_usb(
                    name, dpi, offset_x, offset_y, copies, halftone,
                    template, show_sequence,
                )

        else:
            address = str(self.settings.value("ble_address", ""))
            if not address:
                QMessageBox.critical(
                    self,
                    "没有打印机",
                    "还没有选择蓝牙打印机，任务已取消。\n"
                    "点「打印设置…」→「刷新」扫描附近的打印机。",
                )
                return
            target = str(self.settings.value("ble_name", "")) or address
            invert = str(self.settings.value("invert", "false")).lower() == "true"
            error_hint = (
                "检查打印机 BLE 是否在广播、手机汉码是否已断开；"
                "没电可插 USB 供电（不影响 BLE）。设置里点「刷新」重新扫描。"
            )
            try:
                from .printer_hanma import build_job as build_ble_job

                job = build_ble_job(
                    self.slot,
                    self.width_box.value(),
                    self.height_box.value(),
                    dpi=dpi,
                    copies=copies,
                    invert=invert,
                    offset_x_mm=offset_x,
                    offset_y_mm=offset_y,
                    halftone=halftone,
                    template=template,
                    show_sequence=show_sequence,
                )
            except Exception as exc:  # noqa: BLE001 - 缺 lzokay 等依赖
                QMessageBox.critical(self, "打印失败", f"蓝牙打印组件加载失败：{exc}")
                return

        self.print_btn.setEnabled(False)
        self.settings_btn.setEnabled(False)
        self.print_btn.setText("正在打印…")

        if transport == "usb":
            self.status.setText("")
            QApplication.setOverrideCursor(Qt.WaitCursor)
            QApplication.processEvents()
            error: Exception | None = None
            try:
                send()
            except Exception as exc:  # noqa: BLE001 - 直接把原因给用户
                error = exc
            finally:
                QApplication.restoreOverrideCursor()
                self.print_btn.setEnabled(True)
                self.settings_btn.setEnabled(True)
                self.print_btn.setText("打印")
            if error is not None:
                self.status.setText("打印失败")
                QMessageBox.critical(self, "打印失败", f"{error}\n\n{error_hint}")
                return
            self._print_target = target
            self._print_dpi = dpi
            self._print_ok(None)
            return

        from .printer_ble import get_ble_session

        session = get_ble_session()
        session.job_finished.connect(self._ble_job_finished, Qt.UniqueConnection)
        session.job_sent.connect(self._ble_job_sent, Qt.UniqueConnection)
        session.job_retry.connect(self._ble_job_retry, Qt.UniqueConnection)
        self._print_target = target
        self._print_dpi = dpi
        self._print_hint = error_hint
        if session.is_ready(address):
            self.status.setText("正在发送…")
        else:
            self.status.setText("正在连接蓝牙…（首次约 2–5 秒）")
        session.send(address, job.payload)

    def _ble_job_finished(self, ok: bool, message: str) -> None:
        if ok:
            self._print_ok(message)
        else:
            self._print_failed(message)

    def _ble_job_sent(self, message: str) -> None:
        if self.print_btn.text() == "正在打印…":
            self.status.setText(message)

    def _ble_job_retry(self, attempt: int) -> None:
        if self.print_btn.text() == "正在打印…":
            self.status.setText(f"蓝牙断线，正在重连（第 {attempt} 次）…")

    def _print_ok(self, result: str | None = None) -> None:
        self.print_btn.setEnabled(True)
        self.settings_btn.setEnabled(True)
        self.print_btn.setText("打印")
        dpi = self._print_dpi
        size = (
            int(round(self.width_box.value() / 25.4 * dpi)),
            int(round(self.height_box.value() / 25.4 * dpi)),
        )
        prefix = f"{result} · " if result else ""
        self.status.setText(
            f"{prefix}{self._print_target} · {size[0]}×{size[1]} 点 · {dpi} dpi"
        )
        self.refresh_printer_info()

    def _print_failed(self, message: str) -> None:
        self.print_btn.setEnabled(True)
        self.settings_btn.setEnabled(True)
        self.print_btn.setText("打印")
        uncertain = "结果无法确认" in message or "未收到打印机完成确认" in message
        title = "打印结果待确认" if uncertain else "打印失败"
        self.status.setText(title)
        QMessageBox.critical(self, title, f"{message}\n\n{self._print_hint}")

    def _print_usb(
        self,
        name: str,
        dpi: int,
        offset_x_mm: float,
        offset_y_mm: float,
        copies: int,
        halftone: str = DEFAULT_HALFTONE,
        template: str = DEFAULT_LABEL_TEMPLATE,
        show_sequence: bool = False,
    ) -> None:
        info = QPrinterInfo.printerInfo(name)
        if info.isNull():
            raise RuntimeError(f"找不到打印机「{name}」，任务已取消。")
        printer = QPrinter(QPrinter.HighResolution)
        printer.setPrinterName(name)
        if not printer.isValid():
            raise RuntimeError(f"打印机「{name}」不可用，任务已取消。")
        # 份数由下方 newPage() 循环控制，关闭驱动侧重复份数。
        printer.setCopyCount(1)

        printer.setResolution(dpi)
        want_w = self.width_box.value()
        want_h = self.height_box.value()
        printer.setPageSize(QPageSize(QSizeF(want_w, want_h), QPageSize.Millimeter))
        printer.setPageMargins(QMarginsF(0, 0, 0, 0), QPageLayout.Millimeter)

        dpi = printer.resolution()
        rect = printer.pageLayout().paintRectPixels(dpi)
        label_w = want_w / 25.4 * dpi
        label_h = want_h / 25.4 * dpi
        page_mm = printer.pageLayout().pageSize().size(QPageSize.Millimeter)
        # 驱动没接受所选纸张尺寸时，按真实尺寸居中画，别把标签拉变形
        if abs(page_mm.width() - want_w) > 1 or abs(page_mm.height() - want_h) > 1:
            label_w = min(label_w, rect.width())
            label_h = min(label_h, rect.height())
            target = QRectF(
                rect.x() + (rect.width() - label_w) / 2,
                rect.y() + (rect.height() - label_h) / 2,
                label_w,
                label_h,
            )
        else:
            target = QRectF(rect.x(), rect.y(), label_w, label_h)

        # 和蓝牙打印共用同一套超采样：先把标签画在 4 倍画布上再平均成灰度。
        # auto 保留灰度交给驱动做半色调；其它算法先自己转成 1bit。
        key = halftone_key(halftone)
        image = _prepare_usb_image(
            render_label_gray(
                self.slot,
                max(1, int(round(label_w))),
                max(1, int(round(label_h))),
                dpi,
                offset_x_mm=offset_x_mm,
                offset_y_mm=offset_y_mm,
                template=template,
                show_sequence=show_sequence,
            ),
            key,
        )

        painter = QPainter(printer)
        if not painter.isActive():
            raise RuntimeError(f"无法连接打印机「{name}」，任务已取消。")
        painter.setRenderHint(QPainter.SmoothPixmapTransform, key == DEFAULT_HALFTONE)
        try:
            for index in range(max(1, copies)):
                if index and not printer.newPage():
                    raise RuntimeError("打印下一页失败，任务已中止。")
                painter.drawImage(target, image)
        finally:
            painter.end()



def make_preview_pixmap(
    slot: Slot,
    width_mm: float,
    height_mm: float,
    dpi: int = 300,
    template: str = DEFAULT_LABEL_TEMPLATE,
    show_sequence: bool = False,
) -> QPixmap:
    """给外部（截图/自检）用：把标签渲染成图片。"""
    w = int(round(width_mm / 25.4 * dpi))
    h = int(round(height_mm / 25.4 * dpi))
    image = QImage(max(1, w), max(1, h), QImage.Format_Grayscale8)
    dpm = int(round(dpi / 0.0254))
    image.setDotsPerMeterX(dpm)
    image.setDotsPerMeterY(dpm)
    image.fill(Qt.white)
    painter = QPainter(image)
    draw_label(painter, QRectF(0, 0, w, h), slot, template, show_sequence)
    painter.end()
    return QPixmap.fromImage(image)
