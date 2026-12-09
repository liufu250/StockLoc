"""为宣传图生成界面截图（离屏渲染，不弹窗、不改本机数据）。

用法：
    py tools/promo_shots.py [输出目录]

输出：inventory.png / map.png / bom.png / log.png / pending.png
设置 STOCKLOC_SHOT_SCALE 可改缩放倍数（默认 2，即 2 倍像素）。
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_SCALE_FACTOR", os.environ.get("STOCKLOC_SHOT_SCALE", "2"))
# 离屏平台用的是基础字体库，不指目录就找不到中文字体（截图会全是方框）。
if sys.platform == "win32":
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

TAB_NAMES = [
    "首页",
    "库存查询",
    "库位图",
    "变动记录",
    "备料",
    "立创在线",
    "焊接",
    "购买订单入库",
    "待入库",
    "待购买",
    "设置",
]

# 示例数据只占了 A 盒前 4 行多，出图时格子空一半不好看。这里补满剩下的格位，
# 只写进临时库（.promo_tmp/demo.db），不动仓库里的 demo.py 和真实数据。
EXTRA_PARTS = [
    ("R-0402-100K", "贴片电阻 100kΩ", "0402 1%", "个", 800),
    ("R-0402-22R", "贴片电阻 22Ω", "0402 1%", "个", 650),
    ("R-0603-220R", "贴片电阻 220Ω", "0603 1%", "个", 400),
    ("R-0603-47K", "贴片电阻 47kΩ", "0603 1%", "个", 380),
    ("R-0603-0R", "贴片电阻 0Ω", "0603 1%", "个", 900),
    ("C-0402-100N", "贴片电容 100nF", "0402 25V", "个", 700),
    ("C-0603-1U", "贴片电容 1µF", "0603 25V", "个", 320),
    ("C-0603-4U7", "贴片电容 4.7µF", "0805 16V", "个", 260),
    ("C-1206-22U", "贴片电容 22µF", "1206 16V", "个", 150),
    ("L-0805-2U2", "贴片电感 2.2µH", "0805", "个", 120),
    ("FB-0603-600R", "磁珠 600Ω@100MHz", "0603", "个", 240),
    ("LED-0603-BLU", "发光二极管 蓝", "0603", "个", 200),
    ("LED-0805-YEL", "发光二极管 黄", "0805", "个", 180),
    ("D-1N4148W", "开关二极管 1N4148W", "SOD-123", "个", 300),
    ("D-BAT54C", "肖特基二极管 BAT54C", "SOT23", "个", 140),
    ("MOS-SI2301", "P-MOS SI2301", "SOT23", "个", 90),
    ("IC-TP4056", "锂电充电 TP4056", "SOP8", "个", 16),
    ("IC-MAX7219", "LED 驱动 MAX7219", "DIP24", "个", 6),
    ("IC-74HC595", "移位寄存器 74HC595", "SOP16", "个", 40),
    ("XTAL-32K", "晶振 32.768kHz", "3215", "个", 20),
    ("SW-TACT-3X4", "轻触开关 3×4×2", "贴片", "个", 60),
    ("HDR-1.27-10P", "排针 1.27mm 10P", "", "个", 30),
    ("CON-JST-1.25-4P", "JST 1.25 座 4P", "卧贴", "个", 25),
    ("FUSE-1A", "贴片保险丝 1A", "1206", "个", 50),
    ("SCR-M2X5", "螺丝 M2×5", "不锈钢", "颗", 200),
    ("NUT-M2", "螺母 M2", "", "个", 180),
]


# 库存页一屏能显示 20 多行，只搜出 15 行的话下面三分之一全是空白。再加一个
# 0603 备料盒，让「搜 0603」的结果铺满整屏。
EXTRA_PARTS_C = [
    ("R-0603-2K2", "贴片电阻 2.2kΩ", "0603 1%", "个", 520),
    ("R-0603-3K3", "贴片电阻 3.3kΩ", "0603 1%", "个", 480),
    ("R-0603-5K1", "贴片电阻 5.1kΩ", "0603 1%", "个", 460),
    ("R-0603-8K2", "贴片电阻 8.2kΩ", "0603 1%", "个", 300),
    ("R-0603-12K", "贴片电阻 12kΩ", "0603 1%", "个", 280),
    ("R-0603-22K", "贴片电阻 22kΩ", "0603 1%", "个", 340),
    ("R-0603-33K", "贴片电阻 33kΩ", "0603 1%", "个", 260),
    ("R-0603-51K", "贴片电阻 51kΩ", "0603 1%", "个", 240),
    ("R-0603-100K", "贴片电阻 100kΩ", "0603 1%", "个", 600),
    ("R-0603-220K", "贴片电阻 220kΩ", "0603 1%", "个", 220),
    ("R-0603-470K", "贴片电阻 470kΩ", "0603 1%", "个", 180),
    ("R-0603-1M", "贴片电阻 1MΩ", "0603 1%", "个", 200),
    ("R-0603-4R7", "贴片电阻 4.7Ω", "0603 1%", "个", 350),
    ("R-0603-10R", "贴片电阻 10Ω", "0603 1%", "个", 380),
    ("R-0603-33R", "贴片电阻 33Ω", "0603 1%", "个", 320),
    ("R-0603-68R", "贴片电阻 68Ω", "0603 1%", "个", 300),
    ("R-0603-150R", "贴片电阻 150Ω", "0603 1%", "个", 280),
    ("R-0603-1K5", "贴片电阻 1.5kΩ", "0603 1%", "个", 260),
    ("C-0603-22N", "贴片电容 22nF", "0603 50V", "个", 500),
    ("C-0603-47N", "贴片电容 47nF", "0603 50V", "个", 460),
    ("C-0603-220P", "贴片电容 220pF", "0603 50V", "个", 420),
    ("C-0603-1N", "贴片电容 1nF", "0603 50V", "个", 400),
    ("C-0603-4N7", "贴片电容 4.7nF", "0603 50V", "个", 360),
    ("C-0603-2U2", "贴片电容 2.2µF", "0603 25V", "个", 300),
    ("C-0603-470N", "贴片电容 470nF", "0603 25V", "个", 280),
    ("C-0603-10N", "贴片电容 10nF", "0603 50V", "个", 340),
    ("C-0603-680P", "贴片电容 680pF", "0603 50V", "个", 260),
    ("C-0603-3U3", "贴片电容 3.3µF", "0603 16V", "个", 220),
]


def _fill_demo_box(store) -> None:
    """把示例 A 盒空着的格位补齐（8 行 × 7 列 = 56 格）。"""
    box = next((b for b in store.boxes() if b.name.startswith("A")), None)
    if box is None:
        return
    taken = set(store.slots(box.id))
    free = [
        (row, col)
        for row in range(box.rows)
        for col in range(box.cols)
        if (row, col) not in taken
    ]
    for (row, col), (pn, name, spec, unit, qty) in zip(free, EXTRA_PARTS):
        store.upsert_part(pn, name, spec, unit)
        store.set_slot(box.id, row, col, pn, qty, spec=spec)


# BOM 页的树也只有 25 行，下面空一大块。给子件多挂几行常备料，正好用上新加的
# 0603 盒和 A 盒里的备料，页面才铺得满。
EXTRA_BOM = [
    ("PCBA-CTRL-V1", "R-0603-220R", 4),
    ("PCBA-CTRL-V1", "R-0603-47K", 2),
    ("PCBA-CTRL-V1", "R-0603-0R", 8),
    ("PCBA-CTRL-V1", "C-0603-1U", 6),
    ("PCBA-CTRL-V1", "C-0603-22N", 3),
    ("PCBA-CTRL-V1", "C-0603-47N", 2),
    ("PCBA-CTRL-V1", "FB-0603-600R", 4),
    ("PCBA-CTRL-V1", "LED-0603-BLU", 1),
    ("PCBA-CTRL-V1", "D-1N4148W", 2),
    ("PCBA-CTRL-V1", "MOS-SI2301", 1),
    ("PCBA-CTRL-V1", "IC-TP4056", 1),
    ("PCBA-CTRL-V1", "IC-74HC595", 2),
    ("PCBA-CTRL-V1", "XTAL-32K", 1),
    ("PCBA-CTRL-V1", "SW-TACT-3X4", 3),
    ("PCBA-CTRL-V1", "HDR-1.27-10P", 1),
    ("PCBA-CTRL-V1", "CON-JST-1.25-4P", 2),
    ("PCBA-CTRL-V1", "FUSE-1A", 1),
    ("PCBA-CTRL-V1", "SCR-M2X5", 6),
    ("PCBA-CTRL-V1", "NUT-M2", 6),
]


def _add_0603_box(store) -> None:
    """再加一个 0603 备料盒，库存表才能铺满一屏。"""
    box = store.add_box("C 盒 · 0603 备料", 8, 7, "按阻值排的常备料")
    for index, (pn, name, spec, unit, qty) in enumerate(EXTRA_PARTS_C):
        store.upsert_part(pn, name, spec, unit)
        store.set_slot(box, index // 7, index % 7, pn, qty, spec=spec)


# BOM 页右下是「需要采购（无位置或库存为 0）」的树，示例数据里每个件都有位置，
# 这块就空着。挂几个还没进库的物料，正好演示「缺什么一眼看到」。
MISSING_PARTS = [
    ("IC-ESP32-C3-MINI", "ESP32-C3 模组", "MINI-1", "个", 1),
    ("CON-TF-CARD", "TF 卡座 推拉式", "卧贴", "个", 1),
    ("R-0805-10K", "贴片电阻 10kΩ", "0805 1%", "个", 4),
    ("C-0805-10U-25V", "贴片电容 10µF", "0805 25V", "个", 3),
    ("IC-SGM2019", "运放 SGM2019", "SOT23-5", "个", 1),
    ("LED-0805-GRN2", "发光二极管 绿", "0805", "个", 2),
    ("XTAL-16M", "晶振 16MHz", "3225", "个", 1),
    ("FUSE-2A", "贴片保险丝 2A", "1206", "个", 1),
    ("HDR-2.54-6P", "排针 2.54mm 6P", "", "个", 2),
]


def main(argv: list[str]) -> int:
    out_dir = Path(argv[1]) if len(argv) > 1 else ROOT / "docs" / "宣传页" / "shots"
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp = ROOT / ".promo_tmp"
    tmp.mkdir(parents=True, exist_ok=True)

    from PySide6.QtCore import QSettings

    # QSettings 改写到临时目录：不碰本机的引导教程「已看过」标记和同步账号。
    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(tmp))
    tour = QSettings("stockloc", "tour")
    for name in TAB_NAMES:
        tour.setValue(f"seen/{name}", True)
    tour.sync()

    from PySide6.QtWidgets import QApplication

    # 焊接页默认走 qtwebview2（.NET/WebView2）；离屏出图用不到，且它会拉 pythonnet
    # 在沙箱里崩进程。这里先占位成 None，weld_page 会自然退回 Qt WebEngine。
    sys.modules.setdefault("qtwebview2", None)

    app = QApplication(sys.argv[:1])
    app.setApplicationName("stockloc")

    import main as app_main

    app_main.apply_theme(app)

    from stockloc.dav.config import DavSettings
    from stockloc.demo import seed
    from stockloc.main_window import MainWindow
    from stockloc.store import Store

    db = tmp / "demo.db"
    if db.exists():
        db.unlink()
    store = Store(db)
    seed(store)
    _fill_demo_box(store)
    _add_0603_box(store)
    store.add_bom_rows(EXTRA_BOM)
    for pn, name, spec, unit, qty in MISSING_PARTS:
        store.upsert_part(pn, name, spec, unit)
    store.add_bom_rows(
        [("PCBA-CTRL-V1", pn, qty) for pn, _n, _s, _u, qty in MISSING_PARTS]
    )

    win = MainWindow(store, DavSettings(local_only=True))
    win.resize(1440, 900)
    win.show()
    for _ in range(8):
        app.processEvents()

    def snap(name: str, note: str = "") -> None:
        # 状态栏可能刚弹出「手机访问已监听 http://192.168.x.x」这类本机信息，
        # 出图前统一换成本机模式，别把内网地址带进宣传图。
        win.clear_status_message()
        win.account_label.setText("本机模式 · 未登录")
        for _ in range(6):
            app.processEvents()
        path = out_dir / name
        pixmap = win.grab()
        pixmap.save(str(path))
        print(f"{path}  {pixmap.width()}x{pixmap.height()}  {note}")

    # 1) 库存查询：搜「0603」
    win.tabs.setCurrentWidget(win.inventory)
    win.inventory.search.setText("0603")
    win.inventory.refresh()  # 搜索框有防抖定时器，出图时直接刷新一次，别等它
    app.processEvents()
    if win.inventory.table.rowCount() > 1:
        win.inventory.table.selectRow(1)
    snap("inventory.png", f"库存查询 · {win.inventory.table.rowCount()} 行")

    # 2) 库位图：A 盒，选中一格
    win.inventory.search.setText("")
    win.tabs.setCurrentWidget(win.map)
    app.processEvents()
    box = next(b for b in store.boxes() if b.name.startswith("A"))
    win.map.refresh(box.id)
    app.processEvents()
    win.map.focus_cell(box.id, 2, 3)
    snap("map.png", f"库位图 · {win.map.meta.text()}")

    # 4) 备料：根件 PCB-CTRL-V1，投入 20（能看出缺料）
    win.tabs.setCurrentWidget(win.bom)
    app.processEvents()
    win.bom.root.setCurrentText("PCB-CTRL-V1")
    win.bom.qty.setValue(20)
    win.bom.run()
    # 顺手存一份板子档案，截图里「当前：控制板 V2 · 时间」才不是空提示
    win.bom._archive_board("控制板 V2", source="BOM_CTRL_V2.xlsx", root="PCB-CTRL-V1")
    for _ in range(4):
        app.processEvents()
    snap("bom.png", f"备料 · {win.bom.summary.text()}")

    win.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
