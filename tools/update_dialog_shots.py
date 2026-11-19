"""检查更新对话框的离屏截图（三端清单版），用来肉眼核对排版。

用法：py tools/update_dialog_shots.py [输出目录]
不联网：清单直接塞进对话框的 `_on_checked`，下载/安装都不触发。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_SCALE_FACTOR", os.environ.get("STOCKLOC_SHOT_SCALE", "2"))
if sys.platform == "win32":
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

MANIFESTS = {
    "win": {
        "version": "1.3.0",
        "notes": "新增：三端统一更新\n修复：库位图缩放后格子错位\n优化：BOM 导入更快",
        "size": 81_234_567,
        "sha256": "a" * 64,
        "url": "https://gitee.com/lfsm66/YuanJianCunChu/releases/download/v1.3.0/StockLocSetup-1.3.0.exe",
        "channels": {"stable": "1.3.0"},
        "platforms": {
            "windows": {
                "version": "1.3.0",
                "kind": "exe",
                "size": 81_234_567,
                "sha256": "a" * 64,
                "url": "https://gitee.com/lfsm66/YuanJianCunChu/releases/download/v1.3.0/StockLocSetup-1.3.0.exe",
            },
            "macos": {
                "version": "1.3.0",
                "kind": "dmg",
                "size": 93_456_789,
                "sha256": "b" * 64,
                "url": "https://gitee.com/lfsm66/YuanJianCunChu/releases/download/v1.3.0/StockLoc-1.3.0.dmg",
            },
            "android": {
                "version": "1.1.18",
                "version_code": 29,
                "kind": "apk",
                "size": 42_023_022,
                "sha256": "c" * 64,
                "url": "https://gitee.com/lfsm66/YuanJianCunChu/releases/download/v1.3.0/app-29.apk",
            },
        },
    }
}


def main(argv: list[str]) -> int:
    out_dir = Path(argv[1]) if len(argv) > 1 else ROOT / ".promo_tmp" / "update_dialog"
    out_dir.mkdir(parents=True, exist_ok=True)

    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(out_dir))

    app = QApplication(sys.argv[:1])
    app.setApplicationName("stockloc")

    import main as app_main

    app_main.apply_theme(app)

    from stockloc import update
    from stockloc.ui.update_dialog import UpdateDialog

    manifest = update.parse_manifest(json.dumps(MANIFESTS["win"]))
    dialog = UpdateDialog(auto_check=False)
    dialog._on_checked(manifest)
    dialog.adjustSize()  # 真实用法就是这个尺寸：内容撑多大就多大
    dialog.show()
    for _ in range(6):
        app.processEvents()
    path = out_dir / "check_update.png"
    dialog.grab().save(str(path))
    print(f"saved {path}  ({dialog.width()}×{dialog.height()})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
