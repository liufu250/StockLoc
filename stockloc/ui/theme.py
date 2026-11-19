"""电脑端统一设计令牌与全局样式（QSS）。

所有页面的颜色、圆角、间距都从这里取；不要在页面里再写死色值。
``main.apply_theme`` 只负责把这里的 QSS / 调色板装到 QApplication 上。
"""

from __future__ import annotations

import sys

# ---------------- 字体 ----------------
FONT_FAMILY = "Microsoft YaHei UI" if sys.platform == "win32" else "PingFang SC"
FONT_SIZE_PT = 9.5
FONT_SIZE_SMALL_PT = 8.5

# ---------------- 颜色 ----------------
BG = "#f4f6fa"  # 窗口底
SURFACE = "#ffffff"  # 卡片 / 输入框
SURFACE_SOFT = "#f7f9fc"  # 次级底（状态栏、分段控件底槽）
SURFACE_HOVER = "#eef3fb"
BORDER = "#e4e9f1"
BORDER_STRONG = "#d5dde8"
TEXT = "#1a2231"
TEXT_MUTED = "#6b7688"
TEXT_FAINT = "#9aa4b4"
ACCENT = "#2f6fed"
ACCENT_HOVER = "#2460d8"
ACCENT_PRESSED = "#1e54c2"
ACCENT_SOFT = "#eaf1fe"
ACCENT_LINE = "#c8dafd"
OK = "#15803d"
OK_SOFT = "#e9f8ef"
WARN = "#a86100"
WARN_SOFT = "#fff6e6"
DANGER = "#cf342f"
DANGER_SOFT = "#fdeceb"

# 表格 / 网格
ROW_HEIGHT = 32
HEADER_HEIGHT = 34

# ---------------- 尺寸 ----------------
RADIUS = 12
RADIUS_SM = 8
GAP = 10
PAD = 16


def _font_qss() -> str:
    return f'"{FONT_FAMILY}"'


def app_qss(font_family: str | None = None) -> str:
    """整窗 QSS。``font_family`` 用来在 macOS 上换 PingFang SC。"""
    family = _font_qss() if not font_family else f'"{font_family}"'
    return f"""
/* ---------------- 基础 ---------------- */
QWidget {{
    font-family: {family};
    font-size: {FONT_SIZE_PT}pt;
    color: {TEXT};
}}
QMainWindow, QDialog {{ background: {BG}; }}
QToolTip {{
    background: {SURFACE};
    color: {TEXT};
    border: 1px solid {BORDER_STRONG};
    border-radius: {RADIUS_SM}px;
    padding: 6px 9px;
}}

/* ---------------- 文字层级 ---------------- */
QLabel#hint {{ color: {TEXT_MUTED}; font-size: {FONT_SIZE_SMALL_PT}pt; }}
QLabel#faint {{ color: {TEXT_FAINT}; font-size: {FONT_SIZE_SMALL_PT}pt; }}
QLabel#section {{ font-size: 11pt; font-weight: 600; color: {TEXT}; }}
QLabel#summary {{ font-size: 10.5pt; font-weight: 600; color: {TEXT}; }}
QLabel#warn {{
    color: {WARN}; background: {WARN_SOFT};
    border: 1px solid #f3e2c4; border-radius: {RADIUS_SM}px; padding: 8px 12px;
}}
QLabel#badge {{
    color: {ACCENT}; background: {ACCENT_SOFT};
    border-radius: 9px; padding: 2px 9px; font-size: {FONT_SIZE_SMALL_PT}pt;
}}
QLabel#chip {{
    color: {TEXT_MUTED}; background: {SURFACE_SOFT};
    border: 1px solid {BORDER}; border-radius: 11px; padding: 3px 10px;
}}

/* ---------------- 顶栏 / 自绘标题栏 ---------------- */
/* 顶栏是窗口自己的标题栏（见 ui/titlebar.py 的 TitleBar），底和分隔线由 paintEvent 画。 */
QFrame#topBar {{
    background: {SURFACE};
    border: none;
}}
QLabel#brandTitle {{ font-size: 11.5pt; font-weight: 600; color: {TEXT}; }}
QLabel#brandSub {{ color: {TEXT_FAINT}; font-size: {FONT_SIZE_SMALL_PT}pt; }}
QFrame#titleSep {{ background: {BORDER}; border: none; }}

/* 导航：浅底槽里一排胶囊，选中项浮成白色块 */
QFrame#navTrack {{
    background: #eef2f8;
    border: 1px solid #e6ecf4;
    border-radius: 12px;
}}
QPushButton#navButton {{
    background: transparent; border: 1px solid transparent;
    border-radius: 9px; padding: 5px 12px;
    color: {TEXT_MUTED}; font-weight: 500;
}}
QPushButton#navButton:hover {{ background: #e3eaf5; color: {TEXT}; }}
QPushButton#navButton:checked {{
    background: {SURFACE}; color: {TEXT}; font-weight: 600;
    border: 1px solid {BORDER_STRONG};
}}
QPushButton#navButton:checked:hover {{ background: {SURFACE}; color: {TEXT}; }}
QPushButton#navButton:disabled {{ color: {TEXT_FAINT}; }}

/* 顶栏右侧的小胶囊（教程、打印机） */
QPushButton#ghost {{
    background: {SURFACE_SOFT}; border: 1px solid {BORDER};
    border-radius: {RADIUS_SM}px; padding: 4px 11px; color: {TEXT_MUTED};
}}
QPushButton#ghost:hover {{ background: {SURFACE_HOVER}; color: {TEXT}; }}
QToolButton#menuButton {{
    background: transparent; border: 1px solid transparent;
    border-radius: {RADIUS_SM}px; padding: 4px 9px; color: {TEXT_MUTED};
    font-size: 11pt;
}}
QToolButton#menuButton:hover {{ background: {SURFACE_HOVER}; color: {TEXT}; }}
QToolButton#menuButton::menu-indicator {{ image: none; width: 0; }}

/* 自绘窗口按钮：自己画的 1px 图标，悬停按 Windows 11 的规矩变灰、关闭变红 */
QToolButton#captionButton {{
    background: transparent; border: 0; border-radius: 6px;
}}
QToolButton#captionButton:hover {{ background: #eaeff7; }}
QToolButton#captionButton:pressed {{ background: #dde5f1; }}
QToolButton#captionButton[caption="close"]:hover {{ background: #e81123; }}
QToolButton#captionButton[caption="close"]:pressed {{ background: #c50f1f; }}

/* 行内二选一（已匹配 / 需要采购） */
QFrame#segBox {{
    background: #eef2f8;
    border-radius: {RADIUS_SM}px;
}}
QPushButton#segBtn {{
    border: 0;
    border-radius: 6px;
    padding: 4px 14px;
    color: {TEXT_MUTED};
    background: transparent;
}}
QPushButton#segBtn:hover {{ background: {SURFACE_HOVER}; }}
QPushButton#segBtn:checked {{
    background: {SURFACE};
    color: {TEXT};
    font-weight: 600;
}}

/* ---------------- 输入 ---------------- */
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QTextEdit {{
    background: {SURFACE};
    border: 1px solid {BORDER_STRONG};
    border-radius: {RADIUS_SM}px;
    padding: 6px 9px;
    selection-background-color: {ACCENT};
    selection-color: #ffffff;
}}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{ min-height: 20px; }}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus,
QPlainTextEdit:focus, QTextEdit:focus {{
    border: 1px solid {ACCENT};
}}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled,
QPlainTextEdit:disabled {{
    color: {TEXT_FAINT}; background: {SURFACE_SOFT}; border-color: {BORDER};
}}
QComboBox::drop-down {{
    subcontrol-origin: padding; subcontrol-position: center right;
    border: none; width: 20px;
}}
QComboBox QAbstractItemView {{
    background: {SURFACE}; border: 1px solid {BORDER_STRONG};
    border-radius: {RADIUS_SM}px; padding: 4px; outline: none;
    selection-background-color: {ACCENT_SOFT};
    selection-color: {TEXT};
}}
QSpinBox::up-button, QDoubleSpinBox::up-button,
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    background: transparent; border: none; width: 16px;
}}

/* ---------------- 按钮 ---------------- */
QPushButton {{
    background: {SURFACE};
    border: 1px solid {BORDER_STRONG};
    border-radius: {RADIUS_SM}px;
    padding: 6px 14px;
    color: {TEXT};
}}
QPushButton:hover {{ background: {SURFACE_HOVER}; border-color: {ACCENT_LINE}; }}
QPushButton:pressed {{ background: #e2ecfe; }}
QPushButton:disabled {{
    color: {TEXT_FAINT}; background: {SURFACE_SOFT}; border-color: {BORDER};
}}
QPushButton:default {{ border-color: {ACCENT}; }}
QPushButton#accent {{
    background: {ACCENT}; color: #ffffff;
    border: 1px solid {ACCENT}; font-weight: 600;
}}
QPushButton#accent:hover {{ background: {ACCENT_HOVER}; border-color: {ACCENT_HOVER}; }}
QPushButton#accent:pressed {{ background: {ACCENT_PRESSED}; }}
QPushButton#accent:disabled {{
    background: #b9cdf5; border-color: #b9cdf5; color: #ffffff;
}}
QPushButton#danger {{ color: {DANGER}; }}
QPushButton#danger:hover {{ background: {DANGER_SOFT}; border-color: #f0bdbb; }}
QPushButton#flat {{
    background: transparent; border: none; color: {ACCENT}; padding: 5px 8px;
}}
QPushButton#flat:hover {{ background: {ACCENT_SOFT}; }}

/* ---------------- 表格 / 树 ---------------- */
QTableWidget, QTableView, QTreeWidget, QTreeView, QListWidget {{
    background: {SURFACE};
    border: 1px solid {BORDER};
    border-radius: {RADIUS}px;
    gridline-color: transparent;
    alternate-background-color: {SURFACE_SOFT};
    outline: none;
}}
QTableWidget::item, QListView::item, QTreeWidget::item {{
    padding: 0 8px;
    border: none;
}}
QTableWidget::item:selected, QTreeWidget::item:selected, QListView::item:selected {{
    background: {ACCENT_SOFT};
    color: {TEXT};
}}
QTableWidget::item:hover, QTreeWidget::item:hover {{ background: #f2f6fd; }}
QHeaderView {{ background: {SURFACE}; border: none; }}
QHeaderView::section {{
    background: {SURFACE_SOFT};
    border: 0;
    border-bottom: 1px solid {BORDER};
    padding: 0 8px;
    min-height: {HEADER_HEIGHT}px;
    font-weight: 600;
    color: {TEXT_MUTED};
}}
QHeaderView::section:hover {{ background: {SURFACE_HOVER}; }}
QTableCornerButton::section {{ background: {SURFACE_SOFT}; border: 0; }}

/* ---------------- 滚动条 ---------------- */
QScrollBar:vertical {{
    background: transparent; width: 10px; margin: 2px;
}}QScrollBar::handle:vertical {{
    background: #ccd5e3; border-radius: 4px; min-height: 28px;
}}
QScrollBar::handle:vertical:hover {{ background: #aeb9cb; }}
QScrollBar:horizontal {{
    background: transparent; height: 10px; margin: 2px;
}}
QScrollBar::handle:horizontal {{
    background: #ccd5e3; border-radius: 4px; min-width: 28px;
}}
QScrollBar::handle:horizontal:hover {{ background: #aeb9cb; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QAbstractScrollArea::corner {{ background: {SURFACE}; border: none; }}

/* ---------------- 页签（新外壳用它做导航时也一样） ---------------- */
QTabWidget::pane {{ border: none; background: transparent; }}
QTabWidget::tab-bar {{ left: 0; }}
QTabBar {{ background: transparent; }}
QTabBar::tab {{
    background: transparent; color: {TEXT_MUTED};
    padding: 6px 13px; margin: 0 2px; border-radius: {RADIUS_SM}px;
}}
QTabBar::tab:selected {{
    background: {ACCENT_SOFT}; color: {ACCENT}; font-weight: 600;
}}
QTabBar::tab:hover {{ background: {SURFACE_HOVER}; }}

/* ---------------- 菜单 / 状态栏 ---------------- */
QMenuBar {{
    background: {SURFACE}; color: {TEXT_MUTED};
    border-bottom: 1px solid {BORDER};
    padding: 2px 6px;
}}
QMenuBar::item {{
    background: transparent; padding: 5px 10px; border-radius: 6px;
}}
QMenuBar::item:selected {{ background: {SURFACE_HOVER}; color: {TEXT}; }}
QMenu {{
    background: {SURFACE}; border: 1px solid {BORDER_STRONG};
    border-radius: {RADIUS_SM}px; padding: 6px;
}}
QMenu::item {{ padding: 7px 20px; border-radius: 6px; color: {TEXT}; }}
QMenu::item:selected {{ background: {ACCENT_SOFT}; color: {ACCENT}; }}
QMenu::separator {{ height: 1px; background: {BORDER}; margin: 5px 8px; }}

QStatusBar {{
    background: {SURFACE}; color: {TEXT_MUTED};
    border-top: 1px solid {BORDER};
}}
QStatusBar::item {{ border: none; }}

/* ---------------- 其它控件 ---------------- */
QCheckBox, QRadioButton {{ spacing: 7px; color: {TEXT}; }}
QCheckBox::indicator, QRadioButton::indicator {{
    width: 15px; height: 15px;
    border: 1px solid {BORDER_STRONG}; border-radius: 4px;
    background: {SURFACE};
}}
QCheckBox::indicator:checked, QRadioButton::indicator:checked {{
    background: {ACCENT}; border-color: {ACCENT};
}}
QCheckBox::indicator:hover, QRadioButton::indicator:hover {{
    border-color: {ACCENT};
}}
QProgressBar {{
    background: {SURFACE_SOFT}; border: 1px solid {BORDER};
    border-radius: 6px; min-height: 12px; max-height: 12px;
    text-align: center; color: {TEXT_MUTED};
}}
QProgressBar::chunk {{
    background: {ACCENT}; border-radius: 6px;
}}
QSplitter::handle {{ background: transparent; }}
QSplitter::handle:horizontal {{ width: 10px; }}
QSplitter::handle:vertical {{ height: 10px; }}
QGroupBox {{
    border: 1px solid {BORDER}; border-radius: {RADIUS}px;
    margin-top: 14px; padding: 14px 12px 10px 12px;
    font-weight: 600; color: {TEXT};
}}
QGroupBox::title {{
    subcontrol-origin: margin; left: 12px; padding: 0 4px;
    color: {TEXT_MUTED};
}}
QFrame#card {{
    background: {SURFACE}; border: 1px solid {BORDER};
    border-radius: {RADIUS}px;
}}
/* 板子库卡片 */
QFrame#boardCard {{
    background: {SURFACE};
    border: 1px solid {BORDER};
    border-radius: {RADIUS}px;
}}
QFrame#boardCard:hover {{ border-color: {ACCENT_LINE}; background: {SURFACE_HOVER}; }}
QFrame#boardCard[selected="true"] {{
    border: 1px solid {ACCENT};
    background: {ACCENT_SOFT};
}}
QLabel#boardName {{ font-size: 11pt; font-weight: 600; color: {TEXT}; }}
QLabel#boardMeta {{ color: {TEXT_MUTED}; font-size: {FONT_SIZE_SMALL_PT}pt; }}
QLabel#boardTag {{
    color: {TEXT_MUTED};
    background: {SURFACE_SOFT};
    border-radius: 6px;
    padding: 1px 6px;
    font-size: {FONT_SIZE_SMALL_PT}pt;
}}
QToolButton#boardMenu {{
    border: 0; background: transparent; color: {TEXT_FAINT};
    padding: 0 2px; border-radius: 6px;
}}
QToolButton#boardMenu:hover {{ background: {SURFACE_SOFT}; color: {TEXT}; }}
QFrame#hsep {{ background: {BORDER}; max-height: 1px; border: none; }}
"""


def card_object(widget) -> None:
    """把控件标成卡片（QSS 里 ``QFrame#card``）。"""
    widget.setObjectName("card")


# 供页面引用的常量（避免页面里再抄一遍色值）
C_ACCENT = ACCENT
C_OK = OK
C_WARN = WARN
C_DANGER = DANGER
C_MUTED = TEXT_MUTED
C_PENDING = ACCENT
