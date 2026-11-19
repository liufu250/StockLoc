"""后台 AI 请求线程：对格、读数、设置测试。"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from ..ai_client import AIClient, AIError, AISettings
from ..geometry import crop_cells
from ..ocr import CellResult


class AIWorker(QThread):
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self._fn = fn

    def run(self) -> None:
        try:
            self.done.emit(self._fn())
        except Exception as exc:
            self.failed.emit(str(exc))


class AIBomThread(QThread):
    """把杂乱 BOM 文本交给 AI 整理，后台跑，避免卡住导入窗口。"""

    chunk = Signal(str)
    reason = Signal(str)
    done = Signal(object)
    failed = Signal(str, str)

    def __init__(
        self,
        text: str,
        default_parent: str,
        settings: AISettings,
        parent=None,
    ):
        super().__init__(parent)
        self.text = text
        self.default_parent = default_parent
        self.settings = settings

    def run(self) -> None:
        try:
            rows, raw, skipped = AIClient(self.settings).parse_bom(
                self.text,
                self.default_parent,
                on_chunk=self.chunk.emit,
                on_reason=self.reason.emit,
            )
            self.done.emit((rows, raw, skipped))
        except AIError as exc:
            self.failed.emit(str(exc), getattr(exc, "raw", "") or "")
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc), "")


class AIBomMatchThread(QThread):
    """让 AI 从库存清单里挑 BOM 对应料；后台跑，避免卡住导入窗口。"""

    done = Signal(object)
    failed = Signal(str, str)

    def __init__(
        self,
        needs: list[dict],
        inventory: str,
        settings: AISettings,
        parent=None,
    ):
        super().__init__(parent)
        self.needs = needs
        self.inventory = inventory
        self.settings = settings

    def run(self) -> None:
        try:
            matches, raw = AIClient(self.settings).match_bom(
                self.needs, self.inventory
            )
            self.done.emit((matches, raw))
        except AIError as exc:
            self.failed.emit(str(exc), getattr(exc, "raw", "") or "")
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc), "")


class AIOrderThread(QThread):
    """把立创/淘宝订单交给 AI 解析成入库清单。"""

    chunk = Signal(str)
    reason = Signal(str)
    done = Signal(object)
    failed = Signal(str, str)

    def __init__(self, text: str, settings: AISettings, parent=None):
        super().__init__(parent)
        self.text = text
        self.settings = settings

    def run(self) -> None:
        try:
            rows, raw, skipped = AIClient(self.settings).parse_order(
                self.text, on_chunk=self.chunk.emit, on_reason=self.reason.emit
            )
            self.done.emit((rows, raw, skipped))
        except AIError as exc:
            self.failed.emit(str(exc), getattr(exc, "raw", "") or "")
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc), "")


class AIReorderThread(QThread):
    """按照片给被打乱的格位数据对位；结果先回对照表确认。"""

    chunk = Signal(str)
    reason = Signal(str)
    done = Signal(object)
    failed = Signal(str, str)

    def __init__(
        self,
        image_path: str,
        rows: int,
        cols: int,
        entries: list[dict],
        settings: AISettings,
        parent=None,
        thinking: str = "off",
    ):
        super().__init__(parent)
        self.image_path = image_path
        self.rows = rows
        self.cols = cols
        self.entries = entries
        self.settings = settings
        self.thinking = thinking

    def run(self) -> None:
        try:
            moves, raw = AIClient(self.settings).reorder_photo(
                self.image_path,
                self.rows,
                self.cols,
                self.entries,
                self.chunk.emit,
                on_reason=self.reason.emit,
                thinking=self.thinking,
            )
            self.done.emit((moves, raw))
        except AIError as exc:
            self.failed.emit(str(exc), getattr(exc, "raw", "") or "")
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc), "")


class AIOcrThread(QThread):
    progress = Signal(int, int)
    chunk = Signal(str)
    reason = Signal(str)
    done = Signal(object)
    failed = Signal(str, str)

    def __init__(
        self,
        image_path: str,
        quad,
        rows: int,
        cols: int,
        settings: AISettings,
        parent=None,
        thinking: str = "off",
    ):
        super().__init__(parent)
        self.image_path = image_path
        self.quad = quad
        self.rows = rows
        self.cols = cols
        self.settings = settings
        self.thinking = thinking
        self.workdir: str | None = None

    def run(self) -> None:
        try:
            self.workdir = tempfile.mkdtemp(prefix="stockloc_ai_")
            client = AIClient(self.settings)
            quad, confidence, result, raw_response = client.analyze_photo(
                self.image_path,
                self.rows,
                self.cols,
                self.quad,
                self.chunk.emit,
                on_reason=self.reason.emit,
                thinking=self.thinking,
            )
            self.quad = quad
            paths = crop_cells(
                self.image_path, quad, self.rows, self.cols, self.workdir, size=420
            )
            out: list[CellResult] = []
            for row in range(self.rows):
                for col in range(self.cols):
                    item = result.get((row, col), {})
                    out.append(
                        CellResult(
                            row=row,
                            col=col,
                            raw=str(item.get("raw") or ""),
                            crop=str(paths[row][col]),
                            pn=str(item.get("pn") or ""),
                            name=str(item.get("name") or ""),
                            spec=str(item.get("spec") or ""),
                            voltage=str(item.get("voltage") or ""),
                            note=str(item.get("note") or ""),
                            confidence=float(item.get("confidence") or 0.0),
                            source="AI",
                        )
                    )
                    self.progress.emit(row * self.cols + col + 1, self.rows * self.cols)
            self.done.emit((out, self.workdir, quad, confidence, raw_response))
        except Exception as exc:
            if self.workdir:
                shutil.rmtree(self.workdir, ignore_errors=True)
                self.workdir = None
            self.failed.emit(str(exc), getattr(exc, "raw", "") or "")
