"""焊接页的「机贴资料」对话框：选贴片机坐标文件或直接粘贴，先看解析结果再应用。

对话框只负责读文件和展示；解析规则在 machine.py，落盘在 WeldPage。
"""

from __future__ import annotations

import csv
import io
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from ..machine import MachineData, parse_placements, read_text
from ..smtez import SmtezError, feeder_for, find_install, load_snapshot

MAX_PREVIEW = 200
MAX_TEXT = 2_000_000


class MachineDialog(QDialog):
    """「机贴…」：读坐标文件 → 预览位号 → 用到这块板。"""

    def __init__(
        self,
        parent=None,
        board_title: str = "",
        board_refs=None,
        current: dict | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("机贴资料")
        self.setModal(True)
        self.setMinimumWidth(660)
        self._board_refs = {str(ref).upper() for ref in (board_refs or [])}
        self._source = str((current or {}).get("file") or "")
        self._data = MachineData()
        self._preset: MachineData | None = None
        self._preset_text = ""
        self._smtez_board = None
        self._feeders: list = []
        self._loading = False
        self.cleared = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._parse_now)

        title = QLabel("机贴资料")
        title.setObjectName("section")
        tip = QLabel(
            "贴片机那边读的坐标文件（PickAndPlace / CPL / 坐标 CSV）也给它一份："
            "文件里有的位号算「机贴」，没有的留到「手贴」模式里推荐。"
            "装了 smtez 的话也可以直接读它当前打开的板子。"
        )
        tip.setObjectName("hint")
        tip.setWordWrap(True)
        if board_title:
            board = QLabel(f"当前板子：{board_title}")
            board.setObjectName("hint")
        else:
            board = None

        self.file_edit = QLineEdit(self._source)
        self.file_edit.setReadOnly(True)
        self.file_edit.setPlaceholderText("还没有选文件，可以直接粘贴下面的内容")
        pick = QPushButton("选择文件…")
        pick.setObjectName("ghost")
        pick.clicked.connect(self._pick_file)
        self.smtez_btn = QPushButton("读 smtez…")
        self.smtez_btn.setObjectName("ghost")
        self.smtez_btn.setToolTip("读取本机 smtez 当前板子 / 已保存的板子（只读，不改它）")
        self.smtez_btn.clicked.connect(self._read_smtez)
        file_row = QHBoxLayout()
        file_row.setSpacing(8)
        file_row.addWidget(self.file_edit, 1)
        file_row.addWidget(pick)
        file_row.addWidget(self.smtez_btn)

        paste_tip = QLabel("文件内容（也可以直接把坐标表粘进来，逗号 / Tab 分隔都行）")
        paste_tip.setObjectName("hint")

        self.editor = QPlainTextEdit()
        self.editor.setPlaceholderText(
            "Ref,Val,Package,PosX,PosY,Rot,Side\n"
            "C1,100nF,C0603,10.5,20.5,90,top\n"
            "R1,4K7,R0603,30.0,40.0,180,bottom"
        )
        self.editor.setMinimumHeight(96)
        self.editor.setMaximumHeight(150)
        self.editor.textChanged.connect(self._on_text_changed)

        self.summary = QLabel("还没有内容。")
        self.summary.setObjectName("hint")
        self.summary.setWordWrap(True)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["位号", "参数", "封装", "面", "角度", "smtez 飞达"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setShowGrid(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        header = self.table.horizontalHeader()
        header.setHighlightSections(False)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 170)
        self.table.setColumnWidth(2, 110)
        self.table.setColumnWidth(3, 52)
        self.table.setColumnWidth(4, 58)
        self.table.setColumnWidth(5, 190)
        self.table.setColumnHidden(5, True)
        self.table.setMaximumHeight(190)
        self.table.hide()

        self.covered = QLabel("")
        self.covered.setObjectName("hint")
        self.covered.setWordWrap(True)
        self.covered.hide()

        self.current_label = QLabel("")
        self.current_label.setObjectName("hint")
        self.current_label.setWordWrap(True)
        if current and current.get("refs"):
            self.current_label.setText(
                f"现在用的是：{current.get('file') or '机贴资料'}"
                f"（{len(current.get('refs') or [])} 个位号）；"
                "重新导入会覆盖它。"
            )
            self.current_label.show()
        else:
            self.current_label.hide()

        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setStyleSheet("color:#eef1f6;")

        self.clear_btn = QPushButton("清除这块板的机贴资料")
        self.clear_btn.setObjectName("ghost")
        self.clear_btn.clicked.connect(self._clear)
        self.clear_btn.setVisible(bool(current))
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        self.apply_btn = QPushButton("用到这块板")
        self.apply_btn.setObjectName("accent")
        self.apply_btn.setDefault(True)
        self.apply_btn.setEnabled(False)
        self.apply_btn.clicked.connect(self.accept)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addWidget(self.clear_btn)
        buttons.addStretch(1)
        buttons.addWidget(cancel)
        buttons.addWidget(self.apply_btn)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(8)
        layout.addWidget(title)
        layout.addWidget(tip)
        if board is not None:
            layout.addWidget(board)
        layout.addLayout(file_row)
        layout.addWidget(paste_tip)
        layout.addWidget(self.editor)
        layout.addWidget(self.summary)
        layout.addWidget(self.table)
        layout.addWidget(self.covered)
        layout.addWidget(self.current_label)
        layout.addWidget(line)
        layout.addLayout(buttons)

        self._parse_now()

    # ---------------- 解析 / 预览 ----------------
    def _on_text_changed(self) -> None:
        if self._loading:
            return
        # 手动改过内容就不再用 smtez 的原始对象，按编辑后的文本重新解析。
        if self._source.startswith("smtez："):
            self._source = "smtez（手动调整）"
            self.file_edit.setText(self._source)
            self.file_edit.setToolTip("")
        self._preset = None
        self._preset_text = ""
        self._smtez_board = None
        self._feeders = []
        self.table.setColumnHidden(5, True)
        self._schedule()

    def _schedule(self) -> None:
        # 粘贴 / 选文件都是一次性的大改动，直接解析；手打长文本才等一拍
        if len(self.editor.toPlainText()) <= 20000:
            self._parse_now()
        else:
            self._timer.start()

    def accept(self) -> None:
        self._timer.stop()
        if self._preset is not None and self.editor.toPlainText().strip() == self._preset_text.strip():
            self._data = self._preset
        else:
            self._parse_now()
        if not self._data.refs and not self.cleared:
            return
        super().accept()

    def _pick_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择贴片机坐标文件",
            "",
            "坐标文件 (*.csv *.tsv *.txt *.pos *.pnf *.cpl *.mnt *.xy *.lst);;"
            "所有文件 (*)",
        )
        if not path:
            return
        text = read_text(path)
        self._preset = None
        self._preset_text = ""
        self._smtez_board = None
        self._feeders = []
        self.table.setColumnHidden(5, True)
        if not text.strip():
            self._data = MachineData()
            self._source = Path(path).name
            self.file_edit.setText(path)
            self._loading = True
            self.editor.setPlainText("")
            self._loading = False
            self.summary.setText("这个文件读不出内容（可能是空文件或格式不支持）。")
            self.covered.hide()
            self.table.hide()
            self.apply_btn.setEnabled(False)
            return
        self._source = Path(path).name
        self.file_edit.setText(path)
        self.editor.setPlainText(text[:MAX_TEXT])
        self._parse_now()

    def _read_smtez(self) -> None:
        install = find_install()
        if install is None:
            QMessageBox.information(
                self,
                "没有找到 smtez",
                "默认在 C:\\smtez 找。也可以在 smtez 的安装目录里手动选 "
                ".data.json，或者把它的坐标 CSV 选进来。",
            )
            return
        try:
            snapshot = load_snapshot(install)
        except SmtezError as exc:
            QMessageBox.warning(self, "读不了 smtez", str(exc))
            return
        boards = list(snapshot.boards)
        if not boards:
            QMessageBox.information(
                self,
                "smtez 里没有板子",
                f"读到了 {snapshot.data_file}，但里面没有保存的板子。",
            )
            return
        index = 0
        if len(boards) > 1:
            labels = snapshot.board_labels()
            choice, ok = QInputDialog.getItem(
                self,
                "从 smtez 读板子",
                "选一块板子（只读，不会改 smtez）：",
                labels,
                0,
                False,
            )
            if not ok or not choice:
                return
            index = labels.index(choice)
        board = boards[index]
        if not board.parts:
            QMessageBox.information(
                self,
                "这块板没有元件",
                f"{board.display_name} 里没有读到可用的位号。",
            )
            return
        self._load_board(board, snapshot.feeders)

    def _board_text(self, board) -> str:
        out = io.StringIO()
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(["Ref", "Val", "Package", "Side", "X", "Y", "Rot"])
        for part in board.parts:
            writer.writerow(
                [
                    part.raw_ref or part.ref,
                    part.value,
                    part.footprint,
                    part.side,
                    "" if part.x is None else f"{part.x:g}",
                    "" if part.y is None else f"{part.y:g}",
                    "" if part.rotation is None else f"{part.rotation:g}",
                ]
            )
        return out.getvalue()

    def _load_board(self, board, feeders=()) -> None:
        data = board.to_machine_data()
        self._preset = data
        self._preset_text = self._board_text(board)
        self._smtez_board = board
        self._feeders = list(feeders or ())
        self._source = f"smtez：{board.display_name}"
        source_text = board.source or "smtez"
        self.file_edit.setText(f"{source_text} → {board.display_name}")
        self.file_edit.setToolTip(source_text)

        self._timer.stop()
        self._loading = True
        self.editor.setPlainText(self._preset_text[:MAX_TEXT])
        self._loading = False
        self._data = data
        self.summary.setText(
            f"{board.display_name} · {data.summary()} · {self._feeder_summary()}"
        )
        self._fill_table()
        self.table.setColumnHidden(5, not bool(self._feeders))
        self._update_covered()
        self.apply_btn.setEnabled(bool(data.refs))

    def _feeder_summary(self) -> str:
        if not self._feeders:
            return "smtez 里还没有飞达资料"
        loaded = sum(1 for feeder in self._feeders if feeder.loaded)
        return f"smtez 飞达 {len(self._feeders)} 个，已装料 {loaded} 个"

    def _parse_now(self) -> None:
        text = self.editor.toPlainText().strip()
        if not text:
            self._data = MachineData()
            self.summary.setText("还没有内容。")
            self.covered.hide()
            self.table.hide()
            self.apply_btn.setEnabled(False)
            return
        if self._preset is not None and text == self._preset_text.strip():
            self._data = self._preset
        else:
            self._data = parse_placements(text, self._source)
        self.summary.setText(self._data.summary())
        self._fill_table()
        self._update_covered()
        self.apply_btn.setEnabled(bool(self._data.refs))

    def _fill_table(self) -> None:
        placements = self._data.placements[:MAX_PREVIEW]
        self.table.setRowCount(0)
        self.table.setRowCount(len(placements))
        for index, item in enumerate(placements):
            side = {"top": "顶层", "bottom": "底层"}.get(item.side, "—")
            angle = "—" if item.rotation is None else f"{item.rotation:g}°"
            feeder = (
                feeder_for(item.value, item.footprint, self._feeders)
                if self._feeders
                else None
            )
            feeder_text = feeder.label if feeder is not None else ("—" if self._feeders else "")
            values = (
                item.label,
                item.value or "—",
                item.footprint or "—",
                side,
                angle,
                feeder_text,
            )
            for column, text in enumerate(values):
                self.table.setItem(index, column, QTableWidgetItem(text))
        self.table.setVisible(bool(placements))
        if self._data.placements:
            self.table.setToolTip(
                f"只显示前 {MAX_PREVIEW} 个"
                if len(self._data.placements) > MAX_PREVIEW
                else ""
            )

    def _update_covered(self) -> None:
        if not self._board_refs or not self._data.refs:
            self.covered.hide()
            return
        machine = self._data.ref_set
        hand = sorted(ref for ref in self._board_refs if ref not in machine)
        extra = sorted(ref for ref in machine if ref not in self._board_refs)
        if not hand:
            text = "这块板的位号都在文件里：整块都交给贴片机，手贴模式没有要推荐的。"
        else:
            shown = "、".join(hand[:16]) + ("…" if len(hand) > 16 else "")
            text = f"文件里没有的 {len(hand)} 个位号会留在手贴模式：{shown}"
        if extra:
            shown = "、".join(extra[:8]) + ("…" if len(extra) > 8 else "")
            text += f"；文件里有 {len(extra)} 个位号不在这块板上：{shown}"
        self.covered.setText(text)
        self.covered.show()

    def _clear(self) -> None:
        self.cleared = True
        self.accept()

    # ---------------- 结果 ----------------
    def refs(self) -> list[str]:
        return list(self._data.refs)

    def source(self) -> str:
        return self._source

    def data(self) -> MachineData:
        return self._data

    def smtez_board(self):
        return self._smtez_board

    def feeders(self) -> list:
        return list(self._feeders)
