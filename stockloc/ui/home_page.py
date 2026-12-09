"""首页：装配台——挑几块板并排显示，每张板卡上就是它从备料到焊完的四步。

已经没有左边的侧栏了：整页就是卡片网格。

* **第一张是「+」卡片**：点开「板子库」挑一块板放到首页。
* **每块板一张一样大的卡**：板图 + 名字 + 数量 + 四步。卡头右边「⋯」里是
  文件（3D版图 / BOM / 制版 / 坐标，能上传也能拖进来）、装配完成、装配重置；
  「✕」只把这块板从首页移走（档案和库存都不动）。
* **四步每步一行**：编号 / 标题 / 数字，行尾「✓」打勾、「↗」跳到那一页；
  **双击这一行**打开详细页，列出这一步要准备的元件盒（页底「取消跳转 / 跳转」）。

数字每次都现算（见 ``stockloc/assembly.py``），所以库位图里入了一盒料、待入库
里到了一批货，回到首页就能看到数字跟着变。打勾和「装配完成」写在板子档案里，
跟着板子一起同步。
"""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QRectF, QSettings, QSize, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import assembly, board_files
from ..store import BomBoard, Store, fmt_qty
from . import theme
from .bom_library import BoardThumb, FlowLayout, board_image
from .panels import hairline, page_layout

STEP_HINTS = {
    "prepare": "导入这块板的 BOM，看得出缺什么",
    "buy": "缺口带到待购买，比价下单",
    "pending": "到货了进待入库，再上架进盒子",
    "boxes": "照着元件盒把料备出来",
    "weld": "对着 3D / 位号表焊，勾选自动扣库存",
}
CARD_WIDTH = 356
CARD_HEIGHT = 312
CHIP_LIMIT = 5  # 详细页里一个盒子最多排几个格位，多了写「+N」
FILE_HINT = "点「上传…」或把文件拖到对应的那一行"
NONE_MARK = "none"  # QSettings 里记「一块板都不摆」的哨兵（空串表示还没挑过 = 全摆）


def _settings() -> QSettings:
    """首页记的「摆了哪几块板 / 当前看哪块」。

    默认走系统设置（Windows 注册表）。设了 ``STOCKLOC_SETTINGS_DIR`` 就写到那个目录下的
    ``home.ini``：测试、出图脚本用它，绝不碰用户真实的「首页摆了哪几块板」。
    """
    folder = os.environ.get("STOCKLOC_SETTINGS_DIR", "").strip()
    if folder:
        try:
            Path(folder).mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        return QSettings(str(Path(folder) / "home.ini"), QSettings.Format.IniFormat)
    return QSettings("stockloc", "home")


def home_board_ids() -> list[int] | None:
    """首页摆着哪几块板：``None`` = 还没挑过（全都算），``[]`` = 一块都不摆。

    别的页（待购买、备料）也要「跟着首页」，都从这里读，别再各写一份解析。
    """
    raw = _settings().value("shown", "")
    text = raw if isinstance(raw, str) else ""
    text = text.strip()
    if not text:
        return None
    if text == NONE_MARK:
        return []
    ids: list[int] = []
    for part in text.split(","):
        try:
            value = int(part.strip())
        except ValueError:
            continue
        if value > 0 and value not in ids:
            ids.append(value)
    return ids


def _kb(size: int) -> str:
    """文件大小的人话（文件行那几行字用）。"""
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB"
    if size >= 1024:
        return f"{size // 1024} KB"
    return f"{size} B"


class BoardPreview(QWidget):
    """预览一块板的板图：有图整块铺进来，没图就画虚线占位并说明为什么没有。"""

    HEIGHT = 132

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._pix = None
        self._image = None
        self._hint = "还没有板图"
        self.setFixedHeight(self.HEIGHT)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_image(self, image: QImage | None, hint: str) -> bool:
        self._image = image if image is not None and not image.isNull() else None
        self._pix = QPixmap.fromImage(self._image) if self._image is not None else None
        self._hint = hint
        self.update()
        return self._pix is not None

    def has_image(self) -> bool:
        return self._pix is not None

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )
        rect = QRectF(self.rect())
        clip = QPainterPath()
        clip.setFillRule(Qt.FillRule.WindingFill)
        clip.addRoundedRect(rect, 10, 10)
        clip.addRect(QRectF(0, 10, rect.width(), rect.height() - 10))
        painter.setClipPath(clip)
        if self._pix is None:
            painter.fillRect(rect, QColor(theme.SURFACE_SOFT))
            painter.setPen(QColor(theme.BORDER_STRONG))
            painter.drawRoundedRect(rect.adjusted(6, 6, -6, -6), 7, 7)
            painter.setPen(QColor(theme.TEXT_FAINT))
            font = painter.font()
            font.setPointSizeF(8.5)
            painter.setFont(font)
            painter.drawText(
                rect.adjusted(14, 8, -14, -8),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                self._hint,
            )
            painter.end()
            return
        painter.fillRect(rect, QColor("#eef2f8"))
        scaled = self._pix.scaled(
            self.size(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        painter.drawPixmap(
            (self.width() - scaled.width()) // 2,
            (self.height() - scaled.height()) // 2,
            scaled,
        )
        painter.end()


class StepBadge(QLabel):
    """步骤的小圆形编号：做完了变成绿底对勾。"""

    def __init__(self, number: int, parent: QWidget | None = None, size: int = 22):
        super().__init__(str(number), parent)
        self.setObjectName("stepBadge")
        self.setProperty("done", "0")
        self.setProperty("number", str(number))
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFixedSize(size, size)

    def set_done(self, done: bool) -> None:
        self.setText("✓" if done else str(self.property("number") or ""))
        self.setProperty("done", "1" if done else "0")
        self.style().unpolish(self)
        self.style().polish(self)


class MiniStep(QFrame):
    """卡片里的一步：编号、标题、数字，行尾「✓」打勾 + 「↗」跳转。

    **双击这一行**发出 ``detailRequested``：打开详细页，列出这一步要准备的元件盒。
    """

    jumpRequested = Signal(str)  # 点「↗」→ 跳到这一页
    markRequested = Signal(str)  # 点「✓」→ 标完成 / 取消
    detailRequested = Signal(str)  # 双击这一行 → 详细页

    def __init__(self, key: str, title: str, number: int, parent: QWidget | None = None):
        super().__init__(parent)
        self.key = key
        self.view: assembly.StepView | None = None
        self.setObjectName("miniStep")
        self.setProperty("done", "0")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self.badge = StepBadge(number, self)
        self.title = QLabel(title)
        self.title.setObjectName("miniStepTitle")
        self.text = QLabel("—")
        self.text.setObjectName("miniStepText")
        self.text.setWordWrap(False)
        self.text.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

        self.toggle = QToolButton(self)
        self.toggle.setObjectName("stepToggle")
        self.toggle.setText("")
        self.toggle.setCheckable(True)
        self.toggle.setToolTip("这一步做完了：打勾留个记录（也可以先做后面的步骤）")
        self.toggle.clicked.connect(lambda: self.markRequested.emit(self.key))
        self.jump = QToolButton(self)
        self.jump.setObjectName("stepJump")
        self.jump.setText("↗")
        self.jump.setToolTip(f"跳到这一页：{STEP_HINTS.get(key, '')}")
        self.jump.clicked.connect(lambda: self.jumpRequested.emit(self.key))

        layout = QHBoxLayout(self)
        layout.setContentsMargins(7, 2, 4, 2)
        layout.setSpacing(6)
        layout.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.title, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.text, 1, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.toggle, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.jump, 0, Qt.AlignmentFlag.AlignVCenter)

    def set_view(self, view: assembly.StepView, number: int) -> None:
        self.view = view
        self.badge.set_done(view.done)
        self.setProperty("done", "1" if view.done else "0")
        # 焊接那一步做完就只写「已完成」（数量在 tooltip 里还看得到）
        shown = "已完成" if (self.key == "weld" and view.done) else view.text
        self.text.setText(shown)
        tooltip = f"{view.title}：{view.text}"
        if view.detail:
            tooltip += f"\n{view.detail}"
        tooltip += (
            "\n点「✓」标完成，点「↗」跳到这一页，"
            "双击这一行看这一步要准备哪些元件盒"
        )
        self.text.setToolTip(tooltip)
        self.setToolTip(tooltip)
        self.toggle.setChecked(view.marked)
        self.toggle.setText("✓" if view.marked else "")
        self.toggle.setProperty("done", "1" if view.done else "0")
        for widget in (self.toggle, self.jump, self):
            widget.style().unpolish(widget)
            widget.style().polish(widget)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self.detailRequested.emit(self.key)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class CellChip(QPushButton):
    """元件盒里的一个格位：点了跳到库位图那一格。"""

    def __init__(self, cell: assembly.Cell, parent: QWidget | None = None):
        super().__init__(cell.label, parent)
        self.cell = cell
        self.setObjectName("cellChip")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        tip = f"{cell.pn or '空'}\n{cell.label}"
        if cell.qty is not None:
            tip += f"\n库存 {fmt_qty(cell.qty)}"
        self.setToolTip(tip + "\n点一下跳到库位图这一格")


class FlowHost(QWidget):
    """按宽度自动换行的格子容器（格位小按钮用它，窄了自动折行）。"""

    def __init__(self, spacing: int = 3, parent: QWidget | None = None):
        super().__init__(parent)
        self.flow = FlowLayout(self, margin=0, spacing=spacing)
        policy = QSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def add(self, widget: QWidget) -> QWidget:
        self.flow.addWidget(widget)
        return widget

    def hasHeightForWidth(self) -> bool:  # noqa: N802 - Qt 命名
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802 - Qt 命名
        return self.flow.heightForWidth(width)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        return QSize(0, self.flow.heightForWidth(max(self.width(), 40)))


class BoxRow(QFrame):
    """一个元件盒：盒名、几格几种料，后面跟一排格位小按钮（按宽度换行）。"""

    locateRequested = Signal(int, int, int)
    boxRequested = Signal(int)

    def __init__(
        self,
        need: assembly.BoxNeed,
        parent: QWidget | None = None,
        limit: int = CHIP_LIMIT,
    ):
        super().__init__(parent)
        self.need = need
        self.setObjectName("boxRow")

        name = QPushButton(need.box)
        name.setObjectName("boxName")
        name.setCursor(Qt.CursorShape.PointingHandCursor)
        name.setToolTip(f"去库位图看「{need.box}」")
        name.clicked.connect(lambda: self.boxRequested.emit(need.box_id))
        meta = QLabel(need.text)
        meta.setObjectName("boxMeta")

        self.chips_host = FlowHost(3, self)
        for cell in need.cells[:limit]:
            chip = CellChip(cell, self.chips_host)
            chip.clicked.connect(self._emit_cell)
            self.chips_host.add(chip)
        rest = len(need.cells) - limit
        if rest > 0:
            more = QLabel(f"+{rest}")
            more.setObjectName("boxMeta")
            more.setToolTip("还有 %d 个格位（都在这个盒子里）" % rest)
            self.chips_host.add(more)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(9, 5, 9, 5)
        layout.setSpacing(8)
        top = QVBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(0)
        top.addWidget(name, 0, Qt.AlignmentFlag.AlignLeft)
        top.addWidget(meta)
        top.addStretch(1)
        layout.addLayout(top, 0)
        layout.addWidget(self.chips_host, 1)

    def _emit_cell(self) -> None:
        chip = self.sender()
        cell = getattr(chip, "cell", None)
        if cell is not None:
            self.locateRequested.emit(cell.box_id, cell.row, cell.col)


class AddCard(QFrame):
    """第一张卡：一个「+」，点开板子库挑一块板加进来。"""

    addRequested = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("addCard")
        self.setFixedSize(CARD_WIDTH, CARD_HEIGHT)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("从板子库挑一块板放到首页")

        plus = QLabel("+")
        plus.setObjectName("addPlus")
        plus.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title = QLabel("从板子库选一块板子")
        title.setObjectName("addTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint = QLabel("备料页导入的 BOM、焊接页读到的板\n都会进板子库")
        hint.setObjectName("hint")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 24, 14, 24)
        layout.setSpacing(6)
        layout.addStretch(1)
        layout.addWidget(plus)
        layout.addWidget(title)
        layout.addWidget(hint)
        layout.addStretch(1)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self.addRequested.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class StepDetailDialog(QDialog):
    """双击某一步打开的详细页：这一步要准备哪些元件盒（带跳转 / 取消）。"""

    #: 关闭后由调用方读：0 = 取消，1 = 跳这一步 / 某个盒子，2 = 跳某个格位
    action = 0
    target: tuple[int, int, int] | None = None

    def __init__(
        self,
        board: BomBoard,
        plan: assembly.Plan,
        step: str,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        title_text = assembly.STEP_TITLES.get(step, step)
        self.setWindowTitle(f"{board.name} · {title_text}")
        self.resize(620, 480)
        self.action = 0
        self.target = None

        title = QLabel(title_text)
        title.setObjectName("section")
        self.summary = QLabel(self._summary(plan, step))
        self.summary.setObjectName("hint")
        self.summary.setWordWrap(True)

        head_text = QVBoxLayout()
        head_text.setContentsMargins(0, 0, 0, 0)
        head_text.setSpacing(2)
        head_text.addWidget(title)
        head_text.addWidget(self.summary)

        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(6)
        self._fill(plan, step)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(self.body)
        scroll.viewport().setAutoFillBackground(False)
        self.body.setAutoFillBackground(False)

        self.cancel_btn = QPushButton("取消跳转")
        self.cancel_btn.setToolTip("留在首页，不跳转")
        self.cancel_btn.clicked.connect(lambda: self._done(0))

        foot = QHBoxLayout()
        foot.setContentsMargins(0, 0, 0, 0)
        foot.setSpacing(8)
        foot.addWidget(self.cancel_btn)
        foot.addStretch(1)
        self.jump_btn = QPushButton(f"跳转到「{title_text}」")
        self.jump_btn.setObjectName("accent")
        self.jump_btn.setToolTip(STEP_HINTS.get(step, ""))
        self.jump_btn.clicked.connect(lambda: self._done(1))
        foot.addWidget(self.jump_btn)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(10)
        layout.addLayout(head_text)
        layout.addWidget(hairline(self))
        layout.addWidget(scroll, 1)
        layout.addLayout(foot)

    @staticmethod
    def _summary(plan: assembly.Plan, step: str) -> str:
        if plan is None or plan.empty:
            return "这份档案里没有可焊的物料行。"
        views = plan.steps({})
        index = assembly.STEP_KEYS.index(step) if step in assembly.STEP_KEYS else 0
        view = views[index] if views else None
        text = view.text if view else ""
        if step == "boxes":
            extra = (
                f"共 {plan.box_count} 个盒子、{plan.cell_count} 个格位。"
                "点盒名去库位图看整个盒子，点格位跳到那一格。"
            )
            return f"{text}\n{extra}"
        if step == "weld":
            extra = "焊的时候对着元件位置表勾「已焊接」，库存会自动扣。"
            return f"{text}\n{extra}"
        if step == "prepare":
            extra = "缺口和齐套都在备料页算；这里只是把结果列出来。"
            return f"{text}\n{extra}"
        return f"{text}\n待入库里还缺的料会列在待入库页。"

    def _fill(self, plan: assembly.Plan, step: str) -> None:
        if plan is None or plan.empty:
            empty = QLabel("这块板还没有物料行：先在备料页导入 BOM，或在焊接页打开它。")
            empty.setObjectName("hint")
            empty.setWordWrap(True)
            self.body_layout.addWidget(empty)
            self.body_layout.addStretch(1)
            return
        if plan.boxes:
            heading = QLabel("要准备的元件盒")
            heading.setObjectName("cardSection")
            self.body_layout.addWidget(heading)
            for need in plan.boxes:
                row = BoxRow(need, self.body, limit=20)
                row.boxRequested.connect(self._jump_box)
                row.locateRequested.connect(self._jump_cell)
                self.body_layout.addWidget(row)
        else:
            empty = QLabel(
                "还没对上库位：去焊接页载入这块板，匹配到库存后这里就会列出要拿哪些盒子。"
            )
            empty.setObjectName("hint")
            empty.setWordWrap(True)
            self.body_layout.addWidget(empty)

        # 这一步的物料清单：缺的排前面，待入库 / 备料两页要对的就是这些
        if plan.lines:
            heading = QLabel("物料（缺口优先）")
            heading.setObjectName("cardSection")
            self.body_layout.addSpacing(4)
            self.body_layout.addWidget(heading)
            ordered = sorted(plan.lines, key=lambda line: (line.covered, line.pn))
            for line in ordered[:24]:
                self.body_layout.addWidget(self._line_row(line))
            if len(ordered) > 24:
                more = QLabel(f"还有 {len(ordered) - 24} 行…")
                more.setObjectName("hint")
                self.body_layout.addWidget(more)
        self.body_layout.addStretch(1)

    def _line_row(self, line: assembly.Line) -> QWidget:
        holder = QFrame()
        holder.setObjectName("boxRow")
        name = QLabel(line.pn or "（未命名）")
        name.setObjectName("miniStepTitle")
        need = QLabel(f"要 {fmt_qty(line.need)} · 库存 {fmt_qty(line.have)}")
        need.setObjectName("boxMeta")
        if line.pending:
            need.setText(need.text() + f" · 待入库 {fmt_qty(line.pending)}")
        state = QLabel("齐套" if line.covered else f"缺 {fmt_qty(line.short)}")
        state.setObjectName("badge" if line.covered else "warnBadge")
        layout = QHBoxLayout(holder)
        layout.setContentsMargins(9, 4, 9, 4)
        layout.setSpacing(8)
        layout.addWidget(name, 0)
        layout.addWidget(need, 1)
        layout.addWidget(state, 0)
        return holder

    def _jump_cell(self, box_id: int, row: int, col: int) -> None:
        self.action = 2
        self.target = (int(box_id), int(row), int(col))
        self.accept()

    def _jump_box(self, box_id: int) -> None:
        self.action = 1
        self.target = (int(box_id), -1, -1)
        self.accept()

    def _done(self, action: int) -> None:
        self.action = action
        if action == 0:
            self.reject()
            return
        self.accept()


class FileRow(QFrame):
    """文件面板的一行：角色名、现在有什么、「上传…」、「⋯」；也是个拖放目标。"""

    picked = Signal(str)  # 点「上传…」
    dropped = Signal(str, str)  # 角色, 文件路径
    moreRequested = Signal(str)

    def __init__(self, role: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.role = role
        self.setObjectName("fileRow")
        self.setAcceptDrops(True)
        item = board_files.info(role)

        self.name = QLabel(item.short)
        self.name.setObjectName("fileRole")
        self.name.setFixedWidth(52)
        self.name.setToolTip(item.label + "\n" + item.tip)
        self.value = QLabel("还没有")
        self.value.setObjectName("fileValue")
        self.value.setWordWrap(False)
        self.value.setMinimumWidth(120)
        self.value.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)

        self.pick = QPushButton("上传…")
        self.pick.setObjectName("ghost")
        self.pick.setToolTip(item.tip)
        self.pick.clicked.connect(lambda: self.picked.emit(self.role))
        self.more = QToolButton()
        self.more.setObjectName("menuButton")
        self.more.setText("⋯")
        self.more.setToolTip("导出 / 删掉这一份")
        self.more.clicked.connect(lambda: self.moreRequested.emit(self.role))

        layout = QHBoxLayout(self)
        layout.setContentsMargins(7, 4, 5, 4)
        layout.setSpacing(6)
        layout.addWidget(self.name)
        layout.addWidget(self.value, 1)
        layout.addWidget(self.pick)
        layout.addWidget(self.more)

    def set_state(
        self, text: str, tip: str = "", has: bool = False, enabled: bool = True
    ) -> None:
        self.value.setText(text)
        self.value.setToolTip(tip)
        self.pick.setEnabled(enabled)
        self.pick.setText("替换…" if has else "上传…")
        self.more.setEnabled(has and enabled)
        self.setProperty("on", "1" if has else "0")
        self.value.setProperty("on", "1" if has else "0")
        for widget in (self, self.value):
            widget.style().unpolish(widget)
            widget.style().polish(widget)

    # ---------------- 拖放 ----------------
    def dragEnterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if self.pick.isEnabled() and event.mimeData().hasUrls():
            event.acceptProposedAction()
            self.setProperty("dropping", "1")
            self.style().unpolish(self)
            self.style().polish(self)

    def dragLeaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self.setProperty("dropping", "0")
        self.style().unpolish(self)
        self.style().polish(self)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self.setProperty("dropping", "0")
        self.style().unpolish(self)
        self.style().polish(self)
        paths = [
            url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()
        ]
        if not paths:
            return
        event.acceptProposedAction()
        # 拖到哪一行就收成哪个角色；拖进来的是别的类型也按这一行算（用户说了算）
        for path in paths:
            self.dropped.emit(self.role, path)


class FilesPanel(QFrame):
    """一块板的四样文件：立创 Html / BOM / 制版 / 坐标；都能上传、替换、拖进来。"""

    changed = Signal()
    status = Signal(str)

    def __init__(self, store: Store, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self.board: BomBoard | None = None
        self.setObjectName("filesPanel")
        self.rows: dict[str, FileRow] = {}

        title = QLabel("文件")
        title.setObjectName("cardSection")
        hint = QLabel(FILE_HINT)
        hint.setObjectName("hint")
        hint.setWordWrap(True)

        grid = QVBoxLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(3)
        for role in board_files.ROLES:
            row = FileRow(role, self)
            row.picked.connect(self.pick_file)
            row.dropped.connect(self.accept_path)
            row.moreRequested.connect(self._more)
            self.rows[role] = row
            grid.addWidget(row)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        layout.addWidget(title)
        layout.addWidget(hint)
        layout.addLayout(grid)

    # ---------------- 状态 ----------------
    def set_board(self, board: BomBoard | None) -> None:
        self.board = board
        for role in board_files.ROLES:
            row = self.rows[role]
            if board is None:
                row.set_state("还没有", "", enabled=False)
                continue
            state = self._state(role, board)
            if state is None:
                row.set_state("还没有", "点「上传…」或把文件拖到这里", enabled=True)
                continue
            text, tip = state
            row.set_state(text, tip, has=True, enabled=True)

    def _state(self, role: str, board: BomBoard) -> tuple[str, str] | None:
        """这个角色现在有什么：(显示文字, tooltip)；没有返回 None。"""
        if role == board_files.HTML:
            path = board_files.html_of(self.store, board)
            if path is None:
                return None
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
            return (_kb(size), f"{board_files.label(role)}\n{path}")
        record = board.file(role) or {}
        if not record:
            return None
        name = str(record.get("name") or "（旧记录）")
        size = _kb(int(record.get("bytes") or 0))
        return (name, f"{board_files.label(role)}\n{name}\n{size}")

    # ---------------- 动作 ----------------
    def pick_file(self, role: str) -> None:
        if self.board is None:
            return
        from PySide6.QtWidgets import QFileDialog

        path, _filter = QFileDialog.getOpenFileName(
            self, f"选择{board_files.label(role)}", "", board_files.filters(role)
        )
        if path:
            self.accept_path(role, path)

    def accept_path(self, role: str, path: str) -> bool:
        """把 ``path`` 收成这个角色的文件（上传按钮和拖放都走这一条）。"""
        from PySide6.QtWidgets import QMessageBox

        if self.board is None:
            return False
        source = Path(path)
        if not source.is_file():
            return False
        try:
            data = source.read_bytes()
        except OSError as exc:
            QMessageBox.warning(self, "读不到文件", str(exc))
            return False
        if not data:
            QMessageBox.warning(self, "文件是空的", "空文件没法当附件存。")
            return False
        board = self.store.bom_board(self.board.id) or self.board
        if role == board_files.HTML:
            if board_files.save_html(self.store, board, source.name, data) is None:
                QMessageBox.warning(self, "存不下 Html", "这份 Html 没能收进板子档案。")
                return False
            self.status.emit(f"已上传「{source.name}」到「{board.name}」的 3D 版图")
        else:
            name = board_files.clean_name(source.name, role)
            self.store.set_bom_board_file(board.id, role, name, data)
            if role == board_files.FAB:
                board_files.clear_cache()
            self.status.emit(
                f"已上传「{name}」到「{board.name}」的{board_files.short(role)}"
            )
        self.set_board(self.store.bom_board(self.board.id))
        self.changed.emit()
        return True

    def _more(self, role: str) -> None:
        if self.board is None:
            return
        from PySide6.QtWidgets import QMenu, QMessageBox

        menu = QMenu(self)
        act_export = menu.addAction("导出到文件…")
        act_delete = menu.addAction("删掉这份")
        picked = menu.exec(self.mapToGlobal(self.rect().bottomLeft()))
        if picked is act_export:
            self._export(role)
        elif picked is act_delete:
            answer = QMessageBox.question(
                self,
                "删掉附件",
                f"删掉「{board_files.label(role)}」？板子档案本身不动。",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            self.drop_role(role)

    def _export(self, role: str) -> None:
        from PySide6.QtWidgets import QFileDialog, QMessageBox

        name, data = self._read(role)
        if not name:
            return
        path, _filter = QFileDialog.getSaveFileName(self, "导出附件", name)
        if not path:
            return
        try:
            Path(path).write_bytes(data)
        except OSError as exc:
            QMessageBox.warning(self, "导出失败", str(exc))
            return
        QMessageBox.information(self, "已导出", f"{path}")

    def _read(self, role: str) -> tuple[str, bytes]:
        if self.board is None:
            return ("", b"")
        if role == board_files.HTML:
            path = board_files.html_of(self.store, self.board)
            if path is None:
                return ("", b"")
            try:
                return (path.name, path.read_bytes())
            except OSError:
                return ("", b"")
        found = self.store.bom_board_file(self.board.id, role)
        return (found[0], found[1]) if found else ("", b"")

    def drop_role(self, role: str) -> bool:
        if self.board is None:
            return False
        if role == board_files.HTML:
            board_files.forget_html(self.store, self.board)
        else:
            self.store.set_bom_board_file(self.board.id, role, "", None)
            if role == board_files.FAB:
                board_files.clear_cache()
        self.set_board(self.store.bom_board(self.board.id))
        self.changed.emit()
        return True


class FilesDialog(QDialog):
    """卡头「⋯ → 文件…」打开的窗口：四样文件都能上传 / 替换 / 拖进来。"""

    changed = Signal()

    def __init__(self, store: Store, board: BomBoard, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(f"{board.name} · 文件")
        self.resize(520, 330)
        self.board = board
        self.setAcceptDrops(True)
        self.panel = FilesPanel(store, self)
        self.panel.set_board(board)
        self.panel.changed.connect(self._on_changed)
        self.hint = QLabel("")
        self.hint.setObjectName("hint")
        self.hint.setWordWrap(True)
        self.close_btn = QPushButton("关闭")
        self.close_btn.clicked.connect(self.accept)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(8)
        title = QLabel(board.name)
        title.setObjectName("section")
        preview = BoardPreview(self)
        preview.setFixedHeight(112)
        preview.set_image(
            board_image(store, board),
            "还没有板图：焊接页开一次 3D 预览会自动截一张",
        )
        layout.addLayout(self._head(title, preview))
        layout.addWidget(self.panel)
        foot = QHBoxLayout()
        foot.setContentsMargins(0, 0, 0, 0)
        foot.setSpacing(8)
        foot.addWidget(self.hint, 1)
        foot.addWidget(self.close_btn)
        layout.addLayout(foot)

    @staticmethod
    def _head(title: QLabel, preview: BoardPreview) -> QHBoxLayout:
        """标题 + 板图并排：看一眼就知道是哪块板。"""
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(10)
        head.addWidget(preview, 1)
        head.addWidget(title, 0, Qt.AlignmentFlag.AlignTop)
        return head

    def _on_changed(self) -> None:
        self.changed.emit()

    def dragEnterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        """拖到整窗空白处：按文件名猜角色。"""
        paths = [
            url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()
        ]
        if not paths:
            return
        event.acceptProposedAction()
        for path in paths:
            role = board_files.guess_role(Path(path).name)
            name = Path(path).name
            self.panel.accept_path(role, path)
            self.hint.setText(f"已上传「{name}」→ {board_files.short(role)}")


class BoardCard(QFrame):
    """一块板一张卡（所有卡一样大）：板图、名字、数量、四步。"""

    picked = Signal(int)
    stepRequested = Signal(int, str)
    markRequested = Signal(int, str)
    detailRequested = Signal(int, str)
    filesRequested = Signal(int)
    completeRequested = Signal(int)
    resetRequested = Signal(int)
    removeRequested = Signal(int)
    countRequested = Signal(int, int)  # 板子 id, 要焊几块

    def __init__(
        self,
        board: BomBoard,
        plan: assembly.Plan,
        record: dict,
        image: QImage | None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.board = board
        self.plan = plan
        self.record = record
        self.setObjectName("homeCard")
        self.setProperty("selected", "0")
        self.setFixedSize(CARD_WIDTH, CARD_HEIGHT)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

        self.thumb = BoardThumb(image, self, kind=board.kind)
        self.thumb.set_kind(board.kind, bool(board.file(board_files.FAB)))

        name = QLabel(board.name)
        name.setObjectName("boardName")
        name.setWordWrap(False)
        name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        name.setToolTip(board.name)
        tag = QLabel(board.kind_text)
        tag.setObjectName("boardTag")

        # 卡头的「⋯」：文件 / 装配完成 / 装配重置 / 从首页移除
        self.more = QToolButton(self)
        self.more.setObjectName("menuButton")
        self.more.setText("⋯")
        self.more.setToolTip("文件、装配完成 / 重置、从首页移除")
        self.more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.more)
        act_files = menu.addAction("文件…（上传 / 替换 / 拖入）")
        act_files.triggered.connect(lambda: self.filesRequested.emit(board.id))
        menu.addSeparator()
        act_complete = menu.addAction("装配完成")
        act_complete.triggered.connect(lambda: self.completeRequested.emit(board.id))
        act_reset = menu.addAction("装配重置")
        act_reset.triggered.connect(lambda: self.resetRequested.emit(board.id))
        menu.addSeparator()
        act_remove = menu.addAction("从首页移除")
        act_remove.triggered.connect(lambda: self.removeRequested.emit(board.id))
        self.more.setMenu(menu)

        close = QToolButton(self)
        close.setObjectName("cardClose")
        close.setText("✕")
        close.setToolTip("从首页移除这块板（板子档案和库存都不动）")
        close.clicked.connect(lambda: self.removeRequested.emit(board.id))

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(5)
        head.addWidget(name, 1)
        head.addWidget(tag, 0)
        head.addWidget(self.more, 0)
        head.addWidget(close, 0)

        # 这张卡的关键数字：上面一行「要焊 N 块」，下面一行 几行几颗 / 齐套缺料 / 几个盒子
        need_label = QLabel("要焊")
        need_label.setObjectName("boxMeta")
        self.count = QSpinBox(self)
        self.count.setObjectName("cardCount")
        self.count.setRange(1, 999)
        self.count.setValue(max(1, int(getattr(plan, "count", 1) or 1)))
        self.count.setToolTip(
            "这块板要焊几块：需求数量按它 ×N，库存 / 待入库照原样抵扣"
        )
        self.count.setFixedWidth(54)
        self.count.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.count.valueChanged.connect(
            lambda value, b=board.id: self.countRequested.emit(b, int(value))
        )
        unit = QLabel("块")
        unit.setObjectName("boxMeta")

        counts = QLabel(self._counts_text(plan))
        counts.setObjectName("cardCounts")
        counts.setWordWrap(True)
        counts.setToolTip(self._counts_tip(plan))

        counts_row = QHBoxLayout()
        counts_row.setContentsMargins(0, 0, 0, 0)
        counts_row.setSpacing(5)
        counts_row.addWidget(need_label, 0, Qt.AlignmentFlag.AlignVCenter)
        counts_row.addWidget(self.count, 0, Qt.AlignmentFlag.AlignVCenter)
        counts_row.addWidget(unit, 0, Qt.AlignmentFlag.AlignVCenter)
        counts_row.addStretch(1)

        self.steps: dict[str, MiniStep] = {}
        steps_box = QVBoxLayout()
        steps_box.setContentsMargins(0, 0, 0, 0)
        steps_box.setSpacing(1)
        views = plan.steps(record)
        for index, (key, title) in enumerate(assembly.STEPS):
            step = MiniStep(key, title, index + 1, self)
            if views:
                step.set_view(views[index], index + 1)
            step.jumpRequested.connect(
                lambda step_key, b=board.id: self.stepRequested.emit(b, step_key)
            )
            step.markRequested.connect(
                lambda step_key, b=board.id: self.markRequested.emit(b, step_key)
            )
            step.detailRequested.connect(
                lambda step_key, b=board.id: self.detailRequested.emit(b, step_key)
            )
            # 备料跳过去要能导入这块板的 BOM：档案里没有父件/子件行就不给跳
            if key == "prepare" and plan.missing:
                step.jump.setEnabled(False)
                step.jump.setToolTip(
                    "这份档案只有焊接位号，没有父件/子件/用量，备料页没法分析；"
                    "去「板子库」给它传一份 BOM，或在焊接页看它要焊什么"
                )
            steps_box.addWidget(step)
            self.steps[key] = step

        body = QWidget(self)
        body_l = QVBoxLayout(body)
        body_l.setContentsMargins(11, 7, 10, 10)
        body_l.setSpacing(4)
        body_l.addLayout(head)
        body_l.addLayout(counts_row)
        body_l.addWidget(counts)
        body_l.addLayout(steps_box)
        body_l.addStretch(1)

        frame = QVBoxLayout(self)
        frame.setContentsMargins(1, 1, 1, 1)
        frame.setSpacing(0)
        frame.addWidget(self.thumb)
        frame.addWidget(body, 1)

    @staticmethod
    def _counts_text(plan: assembly.Plan) -> str:
        if plan.empty:
            return "这份档案里没有可焊的物料行"
        text = f"{plan.parts} 行 · {fmt_qty(plan.pieces)} 颗"
        text += f"　齐套 {plan.covered_lines}"
        if plan.short_lines:
            text += f" · 缺 {plan.short_lines} 行 / {fmt_qty(plan.short_pieces)} 颗"
        if plan.box_count:
            text += f"　{plan.box_count} 个盒子 · {plan.cell_count} 格"
        return text

    @staticmethod
    def _counts_tip(plan: assembly.Plan) -> str:
        if plan.empty:
            return "导入 BOM 或打开这块板的立创 Html 后就有数字"
        tip = f"需求 {plan.parts} 行 / {fmt_qty(plan.pieces)} 颗\n"
        tip += f"齐套 {plan.covered_lines} 行 · 缺料 {plan.short_lines} 行\n"
        if plan.short_names:
            tip += "缺：" + "、".join(plan.short_names[:5]) + "\n"
        tip += f"原件在 {plan.box_count} 个盒子里、{plan.cell_count} 个格位"
        return tip

    def set_selected(self, selected: bool) -> None:
        self.setProperty("selected", "1" if selected else "0")
        self.style().unpolish(self)
        self.style().polish(self)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self.picked.emit(self.board.id)
        super().mousePressEvent(event)


class HomePage(QWidget):
    """装配台首页：卡片网格（第一张「+」）。"""

    # 哪块板、哪一步：主窗口据此决定跳到哪一页（备料会在跳过去时自动导入）
    stepRequested = Signal(int, str)
    locateRequested = Signal(int, int, int)
    completedChanged = Signal()
    # 详细页点「跳转」：动作（1 = 去这一步 / 某个盒子，2 = 某个格位）、板子 id、步、目标
    stepDetailClosed = Signal(int, int, str, object)

    def __init__(self, store: Store, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self._loading = False
        self._plans: dict[int, assembly.Plan] = {}
        self._records: dict[int, dict] = {}
        self._images: dict[int, QImage | None] = {}
        self._image_stamps: dict[int, str] = {}
        self._card_ids: list[int] = []
        self._selected = self._remembered_board()
        self._home_cards: dict[int, BoardCard] = {}
        self.cards: dict[str, MiniStep] = {}
        # 整页收拖放：拖到空白处按文件名猜角色（拖到具体某一行时那一行先接住）
        self.setAcceptDrops(True)

        # ---------- 顶栏 ----------
        title = QLabel("装配台")
        title.setObjectName("section")
        self.sub = QLabel("")
        self.sub.setObjectName("hint")
        head_text = QVBoxLayout()
        head_text.setContentsMargins(0, 0, 0, 0)
        head_text.setSpacing(1)
        head_text.addWidget(title)
        head_text.addWidget(self.sub)

        self.library_btn = QPushButton("板子库…")
        self.library_btn.setToolTip("看所有存过的板子：上传文件、重命名、删除")
        self.library_btn.clicked.connect(self.open_library)
        self.refresh_btn = QPushButton("刷新")
        self.refresh_btn.setObjectName("ghost")
        self.refresh_btn.setToolTip("按现在的库存和待入库重算所有板子")
        self.refresh_btn.clicked.connect(self.refresh)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(8)
        head.addLayout(head_text, 1)
        head.addWidget(self.refresh_btn)
        head.addWidget(self.library_btn)

        # ---------- 卡片网格（第一张是「+」） ----------
        self.cards_host = QWidget()
        self.steps_host = self.cards_host  # 教程里的老名字，指的都是这一块
        self.flow = FlowLayout(self.cards_host, margin=0, spacing=theme.GAP)

        holder = QWidget()
        holder_l = QVBoxLayout(holder)
        holder_l.setContentsMargins(0, 0, 0, 0)
        holder_l.setSpacing(theme.GAP)
        holder_l.addWidget(self.cards_host)
        holder_l.addStretch(1)

        self.boxes_scroll = QScrollArea()
        self.boxes_scroll.setWidgetResizable(True)
        self.boxes_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.boxes_scroll.setWidget(holder)
        self.boxes_scroll.viewport().setAutoFillBackground(False)
        holder.setAutoFillBackground(False)
        self.boxes_body = self.cards_host  # 老名字：卡片都挂在这里

        layout = page_layout(self)
        layout.addLayout(head)
        layout.addWidget(hairline(self))
        layout.addWidget(self.boxes_scroll, 1)

        self.refresh()

    # ---------------- 首页显示哪几块板 ----------------
    def _remembered_board(self) -> int:
        try:
            return int(_settings().value("board", 0, int) or 0)
        except (TypeError, ValueError):
            return 0

    def _remember(self, board_id: int) -> None:
        try:
            s = _settings()
            s.setValue("board", int(board_id))
            s.sync()
        except Exception:  # noqa: BLE001 - 记不住不影响这一页
            pass

    def shown_ids(self) -> list[int] | None:
        """首页上摆着哪几块板；``None`` 表示「还没挑过，全都摆」，``[]`` 表示一块都不摆。"""
        return home_board_ids()

    def set_shown_ids(self, ids: list[int]) -> None:
        """记下首页摆哪几块板；空列表记成 ``NONE_MARK``（真的是「一块都不摆」）。"""
        clean = [str(int(i)) for i in ids if int(i) > 0]
        s = _settings()
        s.setValue("shown", ",".join(clean) if clean else NONE_MARK)
        s.sync()

    def add_board(self, board_id: int) -> None:
        """把一块板加到首页（「+」挑完之后）。"""
        shown = self.shown_ids()
        ids = [board.id for board in self.store.bom_boards()] if shown is None else list(shown)
        if int(board_id) not in ids:
            ids = [*ids, int(board_id)]
        self.set_shown_ids(ids)
        self._selected = int(board_id)
        self._remember(self._selected)
        self.refresh()

    def remove_board(self, board_id: int) -> None:
        """从首页移除一块板（板子档案和库存都不动；全移走就只剩「+」）。"""
        shown = self.shown_ids()
        ids = [board.id for board in self.store.bom_boards()] if shown is None else list(shown)
        ids = [i for i in ids if i != int(board_id)]
        self.set_shown_ids(ids)
        if self._selected == int(board_id):
            self._selected = ids[0] if ids else 0
            self._remember(self._selected)
        self.refresh()

    def current_board(self) -> BomBoard | None:
        return self.store.bom_board(self._selected) if self._selected else None

    def current_plan(self) -> assembly.Plan | None:
        return self._plans.get(self._selected)

    def plan_of(self, board_id: int) -> assembly.Plan | None:
        return self._plans.get(int(board_id))

    def select_board(self, board_id: int) -> None:
        """外部指定看哪块板（卡片高亮跟着换）。"""
        if not board_id:
            return
        self._selected = int(board_id)
        self._remember(self._selected)
        self._sync_selection()

    # ---------------- 刷新 ----------------
    def refresh(self) -> None:
        """重新读板子列表、重算所有板子（库存 / 待入库变了就调这里）。"""
        all_boards = self.store.bom_boards()
        by_id = {board.id: board for board in all_boards}
        shown = self.shown_ids()
        boards = (
            [by_id[i] for i in shown if i in by_id] if shown is not None else all_boards
        )
        context = assembly.Context(self.store)
        self._plans = {}
        self._records = {}
        for board in boards:
            self._records[board.id] = self.store.bom_board_assembly(board.id)
            self._plans[board.id] = assembly.plan_for(
                self.store, board, context=context, record=self._records[board.id]
            )
        alive = {board.id for board in boards}
        for stale in [bid for bid in self._images if bid not in alive]:
            self._images.pop(stale, None)
            self._image_stamps.pop(stale, None)

        self._loading = True
        if self._selected not in alive:
            self._selected = boards[0].id if boards else 0
        self._loading = False
        if self._selected:
            self._remember(self._selected)

        self._build_cards(boards)
        self._sync_selection()
        self._sync_summary(boards, all_boards)

    def _build_cards(self, boards) -> None:
        while self.flow.count():
            item = self.flow.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                # 先从布局里摘掉再藏着等 deleteLater：只 takeAt 不 hide 的话，
                # 旧卡片在事件循环处理 deleteLater 之前还摆在原位（刷新后叠影）
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        self._card_ids = []
        self._home_cards = {}

        # 第一张永远是「+」：从板子库挑一块板加进来
        add = AddCard(self.cards_host)
        add.addRequested.connect(self.open_add_dialog)
        self.flow.addWidget(add)
        self.add_card = add

        for board in boards:
            plan = self._plans.get(board.id) or assembly.Plan()
            card = BoardCard(
                board,
                plan,
                self._records.get(board.id) or {},
                board_image(self.store, board, self._images, self._image_stamps),
                self.cards_host,
            )
            card.picked.connect(self._on_card_picked)
            card.stepRequested.connect(self.stepRequested.emit)
            card.markRequested.connect(self.toggle_step_for)
            card.detailRequested.connect(self.open_step_detail)
            card.filesRequested.connect(self.open_files)
            card.completeRequested.connect(self.mark_complete_for)
            card.resetRequested.connect(self.reset_assembly_for)
            card.removeRequested.connect(self.remove_board)
            card.countRequested.connect(self._on_count_requested)
            self.flow.addWidget(card)
            self._home_cards[board.id] = card
            self._card_ids.append(board.id)
        self.cards_host.adjustSize()
        self.flow.invalidate()
        self._sync_height()

    def _sync_selection(self) -> None:
        """卡片高亮、``self.cards`` 都跟着当前选中的板子走。"""
        board = self.current_board()
        for board_id, card in self._home_cards.items():
            card.set_selected(board_id == self._selected)
        card = self._home_cards.get(self._selected)
        self.cards = card.steps if card is not None else {}

    def _sync_summary(self, boards, all_boards) -> None:
        if not boards:
            if all_boards:
                self.sub.setText(
                    f"板子库里存着 {len(all_boards)} 块板，首页上一块都没摆："
                    "点第一张「+」挑要焊的那几块"
                )
            else:
                self.sub.setText(
                    "还没有板子：去备料页导入 BOM，或在焊接页打开一块板，"
                    "都会进板子库"
                )
            return
        done = sum(
            1
            for board in boards
            if assembly.completed_at(self._records.get(board.id) or {})
        )
        boxes = sum(
            (self._plans.get(board.id) or assembly.Plan()).box_count for board in boards
        )
        text = f"{len(boards)} 块板 · 装配完成 {done} 块"
        if boxes:
            text += f" · 一共要用 {boxes} 个盒子"
        if len(boards) < len(all_boards):
            text += f"（板子库里还有 {len(all_boards) - len(boards)} 块没摆）"
        text += "　（点「↗」跳到那一步，双击一行看要准备哪些盒子）"
        self.sub.setText(text)

    # ---------------- 槽 ----------------
    def _on_card_picked(self, board_id: int) -> None:
        self._selected = int(board_id)
        self._remember(self._selected)
        self._sync_selection()

    def _on_count_requested(self, board_id: int, count: int) -> None:
        """卡片上「要焊 N 块」改了：存进这块板的记录，需求数量跟着 ×N。"""
        self.set_count_for(int(board_id), int(count))

    def _record(self, board_id: int | None = None) -> dict:
        board_id = int(board_id or self._selected or 0)
        if not board_id:
            return {}
        return self._records.get(board_id) or self.store.bom_board_assembly(board_id)

    def _save(self, board_id: int, record: dict) -> None:
        self.store.set_bom_board_assembly(int(board_id), record)
        self.refresh()
        self.completedChanged.emit()

    def mark_step_for(self, board_id: int, step: str, reason: str = "") -> None:
        """把某块板的某一步自动打勾（例如「加入待购买」之后）。"""
        board_id = int(board_id or 0)
        if not board_id or step not in assembly.STEP_KEYS:
            return
        record = self._record(board_id)
        if assembly.is_marked(record, step):
            return
        new = assembly.set_mark(record, step, True)
        if assembly.progress_count(new) == len(assembly.STEPS):
            new = assembly.mark_complete(new)
        self._save(board_id, new)
        if reason:
            self.sub.setText(f"{reason}　·　「{assembly.STEP_TITLES[step]}」已自动打勾")

    def set_count_for(self, board_id: int, count: int) -> None:
        """改「这块板要焊几块」：需求数量跟着变（库存/待入库照原样抵扣）。"""
        board_id = int(board_id or 0)
        if not board_id:
            return
        self._save(board_id, assembly.set_qty(self._record(board_id), count))

    def toggle_step(self, step: str) -> None:
        """当前选中那块板的一步：手动打勾或取消。"""
        self.toggle_step_for(self._selected, step)

    def toggle_step_for(self, board_id: int, step: str) -> None:
        board_id = int(board_id or 0)
        if not board_id:
            return
        record = self._record(board_id)
        on = not assembly.is_marked(record, step)
        new = assembly.set_mark(record, step, on)
        if on and assembly.progress_count(new) == len(assembly.STEPS):
            new = assembly.mark_complete(new)
        self._save(board_id, new)

    def mark_complete_for(self, board_id: int) -> None:
        """装配完成：这块板四步一起打勾（已经打完就只更新时间）。"""
        board_id = int(board_id or 0)
        if not board_id:
            return
        self._save(board_id, assembly.mark_complete(self._record(board_id)))

    def reset_assembly_for(self, board_id: int) -> None:
        """装配重置：只清这块板上的打勾和完成时间。"""
        board_id = int(board_id or 0)
        if not board_id:
            return
        from PySide6.QtWidgets import QMessageBox

        answer = QMessageBox.question(
            self,
            "装配重置",
            "清掉这块板首页上的打勾和「装配完成」时间？\n"
            "库存、焊接进度和板子档案都不动，随时可以重新标。",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._save(board_id, assembly.reset())

    def open_step_detail(self, board_id: int, step: str) -> None:
        """双击某一步：详细页列出这一步要准备的元件盒（带跳转 / 取消）。"""
        board = self.store.bom_board(int(board_id))
        if board is None:
            return
        plan = self._plans.get(board.id) or assembly.plan_for(
            self.store, board, record=self._record(board.id)
        )
        dlg = StepDetailDialog(board, plan, step, self)
        dlg.exec()
        if dlg.action == 0:
            return  # 取消：留在首页
        self.stepDetailClosed.emit(dlg.action, board.id, step, dlg.target)

    def open_files(self, board_id: int) -> None:
        """卡头「⋯ → 文件…」：四样文件都能上传 / 替换 / 拖进来。"""
        board = self.store.bom_board(int(board_id))
        if board is None:
            return
        dlg = FilesDialog(self.store, board, self)
        dlg.changed.connect(self._on_files_changed)
        dlg.exec()
        self._on_files_changed()

    def _on_files_changed(self) -> None:
        self.refresh()
        self.completedChanged.emit()

    def open_add_dialog(self) -> None:
        """「+」卡片：从板子库挑一块板加进来。"""
        from .bom_library import BomLibraryDialog

        dlg = BomLibraryDialog(
            self.store, current_id=self._selected, parent=self,
            title="选一块板放到首页",
        )
        if dlg.exec() != BomLibraryDialog.Accepted:
            return
        if dlg.chosen:
            self.add_board(int(dlg.chosen))

    def open_library(self) -> None:
        from .bom_library import BomLibraryDialog

        dlg = BomLibraryDialog(
            self.store,
            current_id=self._selected,
            parent=self,
            title="板子库",
        )
        if dlg.exec() != BomLibraryDialog.Accepted or not dlg.chosen:
            return
        self.add_board(int(dlg.chosen))

    # ---------------- 拖放：整页也能收文件 ----------------
    def dragEnterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        paths = [
            url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()
        ]
        board_id = self._selected
        if not paths or not board_id:
            return
        event.acceptProposedAction()
        board = self.store.bom_board(int(board_id))
        if board is None:
            return
        dlg = FilesDialog(self.store, board, self)
        for path in paths:
            role = board_files.guess_role(Path(path).name)
            dlg.panel.accept_path(role, path)
            dlg.hint.setText(f"已上传「{Path(path).name}」→ {board_files.short(role)}")
        dlg.exec()
        self._on_files_changed()

    # ---------------- 尺寸 ----------------
    def _sync_height(self) -> None:
        width = max(self.boxes_scroll.viewport().width(), 1)
        self.cards_host.setMinimumHeight(self.flow.heightForWidth(width) + 4)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._sync_height()

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        return QSize(1120, 640)
