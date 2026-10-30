"""立创风格的两级分类选择器。

左边是商城导航组，右边按实际大类分区，只显示当前组的小类；
不会把 33 个大类、454 个小类一次性全部展开。
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..categories import CATEGORY_GROUPS, OTHER_NAME, split_category

# 商城左侧导航组 -> 实际大类。只影响选择器的左侧分组；
# 类型本身仍以 categories.py 里的实际大类/小类为准。
NAV_GROUPS: list[tuple[str, list[str]]] = [
    ("电容 / 电阻 / 电感", ["电阻", "电容", "电感 / 线圈 / 变压器"]),
    ("微控制器 / 逻辑器件", ["单片机 / 微控制器", "逻辑器件"]),
    (
        "二极管 / 晶体管",
        ["二极管", "三极管 / MOS管 / 晶体管", "碳化硅(SiC)器件", "氮化镓(GaN)器件"],
    ),
    ("板级电路保护 / 电源管理", ["电源管理", "TVS / 保险丝 / 板级保护"]),
    ("接口芯片 / 时钟和计时", ["通信接口芯片", "时钟和定时"]),
    ("连接器 / 端子 / 开关", ["连接器", "端子", "按键 / 开关"]),
    (
        "数据转换芯片 / 射频无线",
        ["ADC / DAC / 数据转换", "射频芯片 / 天线"],
    ),
    (
        "光电器件 / 显示模块",
        ["光电器件", "显示屏", "数码管驱动 / LED驱动"],
    ),
    (
        "滤波器 / 晶体 / 振荡器",
        ["振荡器 / 谐振器", "磁珠 / 滤波器 / EMI优化"],
    ),
    (
        "存储器 / 传感器 / 隔离器件",
        ["存储器", "传感器", "信号隔离器件", "光耦"],
    ),
    ("继电器 / 蜂鸣器 / 马达", ["继电器", "音频器件 / 振动马达"]),
    ("功能模块 / 通信模块", ["功能模块", "物联网 / 通信模块"]),
    ("放大器 / 开发板", ["运算放大器 / 比较器", "开发板 / 开发工具"]),
    # 这两个是立创 MRO/工业品入口，不在电子元器件目录里；
    # 保留左侧位置，右侧提示用「其他」自定义。
    ("工具 / 仪器仪表 / 耗材", []),
    ("工业品", []),
]

_LEAVES_BY_MAJOR = {major: leaves for major, leaves in CATEGORY_GROUPS}

_POPUP_STYLE = """
QFrame#categoryPopup {
    background: #ffffff;
    border: 1px solid #d7deea;
    border-radius: 8px;
}
QListWidget#categoryNav {
    background: #f5f6f8;
    border: none;
    border-right: 1px solid #e5eaf2;
    padding: 8px 6px;
    outline: none;
}
QListWidget#categoryNav::item {
    padding: 7px 10px;
    border-radius: 5px;
    color: #303846;
}
QListWidget#categoryNav::item:selected {
    background: #e8f0ff;
    color: #2f6fed;
    font-weight: 600;
}
QLabel#majorTitle {
    color: #1b2331;
    font-size: 15px;
    font-weight: 600;
    padding: 8px 2px 4px 2px;
}
QLabel#emptyGroup {
    color: #8b95a7;
    padding: 24px 10px;
}
QPushButton#leaf {
    border: none;
    background: transparent;
    color: #5b6475;
    text-align: left;
    padding: 5px 7px;
}
QPushButton#leaf:hover {
    color: #2f6fed;
    background: #f2f7ff;
    border-radius: 4px;
}
QPushButton#leafCurrent {
    border: none;
    background: #eef5ff;
    color: #2f6fed;
    font-weight: 600;
    text-align: left;
    padding: 5px 7px;
    border-radius: 4px;
}
QPushButton#otherButton {
    border: none;
    background: transparent;
    color: #5b6475;
    text-align: left;
    padding: 9px 16px;
}
QPushButton#otherButton:hover {
    color: #2f6fed;
    background: #f2f7ff;
}
"""

_FILTER_STYLE = """
QPushButton#majorTitle {
    border: none;
    background: transparent;
    color: #1b2331;
    font-size: 15px;
    font-weight: 600;
    text-align: left;
    padding: 8px 2px 4px 2px;
}
QPushButton#majorTitle:hover {
    color: #2f6fed;
}
QPushButton#majorTitleChecked {
    border: none;
    background: transparent;
    color: #2f6fed;
    font-size: 15px;
    font-weight: 600;
    text-align: left;
    padding: 8px 2px 4px 2px;
}
QPushButton#otherButtonCurrent {
    border: none;
    background: #eef5ff;
    color: #2f6fed;
    font-weight: 600;
    text-align: left;
    padding: 9px 16px;
    border-radius: 4px;
}
QPushButton#filterPrimary {
    border: none;
    border-radius: 5px;
    padding: 6px 18px;
    background: #2f6fed;
    color: #ffffff;
}
QPushButton#filterPrimary:hover {
    background: #245bd6;
}
QPushButton#filterButton {
    border: 1px solid #d7deea;
    border-radius: 5px;
    padding: 6px 14px;
    background: #ffffff;
    color: #303846;
}
QPushButton#filterButton:hover {
    border-color: #9db7e8;
}
"""


class CategoryPopup(QFrame):
    """点击名称后弹出的分类面板。"""

    selected = Signal(str)

    def __init__(self, current: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowFlags(Qt.Popup | Qt.FramelessWindowHint)
        self.setObjectName("categoryPopup")
        self.setFrameShape(QFrame.NoFrame)
        self._current = current or OTHER_NAME

        self.setStyleSheet(_POPUP_STYLE)

        self.nav = QListWidget()
        self.nav.setObjectName("categoryNav")
        self.nav.setFixedWidth(220)
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        for title, _majors in NAV_GROUPS:
            self.nav.addItem(title)
        self.nav.currentRowChanged.connect(self._show_group)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        nav_box = QVBoxLayout()
        nav_box.setContentsMargins(0, 0, 0, 0)
        nav_box.setSpacing(0)
        nav_box.addWidget(self.nav, 1)
        other = QPushButton("其他（自定义）")
        other.setObjectName("otherButton")
        other.setCursor(Qt.PointingHandCursor)
        other.clicked.connect(lambda: self._choose(OTHER_NAME))
        nav_box.addWidget(other)

        left = QWidget()
        left.setLayout(nav_box)
        left.setFixedWidth(220)

        body = QHBoxLayout(self)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(left)
        body.addWidget(self.scroll, 1)

        row = self._current_major()
        start = next(
            (i for i, (_title, majors) in enumerate(NAV_GROUPS) if row in majors),
            0,
        )
        self.nav.blockSignals(True)
        self.nav.setCurrentRow(start)
        self.nav.blockSignals(False)
        self._show_group(start)

    def _current_major(self) -> str:
        major, _minor = split_category(self._current)
        return major

    def _choose(self, name: str) -> None:
        self.selected.emit(name)
        self.close()

    def _show_group(self, index: int) -> None:
        if index < 0 or index >= len(NAV_GROUPS):
            return
        majors = NAV_GROUPS[index][1]
        content = QWidget()
        box = QVBoxLayout(content)
        box.setContentsMargins(18, 10, 18, 16)
        box.setSpacing(2)

        if not majors:
            empty = QLabel(
                "立创 MRO / 工业品分类不在电子元器件目录里，\n"
                "请用左下角「其他（自定义）」填写。"
            )
            empty.setObjectName("emptyGroup")
            empty.setWordWrap(True)
            box.addWidget(empty)
            box.addStretch(1)
        else:
            for major_name in majors:
                title = QLabel(f"{major_name}  ›")
                title.setObjectName("majorTitle")
                box.addWidget(title)
                grid = QGridLayout()
                grid.setContentsMargins(2, 0, 0, 4)
                grid.setHorizontalSpacing(4)
                grid.setVerticalSpacing(2)
                leaves = _LEAVES_BY_MAJOR.get(major_name, [])
                for i, leaf in enumerate(leaves):
                    button = QPushButton(leaf)
                    button.setObjectName(
                        "leafCurrent" if leaf == self._current else "leaf"
                    )
                    button.setCursor(Qt.PointingHandCursor)
                    button.setToolTip(leaf)
                    button.clicked.connect(
                        lambda _checked=False, name=leaf: self._choose(name)
                    )
                    grid.addWidget(button, i // 4, i % 4)
                box.addLayout(grid)
            box.addStretch(1)

        self.scroll.setWidget(content)


class CategoryPicker(QPushButton):
    """名称字段：显示当前小类，点击打开两级分类面板。"""

    nameChanged = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._name = OTHER_NAME
        self._popup: CategoryPopup | None = None
        self.setCursor(Qt.PointingHandCursor)
        self.setObjectName("categoryPicker")
        self.setStyleSheet(
            """
            QPushButton#categoryPicker {
                background: #ffffff;
                border: 1px solid #d7deea;
                border-radius: 5px;
                padding: 5px 9px;
                text-align: left;
                color: #1b2331;
            }
            QPushButton#categoryPicker:hover {
                border-color: #9db7e8;
            }
            QPushButton#categoryPicker:pressed {
                background: #f2f7ff;
            }
            """
        )
        self.clicked.connect(self._open)
        self.set_current_name(OTHER_NAME)

    def current_name(self) -> str:
        return self._name

    def set_current_name(self, name: str, emit: bool = False) -> None:
        self._name = (name or "").strip() or OTHER_NAME
        text = (
            "其他（自定义）"
            if self._name == OTHER_NAME
            else self._name
        )
        self.setText(f"{text}  ▾")
        self.setToolTip(text)
        if emit:
            self.nameChanged.emit(self._name)

    def _open(self) -> None:
        if self._popup is not None:
            self._popup.close()
            self._popup.deleteLater()
            self._popup = None
        pos = self.mapToGlobal(QPoint(0, self.height() + 2))
        self._popup = show_category_popup(self, self._name, pos, self._picked)

    def _picked(self, name: str) -> None:
        popup = self._popup
        self._popup = None
        self.set_current_name(name, emit=True)
        if popup is not None:
            popup.deleteLater()


def show_category_popup(
    parent: QWidget,
    current: str,
    global_pos: QPoint,
    on_selected,
) -> CategoryPopup:
    """在指定位置显示两级分类弹层，供格位对话框和识图确认页共用。"""
    popup = CategoryPopup(current, parent)
    popup.selected.connect(on_selected)
    popup.resize(1060, 620)
    screen = QApplication.screenAt(global_pos) or QApplication.primaryScreen()
    if screen is not None:
        area = screen.availableGeometry()
        width = min(1060, max(560, area.width() - 40))
        height = min(620, max(360, area.height() - 60))
        popup.resize(width, height)
        x = min(
            max(area.left() + 8, global_pos.x()),
            area.right() - popup.width() - 8,
        )
        y = global_pos.y()
        if y + popup.height() > area.bottom() - 8:
            y = global_pos.y() - popup.height() - 2
        popup.move(max(area.left() + 8, x), max(area.top() + 8, y))
    else:
        popup.move(global_pos)
    popup.show()
    return popup


class CategoryFilterPopup(QFrame):
    """筛选用的两级分类面板：与 CategoryPopup 同布局，可多选。

    大类标题点击整组选/销，左下「其他（自定义）」兜住不在 454 小类里的行
    （自定义名称或未填名称）。applied 发出 {"minors": set[str], "custom": bool}
    或 None（清除筛选）。
    """

    applied = Signal(object)

    def __init__(
        self,
        checked: set[str] | None,
        custom: bool,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setWindowFlags(Qt.Popup | Qt.FramelessWindowHint)
        self.setObjectName("categoryPopup")
        self.setFrameShape(QFrame.NoFrame)
        self.setStyleSheet(_POPUP_STYLE + _FILTER_STYLE)
        self._checked: set[str] = set(checked or ())
        self._custom = custom
        self._leaf_buttons: dict[str, QPushButton] = {}
        self._major_buttons: dict[str, QPushButton] = {}

        self.nav = QListWidget()
        self.nav.setObjectName("categoryNav")
        self.nav.setFixedWidth(220)
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        for title, _majors in NAV_GROUPS:
            self.nav.addItem(title)
        self.nav.currentRowChanged.connect(self._show_group)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        other = QPushButton("其他（自定义）")
        other.setObjectName("otherButtonCurrent" if custom else "otherButton")
        other.setCursor(Qt.PointingHandCursor)
        other.setToolTip("勾选后保留没有标准分类的行（自定义名称或未填名称）")
        other.clicked.connect(self._toggle_custom)
        self._other_button = other

        nav_box = QVBoxLayout()
        nav_box.setContentsMargins(0, 0, 0, 0)
        nav_box.setSpacing(0)
        nav_box.addWidget(self.nav, 1)
        nav_box.addWidget(other)

        left = QWidget()
        left.setLayout(nav_box)
        left.setFixedWidth(220)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(left)
        body.addWidget(self.scroll, 1)

        ok = QPushButton("确定")
        ok.setObjectName("filterPrimary")
        ok.setCursor(Qt.PointingHandCursor)
        ok.clicked.connect(self._confirm)
        clear = QPushButton("清除筛选")
        clear.setObjectName("filterButton")
        clear.setCursor(Qt.PointingHandCursor)
        clear.clicked.connect(self._clear)
        cancel = QPushButton("取消")
        cancel.setObjectName("filterButton")
        cancel.setCursor(Qt.PointingHandCursor)
        cancel.clicked.connect(self.close)

        footer = QHBoxLayout()
        footer.setContentsMargins(12, 8, 12, 12)
        footer.setSpacing(8)
        footer.addStretch(1)
        footer.addWidget(clear)
        footer.addWidget(cancel)
        footer.addWidget(ok)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addLayout(body, 1)
        layout.addLayout(footer)

        row = self._initial_group()
        self.nav.blockSignals(True)
        self.nav.setCurrentRow(row)
        self.nav.blockSignals(False)
        self._show_group(row)

    def _initial_group(self) -> int:
        for leaf in self._checked:
            for i, (_title, majors) in enumerate(NAV_GROUPS):
                if any(leaf in _LEAVES_BY_MAJOR.get(m, []) for m in majors):
                    return i
        return 0

    def _restyle(self, button: QPushButton, name: str) -> None:
        button.setObjectName(name)
        button.style().unpolish(button)
        button.style().polish(button)

    def _restyle_majors(self) -> None:
        for major, button in self._major_buttons.items():
            leaves = _LEAVES_BY_MAJOR.get(major, [])
            checked = bool(leaves) and all(leaf in self._checked for leaf in leaves)
            self._restyle(
                button, "majorTitleChecked" if checked else "majorTitle"
            )

    def _toggle_leaf(self, name: str) -> None:
        if name in self._checked:
            self._checked.discard(name)
        else:
            self._checked.add(name)
        button = self._leaf_buttons.get(name)
        if button is not None:
            self._restyle(button, "leafCurrent" if name in self._checked else "leaf")
        self._restyle_majors()

    def _toggle_major(self, major: str) -> None:
        leaves = _LEAVES_BY_MAJOR.get(major, [])
        if not leaves:
            return
        if all(leaf in self._checked for leaf in leaves):
            self._checked.difference_update(leaves)
        else:
            self._checked.update(leaves)
        for leaf in leaves:
            button = self._leaf_buttons.get(leaf)
            if button is not None:
                self._restyle(
                    button, "leafCurrent" if leaf in self._checked else "leaf"
                )
        self._restyle_majors()

    def _toggle_custom(self) -> None:
        self._custom = not self._custom
        self._restyle(
            self._other_button,
            "otherButtonCurrent" if self._custom else "otherButton",
        )

    def _show_group(self, index: int) -> None:
        if index < 0 or index >= len(NAV_GROUPS):
            return
        majors = NAV_GROUPS[index][1]
        self._leaf_buttons = {}
        self._major_buttons = {}
        content = QWidget()
        box = QVBoxLayout(content)
        box.setContentsMargins(18, 10, 18, 16)
        box.setSpacing(2)

        if not majors:
            empty = QLabel(
                "立创 MRO / 工业品分类不在电子元器件目录里，\n"
                "请勾选左下角「其他（自定义）」。"
            )
            empty.setObjectName("emptyGroup")
            empty.setWordWrap(True)
            box.addWidget(empty)
            box.addStretch(1)
        else:
            for major_name in majors:
                leaves = _LEAVES_BY_MAJOR.get(major_name, [])
                checked = bool(leaves) and all(
                    leaf in self._checked for leaf in leaves
                )
                title = QPushButton(f"{major_name}  ›")
                title.setObjectName(
                    "majorTitleChecked" if checked else "majorTitle"
                )
                title.setCursor(Qt.PointingHandCursor)
                title.setToolTip("点击全选 / 取消该大类下的所有小类")
                title.clicked.connect(
                    lambda _checked=False, m=major_name: self._toggle_major(m)
                )
                self._major_buttons[major_name] = title
                box.addWidget(title)
                grid = QGridLayout()
                grid.setContentsMargins(2, 0, 0, 4)
                grid.setHorizontalSpacing(4)
                grid.setVerticalSpacing(2)
                for i, leaf in enumerate(leaves):
                    button = QPushButton(leaf)
                    button.setObjectName(
                        "leafCurrent" if leaf in self._checked else "leaf"
                    )
                    button.setCursor(Qt.PointingHandCursor)
                    button.setToolTip(leaf)
                    button.clicked.connect(
                        lambda _checked=False, name=leaf: self._toggle_leaf(name)
                    )
                    self._leaf_buttons[leaf] = button
                    grid.addWidget(button, i // 4, i % 4)
                box.addLayout(grid)
            box.addStretch(1)

        self.scroll.setWidget(content)

    def _confirm(self) -> None:
        self.applied.emit({"minors": set(self._checked), "custom": self._custom})
        self.close()

    def _clear(self) -> None:
        self.applied.emit(None)
        self.close()


def show_category_filter_popup(
    parent: QWidget,
    checked: set[str] | None,
    custom: bool,
    global_pos: QPoint,
    on_selected,
) -> CategoryFilterPopup:
    """在指定位置显示两级分类筛选面板（库存查询列筛选用）。"""
    popup = CategoryFilterPopup(checked, custom, parent)
    popup.applied.connect(on_selected)
    popup.resize(1060, 620)
    screen = QApplication.screenAt(global_pos) or QApplication.primaryScreen()
    if screen is not None:
        area = screen.availableGeometry()
        width = min(1060, max(560, area.width() - 40))
        height = min(620, max(360, area.height() - 60))
        popup.resize(width, height)
        x = min(
            max(area.left() + 8, global_pos.x()),
            area.right() - popup.width() - 8,
        )
        y = global_pos.y()
        if y + popup.height() > area.bottom() - 8:
            y = global_pos.y() - popup.height() - 2
        popup.move(max(area.left() + 8, x), max(area.top() + 8, y))
    else:
        popup.move(global_pos)
    popup.show()
    return popup
