"""查看 AI 原始回复 / AI 失败详情。"""

from __future__ import annotations

import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..ai_client import _html_text, build_tail_html


class AIProgressDialog(QDialog):
    """AI 请求中实时显示流式返回内容。

    流式文本先进缓冲、由定时器分批渲染：思考文本按增量插入文档（一行一个块，
    开销只和新增量有关，长文本分多次输出），结果区限频整体重排，
    不会因为思考太长把界面卡死。
    """

    _STEP = 2000  # 单次渲染的思考字符上限，长文本分多次输出
    _TICK_MS = 30  # 渲染节拍
    _TAIL_S = 0.1  # 结果区重排的最小间隔（秒）

    def __init__(
        self,
        parent: QWidget | None = None,
        title: str = "AI 识图",
        status: str = "正在把整张照片发给 AI… 返回内容会实时显示在下面。",
    ):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(820, 520)
        self.setWindowModality(Qt.WindowModal)
        self.setWindowFlag(Qt.WindowCloseButtonHint, False)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        self.status = QLabel(status)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.view = QTextEdit()
        self.view.setReadOnly(True)
        self.view.setFont(QFont("Consolas", 9))
        self.view.setPlaceholderText("AI 思考过程和结果会显示在这里…")
        layout.addWidget(self.view, 1)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        layout.addWidget(self.progress)
        self._allow_close = False
        self._raw = ""
        self._reason = ""
        self._reason_shown = 0  # 已渲染进文档的思考字符数
        self._reason_first = None  # 思考块第一块
        self._reason_last = None  # 思考块最后一块
        self._reason_cf = QTextCharFormat()
        self._tail_first = None  # 尾部第一块
        self._tail_state = None  # (有无思考, 已渲染的 raw 长度)
        self._tail_time = 0.0
        self._follow = True
        self._keep = 0
        self._guard = False
        self.view.verticalScrollBar().valueChanged.connect(self._on_scroll)
        self._timer = QTimer(self)
        self._timer.setInterval(self._TICK_MS)
        self._timer.timeout.connect(self._flush)

    def _on_scroll(self, value: int) -> None:
        """只有用户滚动才更新跟随状态；程序改滚动条不算。"""
        if self._guard:
            return
        self._keep = value
        bar = self.view.verticalScrollBar()
        self._follow = value >= bar.maximum() - 4

    def finish(self) -> None:
        self._timer.stop()
        self._allow_close = True
        self.accept()

    def append_reason(self, text: str) -> None:
        if not text:
            return
        self._reason += text
        self.status.setText("AI 思考中…")
        self._wake()

    def append_chunk(self, text: str) -> None:
        if not text:
            return
        self._raw += text
        self.status.setText("正在接收 AI 返回…")
        self._wake()

    def _wake(self) -> None:
        if not self._timer.isActive():
            self._timer.start()

    def _flush(self) -> None:
        if self._reason_shown < len(self._reason) and (
            self._reason_last is not None or self._reason.strip()
        ):
            take = self._reason[self._reason_shown : self._reason_shown + self._STEP]
            self._reason_shown += len(take)
            self._append_reason_text(take)
        tail_done = self._rebuild_tail()
        if self._reason_shown >= len(self._reason) and tail_done:
            self._timer.stop()
        self._settle()

    def _settle(self) -> None:
        # 渲染后维持跟随状态：在底部就跟随到底，用户翻上去了就钉住原位置。
        self._guard = True
        if self._follow:
            self.view.moveCursor(QTextCursor.End)
        else:
            self.view.verticalScrollBar().setValue(self._keep)
        self._guard = False

    def _append_reason_text(self, take: str) -> None:
        """把新到的思考文本插进思考块；换行拆块，插入开销只和 take 有关。"""
        if self._reason_last is None:
            # 思考区第一次出现：标题 + 灰色思考块，插到文档最前面
            cur = QTextCursor(self.view.document())
            cur.insertHtml(
                '<div style="color:#9aa0a6;font-size:10px;">思考过程</div>'
                '<div style="color:#9aa0a6;border-left:3px solid #d7dbe0;'
                'padding:2px 10px;margin:2px 0 0 0;">'
                + _html_text(take)
            )
            self._reason_cf = QTextCharFormat(cur.charFormat())
            self._reason_first = cur.block()
            self._reason_last = cur.block()
            return
        old_last = self._reason_last
        cur = QTextCursor(old_last)
        cur.movePosition(QTextCursor.EndOfBlock)
        cur.setCharFormat(self._reason_cf)
        cur.insertText(take)
        self._reason_last = cur.block()
        # 换行拆出的新块继承了首块的 2px 顶距，归一化掉
        blk = old_last.next()
        while blk.isValid() and blk.position() <= self._reason_last.position():
            blk_cur = QTextCursor(blk)
            fmt = blk_cur.blockFormat()
            fmt.setTopMargin(0)
            fmt.setBottomMargin(0)
            blk_cur.setBlockFormat(fmt)
            if blk == self._reason_last:
                break
            blk = blk.next()

    def _rebuild_tail(self) -> bool:
        """结果区整体重排；返回 False 表示限频，稍后还要再来。"""
        state = (bool(self._reason.strip()), len(self._raw))
        if state == self._tail_state:
            return True
        now = time.monotonic()
        if self._tail_state is not None and now - self._tail_time < self._TAIL_S:
            return False
        sel = QTextCursor(self.view.document())
        if self._tail_first is not None:
            # 替换旧尾部
            sel.setPosition(self._tail_first.position())
            sel.movePosition(QTextCursor.End, QTextCursor.KeepAnchor)
        elif self._reason_last is not None:
            # 还没有尾部：先分出一个空块，否则 insertHtml 会并进思考块里
            sel = QTextCursor(self._reason_last)
            sel.movePosition(QTextCursor.EndOfBlock)
            sel.insertBlock()
        self._tail_first = sel.block()
        sel.insertHtml(build_tail_html(self._raw, state[0]))
        self._tail_state = state
        self._tail_time = now
        return True

    def closeEvent(self, event) -> None:
        # 请求期间不允许关掉，避免用户以为任务被取消了。
        if self._allow_close:
            super().closeEvent(event)
        else:
            event.ignore()

    def reject(self) -> None:
        if self._allow_close:
            super().reject()


class RawTextDialog(QDialog):
    def __init__(self, title: str, text: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(860, 600)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setFont(QFont("Consolas", 9))
        view.setPlainText(text or "（AI 没有返回内容）")
        layout.addWidget(view, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        copy = QPushButton("复制全部")
        copy.clicked.connect(lambda: QApplication.clipboard().setText(view.toPlainText()))
        buttons.addButton(copy, QDialogButtonBox.ActionRole)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class AIFailureDialog(QDialog):
    """显示完整 AI 返回，并给出设置/离线两个动作。"""

    def __init__(
        self,
        message: str,
        raw: str = "",
        parent: QWidget | None = None,
        title: str = "AI 识图失败",
        offline: bool = True,
    ):
        super().__init__(parent)
        self.action = ""
        self.setWindowTitle(title)
        self.resize(860, 620)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        label = QLabel(message)
        label.setWordWrap(True)
        layout.addWidget(label)
        if raw:
            raw_label = QLabel("AI 完整返回：")
            raw_label.setObjectName("hint")
            layout.addWidget(raw_label)
            view = QPlainTextEdit()
            view.setReadOnly(True)
            view.setFont(QFont("Consolas", 9))
            view.setPlainText(raw)
            layout.addWidget(view, 1)
            copy = QPushButton("复制 AI 返回")
            copy.clicked.connect(
                lambda: QApplication.clipboard().setText(view.toPlainText())
            )
            layout.addWidget(copy)
        else:
            layout.addWidget(QLabel("（没有收到 AI 文本回复）"))
        buttons = QDialogButtonBox()
        if offline:
            offline_btn = buttons.addButton("改用离线识图", QDialogButtonBox.AcceptRole)
            offline_btn.clicked.connect(lambda: self._choose("offline"))
        settings = buttons.addButton("AI 设置", QDialogButtonBox.ActionRole)
        close = buttons.addButton("关闭", QDialogButtonBox.RejectRole)
        settings.clicked.connect(lambda: self._choose("settings"))
        close.clicked.connect(self.reject)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _choose(self, action: str) -> None:
        self.action = action
        self.accept()
