"""测试进程公共设置：强制无头 + 禁掉会阻塞的对话框。

只给 tests/ 下的模块用。stockloc/ 里没有任何测试判断，生产行为不受影响。
导入本模块即生效（幂等），所以放在每个测试模块的最上面、任何 Qt 导入之前。
"""

from __future__ import annotations

import os
import secrets
import tempfile

# 必须在创建 QApplication 之前设置：offscreen 插件不往桌面画窗口，
# 测试里即使有人 show() 也看不见、不抢焦点，不会打断正在用电脑的人。
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _mkdtemp(suffix=None, prefix=None, dir=None):
    """建临时目录：用 os.makedirs 而不是 tempfile 的 mode=0o700。

    Windows 上 tempfile.mkdtemp 会按 0o700 建目录，NTFS 继承的访问权整个丢掉，
    随后 sqlite 在受限（沙箱）进程里写这个目录就会被拒绝。
    用 os.makedirs 建，权限照常继承父目录，测试里能正常读写。
    """
    parent = dir or tempfile.gettempdir()
    os.makedirs(parent, exist_ok=True)
    while True:
        name = os.path.join(
            parent, (prefix or "tmp") + secrets.token_hex(8) + (suffix or "")
        )
        try:
            os.makedirs(name)
        except FileExistsError:
            continue
        return name


tempfile.mkdtemp = _mkdtemp

_installed = False


def install() -> None:
    """把会开嵌套事件循环等用户点按钮的入口换成安全默认值（可重复调用）。"""
    global _installed
    if _installed:
        return
    _installed = True

    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import (
        QApplication,
        QColorDialog,
        QDialog,
        QFileDialog,
        QInputDialog,
        QMenu,
        QMessageBox,
    )

    ok = QMessageBox.StandardButton.Ok
    no = QMessageBox.StandardButton.No

    # 静态方法：测试里没有用户可点，直接返回"确定/否"，调用方按取消分支走。
    for name in ("information", "warning", "critical"):
        setattr(QMessageBox, name, staticmethod(lambda *a, **k: ok))
    QMessageBox.question = staticmethod(lambda *a, **k: no)
    QMessageBox.about = staticmethod(lambda *a, **k: None)

    # 实例 exec()：messageBox.show() 后自己等事件循环，测试里会永久挂住。
    QMessageBox.exec = lambda self, *a, **k: no
    QDialog.exec = lambda self, *a, **k: QDialog.DialogCode.Rejected

    QFileDialog.getOpenFileName = staticmethod(lambda *a, **k: ("", ""))
    QFileDialog.getOpenFileNames = staticmethod(lambda *a, **k: ([], ""))
    QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: ("", ""))
    QFileDialog.getExistingDirectory = staticmethod(lambda *a, **k: "")
    QInputDialog.getText = staticmethod(lambda *a, **k: ("", False))
    QInputDialog.getMultiLineText = staticmethod(lambda *a, **k: ("", False))
    QInputDialog.getInt = staticmethod(lambda *a, **k: (0, False))
    QInputDialog.getDouble = staticmethod(lambda *a, **k: (0.0, False))
    QInputDialog.getItem = staticmethod(lambda *a, **k: ("", False))
    QColorDialog.getColor = staticmethod(lambda *a, **k: QColor())

    # 右键菜单和 app.exec() 也会等事件循环；返回"没选任何项 / 立即退出"。
    QMenu.exec = lambda self, *a, **k: None
    QApplication.exec = lambda self, *a, **k: 0


install()
