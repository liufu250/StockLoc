"""页面上常用的小组件：工具栏卡片、分隔线、页码标题等。

这些只做「外观容器」，不掺业务逻辑；页面里用它们把控件排整齐，
避免每页各写一套间距/背景，观感不一致。
"""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import theme


class Segmented(QFrame):
    """一行里的小切换（已匹配 / 需要采购）：浅底槽 + 白色选中块。"""

    changed = Signal(int)

    def __init__(self, items: list[str], parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("segBox")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(2)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self.buttons: list[QPushButton] = []
        for index, text in enumerate(items):
            button = QPushButton(text)
            button.setObjectName("segBtn")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self._group.addButton(button, index)
            layout.addWidget(button)
            self.buttons.append(button)
        if self.buttons:
            self.buttons[0].setChecked(True)
        self._group.idClicked.connect(self.changed.emit)

    def index(self) -> int:
        return self._group.checkedId()

    def set_index(self, index: int) -> None:
        if 0 <= index < len(self.buttons):
            self.buttons[index].setChecked(True)

    def set_text(self, index: int, text: str) -> None:
        if 0 <= index < len(self.buttons):
            self.buttons[index].setText(text)


class WrappedLabel(QLabel):
    """会换行的说明文字：宽度定下来后把最小高度钉住，不再被布局压扁切字。

    普通 ``QLabel(wordWrap=True)`` 的最小高度接近 0，窗口一小、上下东西一多，
    布局就会把它压到只够两行，多出来的行直接被切掉（看起来像文字叠在一起）。
    这里在每次宽度变化时算出真正需要的高度并设成最小高度，宁可让旁边的表格
    矮一点，也不切提示。
    """

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setWordWrap(True)
        policy = QSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self._locked_width = -1

    def minimumSizeHint(self) -> QSize:  # noqa: N802 —— Qt 命名
        hint = super().minimumSizeHint()
        width = self.width()
        if width > 0:
            need = self.heightForWidth(width)
            if need > 0:
                hint.setHeight(need)
        return hint

    def resizeEvent(self, event) -> None:  # noqa: N802 —— Qt 命名
        super().resizeEvent(event)
        width = self.width()
        if width <= 0 or width == self._locked_width:
            return
        need = self.heightForWidth(width)
        if need > 0 and need != self.minimumHeight():
            self._locked_width = width
            self.setMinimumHeight(need)


class Toolbar(QFrame):
    """白色圆角工具条：放搜索框、按钮这类页面顶部控件。"""

    def __init__(self, parent: QWidget | None = None, *, spacing: int = 8,
                 margins: tuple[int, int, int, int] = (12, 10, 12, 10)):
        super().__init__(parent)
        self.setObjectName("card")
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(*margins)
        self._layout.setSpacing(spacing)

    def add(self, widget: QWidget, stretch: int = 0) -> QWidget:
        self._layout.addWidget(widget, stretch)
        return widget

    def add_layout(self, layout, stretch: int = 0):
        self._layout.addLayout(layout, stretch)
        return layout

    def add_spacing(self, width: int) -> None:
        self._layout.addSpacing(width)

    def stretch(self) -> None:
        self._layout.addStretch(1)

    def layout(self) -> QHBoxLayout:  # noqa: A003 —— 和 QWidget.layout() 同签名
        return self._layout


class PageHeader(QWidget):
    """页面标题行：左边标题 + 说明，右边操作按钮。"""

    def __init__(self, title: str, subtitle: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self.title = QLabel(title)
        self.title.setObjectName("section")
        self.subtitle = QLabel(subtitle)
        self.subtitle.setObjectName("hint")
        self.subtitle.setWordWrap(True)
        self._actions = QHBoxLayout()
        self._actions.setSpacing(8)

        text = QVBoxLayout()
        text.setSpacing(2)
        text.addWidget(self.title)
        if subtitle:
            text.addWidget(self.subtitle)

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        row.addLayout(text, 1)
        row.addLayout(self._actions)

    def add_action(self, widget: QWidget) -> QWidget:
        self._actions.addWidget(widget, 0, Qt.AlignVCenter)
        return widget


def hairline(parent: QWidget | None = None) -> QFrame:
    line = QFrame(parent)
    line.setObjectName("hsep")
    line.setFixedHeight(1)
    return line


def page_layout(widget: QWidget, *, spacing: int | None = None) -> QVBoxLayout:
    """页面统一外边距（顶栏已经占了上沿，这里只用左右下）。"""
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(theme.PAD, theme.PAD - 4, theme.PAD, theme.PAD - 4)
    layout.setSpacing(theme.GAP if spacing is None else spacing)
    return layout


def page_row(widget: QWidget, *, spacing: int | None = None) -> QHBoxLayout:
    """左右两栏页面：左边固定宽的参数卡 + 右边占满的内容。

    外边距和 ``page_layout`` 一致；两栏要并排就用这个，别把参数卡塞进
    ``page_layout``（那是竖排，参数卡会独占整整一行）。
    """
    layout = QHBoxLayout(widget)
    layout.setContentsMargins(theme.PAD, theme.PAD - 4, theme.PAD, theme.PAD - 4)
    layout.setSpacing(theme.GAP if spacing is None else spacing)
    return layout
