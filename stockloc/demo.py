"""内置示例数据：`py main.py --demo`。"""

from __future__ import annotations

from .store import Store

RESISTORS = [
    ("R-0603-10K", "贴片电阻 10kΩ", "0603 1%", "个", 500),
    ("R-0603-1K", "贴片电阻 1kΩ", "0603 1%", "个", 420),
    ("R-0603-100R", "贴片电阻 100Ω", "0603 1%", "个", 300),
    ("R-0603-4K7", "贴片电阻 4.7kΩ", "0603 1%", "个", 260),
    ("C-0603-100N", "贴片电容 100nF", "0603 50V", "个", 600),
    ("C-0603-10U", "贴片电容 10µF", "0805 16V", "个", 180),
    ("C-0603-22P", "贴片电容 22pF", "0603 50V", "个", 220),
    ("L-0603-10U", "贴片电感 10µH", "0603", "个", 90),
    ("LED-0805-RED", "发光二极管 红", "0805", "个", 150),
    ("LED-0805-GRN", "发光二极管 绿", "0805", "个", 150),
    ("D-SS34", "肖特基二极管 SS34", "SMA", "个", 80),
    ("IC-STM32F103C8", "主控 MCU STM32F103C8T6", "LQFP48", "个", 12),
    ("IC-CH340C", "USB 转串口 CH340C", "SOP16", "个", 20),
    ("IC-AMS1117-3.3", "LDO AMS1117-3.3", "SOT223", "个", 35),
    ("MOS-AO3400", "N-MOS AO3400", "SOT23", "个", 60),
    ("USB-C-16P", "Type-C 母座 16P", "卧贴", "个", 25),
    ("SW-6X6", "轻触开关 6×6×5", "直插", "个", 40),
    ("XTAL-8M", "晶振 8MHz", "3225", "个", 15),
    ("HDR-2.54-4P", "排针 2.54mm 4P", "", "个", 55),
    ("FUSE-500MA", "自恢复保险丝 500mA", "1812", "个", 30),
    ("SCR-M3X8", "内六角螺丝 M3×8", "不锈钢", "颗", 300),
    ("NUT-M3", "螺母 M3", "", "颗", 280),
    ("WASH-M3", "平垫 M3", "", "个", 260),
    ("STDOFF-M3-10", "铜柱 M3×10", "六角", "个", 120),
    ("CABLE-USB-1M", "USB 数据线 1m", "A-C", "条", 18),
    ("CASE-CTRL", "ABS 外壳 白色", "控制器", "个", 10),
    ("FAN-3010", "风扇 30×30×10", "5V", "个", 8),
    ("TAPE-3M", "双面胶 3M 9448A", "20mm", "卷", 4),
    ("HEAT-10X10", "散热片 10×10×10", "铝", "个", 22),
    ("THERMO-PAD", "导热垫 20×20", "1mm", "片", 30),
]

HARDWARE = [
    ("BAT-18650", "18650 电池 2500mAh", "3.7V", "节", 6),
    ("CON-XH2P", "XH2.54 卧贴座 2P", "", "个", 40),
    ("CON-XH4P", "XH2.54 卧贴座 4P", "", "个", 35),
    ("WIRE-22-RED", "导线 22AWG 红", "100m 卷", "米", 12),
    ("WIRE-22-BLK", "导线 22AWG 黑", "100m 卷", "米", 9),
    ("SHRINK-2", "热缩管 φ2", "", "米", 15),
    ("SHRINK-4", "热缩管 φ4", "", "米", 8),
    ("TIE-100", "扎带 100mm", "", "条", 200),
    ("FOAM-2MM", "EVA 泡棉 2mm", "", "张", 5),
    ("LABEL-WHITE", "标签纸 白色", "", "张", 100),
    ("M2X6", "螺丝 M2×6", "不锈钢", "颗", 150),
    ("M2NUT", "螺母 M2", "", "个", 140),
    ("SPRING-M3", "弹簧 M3", "", "个", 60),
    ("MAGNET-5", "磁铁 φ5", "", "个", 80),
    ("PIN-2.0", "排针 2.0mm 单排", "", "条", 20),
    ("SOCKET-8P", "排母 2.54mm 8P", "", "个", 24),
    ("RELAY-5V", "继电器 5V 1A", "", "个", 6),
    ("BUZZER-12", "蜂鸣器 12mm 5V", "", "个", 12),
    ("DC-JACK", "DC 座 5.5×2.1", "", "个", 14),
    ("KNURL-M3", "滚花螺母 M3", "", "个", 45),
]

BOM = {
    "PCB-CTRL-V1": [
        ("PCBA-CTRL-V1", 1),
        ("CASE-CTRL", 1),
        ("SCR-M3X8", 4),
        ("NUT-M3", 4),
        ("CABLE-USB-1M", 1),
        ("FAN-3010", 1),
    ],
    "PCBA-CTRL-V1": [
        ("R-0603-10K", 6),
        ("R-0603-1K", 2),
        ("R-0603-100R", 1),
        ("C-0603-100N", 4),
        ("C-0603-10U", 2),
        ("IC-STM32F103C8", 1),
        ("IC-CH340C", 1),
        ("IC-AMS1117-3.3", 1),
        ("MOS-AO3400", 2),
        ("USB-C-16P", 1),
        ("SW-6X6", 2),
        ("XTAL-8M", 1),
        ("HDR-2.54-4P", 1),
        ("LED-0805-RED", 1),
        ("D-SS34", 1),
        ("FUSE-500MA", 1),
        ("STDOFF-M3-10", 4),
        ("WASH-M3", 4),
        ("THERMO-PAD", 1),
        ("HEAT-10X10", 1),
    ],
}


def seed(store: Store) -> bool:
    """写入示例数据；已有盒子时不动。"""
    if store.boxes():
        return False

    box_a = store.add_box("A 盒 · 贴片料", 8, 7, "示例：8 行 × 7 列")
    box_b = store.add_box("B 盒 · 五金接插", 7, 4, "示例：7 行 × 4 列")

    for index, (pn, name, spec, unit, qty) in enumerate(RESISTORS):
        store.upsert_part(pn, name, spec, unit)
        store.set_slot(box_a, index // 7, index % 7, pn, qty, spec=spec)

    for index, (pn, name, spec, unit, qty) in enumerate(HARDWARE):
        store.upsert_part(pn, name, spec, unit)
        store.set_slot(box_b, index // 4, index % 4, pn, qty, spec=spec)

    rows = [
        (parent, child, qty)
        for parent, children in BOM.items()
        for child, qty in children
    ]
    store.add_bom_rows(rows, replace=True)
    return True
