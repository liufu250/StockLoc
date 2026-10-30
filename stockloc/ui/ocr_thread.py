"""在后台线程跑系统 OCR（Windows OCR / macOS Vision），避免识图时卡住界面。"""

from __future__ import annotations

from PySide6.QtCore import QThread, Signal

from ..ocr import recognize_cells


class OcrThread(QThread):
    progress = Signal(int, int)
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, image_path: str, rect, rows: int, cols: int, parent=None, quad=None):
        super().__init__(parent)
        self.image_path = image_path
        self.rect = rect
        self.rows = rows
        self.cols = cols
        self.quad = quad

    def run(self) -> None:
        try:
            results, workdir = recognize_cells(
                self.image_path,
                self.rect,
                self.rows,
                self.cols,
                progress=lambda done, total: self.progress.emit(done, total),
                quad=self.quad,
            )
            self.done.emit((results, workdir))
        except Exception as exc:  # OCR/WinRT 的异常类型很多，统一给用户看文字
            self.failed.emit(str(exc))
