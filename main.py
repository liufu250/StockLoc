"""程序入口。"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

if getattr(sys, "frozen", False):
    if sys.platform == "darwin":
        # .app 包内不可写，数据放用户目录。
        BASE = Path.home() / "Library" / "Application Support" / "StockLoc"
    else:
        # PyInstaller 冻结后数据目录放在 exe 旁边，保持和源码运行一致的 data/ 布局。
        BASE = Path(sys.executable).resolve().parent
else:
    BASE = Path(__file__).resolve().parent

UI_FONT = "Microsoft YaHei UI" if sys.platform == "win32" else "PingFang SC"
os.environ.setdefault(
    "QTWEBENGINE_CHROMIUM_FLAGS",
    "--ignore-gpu-blocklist --enable-webgl --enable-accelerated-2d-canvas",
)

QSS = """
QWidget { font-family: "Microsoft YaHei UI"; font-size: 9pt; }
QMainWindow, QDialog { background: #f4f6f9; }
QLabel#hint { color: #7a8497; }
QLabel#section { font-weight: 600; font-size: 11pt; color: #1b2331; }
QLabel#summary { font-size: 10.5pt; font-weight: 600; color: #1b2331; }
QLabel#warn { color: #9a5b00; background: #fff7e6; border-radius: 6px; padding: 7px 10px; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit {
    background: #ffffff; border: 1px solid #d7dde7; border-radius: 6px;
    padding: 5px 8px; selection-background-color: #2f6fed;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QPlainTextEdit:focus {
    border-color: #2f6fed;
}
QPushButton {
    background: #ffffff; border: 1px solid #d7dde7; border-radius: 6px; padding: 6px 14px;
}
QPushButton:hover { background: #eef3fc; }
QPushButton:pressed { background: #e2ebfa; }
QPushButton:disabled { color: #aeb6c4; background: #f7f8fa; border-color: #e6eaf1; }
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {
    color: #a9b2c1; background: #f3f5f8; border-color: #e3e8ef;
}
QPushButton#accent { background: #2f6fed; color: #ffffff; border-color: #2f6fed; font-weight: 600; }
QPushButton#accent:hover { background: #265fd6; }
QPushButton#accent:disabled { background: #b9cdf5; border-color: #b9cdf5; color: #ffffff; }
QPushButton#danger { color: #c62828; }
QTableWidget {
    background: #ffffff; border: 1px solid #e2e7ef; border-radius: 8px;
    gridline-color: #eef1f6;
}
QTableWidget::item { padding: 0 6px; }
QTableWidget::item:selected { background: #e8f0ff; color: #1b2331; }
QTreeWidget {
    background: #ffffff; border: 1px solid #e2e7ef; border-radius: 8px;
}
QTreeWidget::item { padding: 3px 0; }
QTreeWidget::item:selected { background: #e8f0ff; color: #1b2331; }
QHeaderView::section {
    background: #f6f8fb; border: 0; border-bottom: 1px solid #e2e7ef;
    padding: 6px 8px; font-weight: 600; color: #55607a;
}
QTabWidget::pane { border: 0; }
QTabWidget::tab-bar { left: 6px; }
QTabBar::tab {
    background: transparent; color: #65708a; padding: 7px 16px;
    margin: 6px 4px 0 0; border-radius: 7px;
}
QTabBar::tab:selected { background: #ffffff; color: #1b2331; font-weight: 600; }
QTabBar::tab:hover { background: #e9eef7; }
QStatusBar { background: #f4f6f9; color: #7a8497; }
QSplitter::handle { background: transparent; }
QMenu { background: #ffffff; border: 1px solid #e2e7ef; padding: 4px; }
QMenu::item { padding: 6px 18px; border-radius: 5px; }
QMenu::item:selected { background: #eef3fc; }
QToolTip { background: #ffffff; color: #1b2331; border: 1px solid #d7dde7; padding: 4px 6px; }
"""


def apply_theme(app) -> None:
    from PySide6.QtGui import QColor, QFont, QPalette

    app.setStyle("Fusion")
    app.setFont(QFont(UI_FONT, 9))
    pal = QPalette()
    pal.setColor(QPalette.Window, QColor("#f4f6f9"))
    pal.setColor(QPalette.WindowText, QColor("#1b2331"))
    pal.setColor(QPalette.Base, QColor("#ffffff"))
    pal.setColor(QPalette.AlternateBase, QColor("#fafbfd"))
    pal.setColor(QPalette.Text, QColor("#1b2331"))
    pal.setColor(QPalette.Button, QColor("#ffffff"))
    pal.setColor(QPalette.ButtonText, QColor("#1b2331"))
    pal.setColor(QPalette.Highlight, QColor("#2f6fed"))
    pal.setColor(QPalette.HighlightedText, QColor("#ffffff"))
    pal.setColor(QPalette.PlaceholderText, QColor("#9aa3b2"))
    pal.setColor(QPalette.ToolTipBase, QColor("#ffffff"))
    pal.setColor(QPalette.ToolTipText, QColor("#1b2331"))
    app.setPalette(pal)
    app.setStyleSheet(QSS if sys.platform == "win32" else QSS.replace('"Microsoft YaHei UI"', f'"{UI_FONT}"'))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="库位与 BOM 分析")
    parser.add_argument("--db", help="数据库文件，默认 data/stock.db")
    parser.add_argument("--demo", action="store_true", help="使用内置示例库 data/demo.db")
    parser.add_argument("--shot", help="渲染一张窗口截图后退出（用于自检）")
    parser.add_argument("--tab", type=int, default=None, help="截图时显示的页签 0/1/2")
    args = parser.parse_args(argv)

    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from stockloc.main_window import MainWindow
    from stockloc.store import Store
    from stockloc.ui.login_dialog import ensure_login

    # Qt WebEngine 的 3D 预览需要共享 OpenGL 上下文；必须在 QApplication 之前设置。
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
    app = QApplication(sys.argv[:1])
    # 路径名用 ASCII，避免 QtWebEngine 的 Cookie/cache 目录落在中文路径下。
    app.setApplicationName("stockloc")
    app.setApplicationDisplayName("库位与 BOM 分析")
    apply_theme(app)

    # 启动门：先把 WebDAV 账号验证通过，再创建 Store 和主窗口。
    # 取消/失败直接退出，不会留下半初始化的数据库或后台同步线程。
    dav_settings = ensure_login()
    if dav_settings is None:
        return 0

    db = Path(args.db) if args.db else (
        BASE / "data" / ("demo.db" if args.demo else "stock.db")
    )
    store = Store(db)
    if args.demo:
        from stockloc.demo import seed

        if seed(store):
            print(f"已写入示例数据：{db}")

    window = MainWindow(store, dav_settings)
    window.show()

    if args.shot:
        app.processEvents()
        if args.tab is not None:
            window.tabs.setCurrentIndex(args.tab)
        window.resize(1400, 900)
        app.processEvents()
        screen = window.grab()
        screen.save(args.shot)
        print(f"截图已保存：{args.shot}")
        return 0

    return app.exec()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--ble-worker":
        # 冻结后 BLE 子进程用同一个 exe 启动（见 ui/printer_ble.py）。
        from stockloc.ui.ble_worker import main as ble_worker_main

        sys.argv = [sys.argv[0], *sys.argv[2:]]
        raise SystemExit(ble_worker_main())
    raise SystemExit(main())
