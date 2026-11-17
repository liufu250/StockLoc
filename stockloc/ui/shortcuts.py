"""快捷键文案：macOS 上把 Ctrl 显示成 ⌘。

Qt 本身已经把 ``QKeySequence("Ctrl+X")`` 映射成 ⌘X，功能是对的；只有界面上
写的「Ctrl+X」会误导 Mac 用户，所以显示用的文案过一遍 ``keys()``。
"""

from __future__ import annotations

import sys

IS_MAC = sys.platform == "darwin"


def keys(text: str) -> str:
    """把 ``Ctrl+X/C/V`` 这类文案换成当前平台的写法（Windows 原样返回）。"""
    if not IS_MAC or not text:
        return text
    return (
        text.replace("Ctrl/Shift", "⌘/⇧")
        .replace("Ctrl+Shift+", "⇧⌘")
        .replace("Ctrl+Alt+", "⌥⌘")
        .replace("Ctrl+", "⌘")
        .replace("Alt+", "⌥")
        .replace("Shift+", "⇧")
    )
