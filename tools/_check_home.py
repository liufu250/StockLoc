"""首页（装配台）出图自检：``py -3.12 tools/_check_home.py``。

用示例库起一个真窗口，把首页拍成 PNG 放到 ``.tmp_test/home/``：
``1_home.png``（刚打开：所有板子并排）、``2_home_progress.png``（打勾 + 装配完成）、
``3_home_files.png``（左边文件面板传了两份文件）。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

OFFSCREEN = os.environ.get("HOME_CHECK_OFFSCREEN") == "1"
if OFFSCREEN:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if sys.platform == "win32":
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

OUT = ROOT / ".tmp_test" / "home"


def _board_rows(store, name: str):
    """按库存里的料拼一份焊接档案（位号 / 值 / 封装，走「同值同封装」匹配）。"""
    from stockloc.weld import passive_from_pn

    def value_text(pn: str) -> str:
        parsed = passive_from_pn(pn)
        if parsed is None:
            return ""
        kind, value = parsed
        if kind == "R":
            if value >= 1e6:
                return f"{value / 1e6:g}M"
            if value >= 1e3:
                return f"{value / 1e3:g}k"
            return f"{value:g}"
        if value >= 1e-6:
            return f"{value / 1e-6:g}uF"
        if value >= 1e-9:
            return f"{value / 1e-9:g}nF"
        return f"{value / 1e-12:g}pF"

    rows = []
    slots = [slot for slot in store.search("") if slot.pn]
    for index, slot in enumerate(slots):
        value = value_text(slot.pn)
        refs = [f"R{index + 1}", f"R{index + 101}"]
        rows.append(
            {
                "parent": name,
                "child": slot.pn,
                "qty": len(refs),
                "refs": list(refs),
                "top": list(refs),
                "bottom": [],
                "value": value,
                "model": "" if value else slot.pn,
                "footprint": slot.spec.split()[0] if slot.spec else "",
                "name": slot.name,
            }
        )
    return rows or [("PCB-LED", "10K-0603", 2)]


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    tmp = ROOT / ".tmp_test" / "home_db"
    tmp.mkdir(parents=True, exist_ok=True)
    db = tmp / "demo.db"
    if db.exists():
        db.unlink()

    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(tmp))
    # 首页「摆了哪几块板」的落点也指到临时目录，出图不碰真实设置
    os.environ["STOCKLOC_SETTINGS_DIR"] = str(tmp)
    tour = QSettings("stockloc", "tour")
    for name in ("首页", "库存查询", "库位图", "变动记录", "备料", "待购买",
                 "立创在线", "焊接", "购买订单入库", "待入库", "设置"):
        tour.setValue(f"seen/{name}", True)
    tour.sync()
    home = QSettings("stockloc", "home")
    home.remove("board")
    home.sync()

    # 焊接页会拉 pythonnet；出图用不到，占位成 None 让它退回 Qt WebEngine
    sys.modules.setdefault("qtwebview2", None)

    app = QApplication(sys.argv[:1])
    app.setApplicationName("stockloc")

    import main as app_main

    app_main.apply_theme(app)

    from stockloc import assembly, board_files, control
    from stockloc.demo import seed
    from stockloc.main_window import MainWindow
    from stockloc.store import Store

    control.weld_enabled = lambda: True
    store = Store(db)
    seed(store)

    first = store.add_bom_board(
        "灯板 v2", _board_rows(store, "灯板 v2"), root="灯板 v2", kind="weld"
    )
    # 第二块板只用一半料：两张卡的数字不一样，能看出是各算各的
    second = store.add_bom_board(
        "控制板 A", _board_rows(store, "PCB-CTRL")[:12], root="PCB-CTRL", kind="weld"
    )
    store.set_bom_board_assembly(
        second, assembly.set_mark({}, "prepare", on=True)
    )

    win = MainWindow(store, None)
    win.tabs.setCurrentWidget(win.home)
    win.resize(1400, 900)
    app.processEvents()
    win.home.select_board(first)
    app.processEvents()
    win.clear_status_message()
    win.grab().save(str(OUT / "1_home.png"))

    plan = win.home.current_plan()
    print(
        "cards:",
        len(win.home._home_cards),
        "| 第一块:",
        plan.parts,
        "行 →",
        plan.box_count,
        "个盒子",
    )

    store.set_bom_board_assembly(
        first,
        assembly.mark_complete(
            assembly.set_mark(
                assembly.set_mark({}, "pending", on=True), "boxes", on=True
            )
        ),
    )
    win.home.refresh()
    app.processEvents()
    win.clear_status_message()
    win.grab().save(str(OUT / "2_home_progress.png"))

    # 左边文件面板：传一份 BOM + 一份制版文件（拖进来的效果）
    bom_file = tmp / "灯板_BOM.csv"
    bom_file.write_text("父件,子件,用量\n灯板 v2,10K-0603,2\n", encoding="utf-8")
    fab_file = tmp / "Gerber_灯板.zip"
    fab_file.write_text("PK", encoding="utf-8")
    win.home.select_board(first)
    from stockloc.ui.home_page import FilesDialog

    files_dlg = FilesDialog(store, store.bom_board(first), win.home)
    files_dlg.panel.accept_path("bom", str(bom_file))
    files_dlg.panel.accept_path("fab", str(fab_file))
    files_dlg.show()
    files_dlg.resize(560, 380)
    app.processEvents()
    files_dlg.grab().save(str(OUT / "3_files_dialog.png"))
    win.home.refresh()  # 上传后卡片跟着变（右上「⋯」里的「文件…」能看到带了几样）
    app.processEvents()
    win.clear_status_message()
    win.grab().save(str(OUT / "3_home_files.png"))
    files_dlg.close()
    board = store.bom_board(first)
    print("files:", sorted(board.files), "| html:", board_files.html_name(store, board))

    # 空首页：把卡片全移走，只剩「+」
    win.home.remove_board(second)
    win.home.remove_board(first)
    app.processEvents()
    win.grab().save(str(OUT / "5_home_empty.png"))
    print("全移走后卡片数:", len(win.home._home_cards), "| shown:", win.home.shown_ids())
    win.home.add_board(first)
    win.home.add_board(second)

    # 双击「元件盒」那一步：详细页列出这次要准备的元件盒（带跳转 / 取消）
    from stockloc.ui.home_page import BoxRow, StepDetailDialog

    dlg = StepDetailDialog(
        store.bom_board(first), win.home.plan_of(first), "boxes", win.home
    )
    dlg.show()
    dlg.resize(620, 500)
    app.processEvents()
    dlg.grab().save(str(OUT / "4_step_detail.png"))
    print("详细页元件盒行数:", len(dlg.body.findChildren(BoxRow)))
    dlg.close()

    print("出图：", ", ".join(p.name for p in sorted(OUT.glob("*.png"))))
    win.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
