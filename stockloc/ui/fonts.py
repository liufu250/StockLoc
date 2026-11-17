"""等宽字体：各平台用系统自带的那一个。

Windows 上是 Consolas；macOS 没有 Consolas，直接写 ``QFont("Consolas")`` 会让
Qt 去建一整张字体别名表（启动时多花 100–300 ms，还会在控制台打一条
「Replace uses of missing font family」的警告），所以这里按平台选名字。
"""

from __future__ import annotations

import sys

from PySide6.QtGui import QFont

# 平台上一定装了的等宽字体：Consolas（Windows）/ Menlo（macOS，随系统自带）。
MONO_FAMILY = "Consolas" if sys.platform == "win32" else "Menlo"

# QSS 里的等宽字体族：Qt 会取第一个存在的，排在前面的优先。
MONO_FAMILIES = (
    "Consolas, \"Cascadia Mono\", \"Courier New\", monospace"
    if sys.platform == "win32"
    else "\"SF Mono\", Menlo, Monaco, monospace"
)


def mono_font(point_size: int = 9) -> QFont:
    """等宽 QFont（AI 原文、BOM 文本这些地方用）。"""
    font = QFont(MONO_FAMILY)
    font.setStyleHint(QFont.StyleHint.Monospace)
    font.setPointSize(point_size)
    return font
