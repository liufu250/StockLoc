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


def apply_theme(app) -> None:
    """装全局主题：Fusion 风格 + 统一调色板 + QSS（见 stockloc/ui/theme.py）。"""
    from PySide6.QtGui import QColor, QFont, QPalette

    from stockloc.ui import theme

    app.setStyle("Fusion")
    app.setFont(QFont(theme.FONT_FAMILY if sys.platform == "win32" else UI_FONT, 9))

    pal = QPalette()
    pal.setColor(QPalette.Window, QColor(theme.BG))
    pal.setColor(QPalette.WindowText, QColor(theme.TEXT))
    pal.setColor(QPalette.Base, QColor(theme.SURFACE))
    pal.setColor(QPalette.AlternateBase, QColor(theme.SURFACE_SOFT))
    pal.setColor(QPalette.Text, QColor(theme.TEXT))
    pal.setColor(QPalette.Button, QColor(theme.SURFACE))
    pal.setColor(QPalette.ButtonText, QColor(theme.TEXT))
    pal.setColor(QPalette.Highlight, QColor(theme.ACCENT))
    pal.setColor(QPalette.HighlightedText, QColor("#ffffff"))
    pal.setColor(QPalette.PlaceholderText, QColor(theme.TEXT_FAINT))
    pal.setColor(QPalette.ToolTipBase, QColor(theme.SURFACE))
    pal.setColor(QPalette.ToolTipText, QColor(theme.TEXT))
    pal.setColor(QPalette.Disabled, QPalette.Text, QColor(theme.TEXT_FAINT))
    pal.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(theme.TEXT_FAINT))
    app.setPalette(pal)

    qss = theme.app_qss(UI_FONT if sys.platform != "win32" else None)
    app.setStyleSheet(qss)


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
