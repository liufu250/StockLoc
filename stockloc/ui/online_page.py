"""内置嘉立创在线 EDA；自动接收它导出的离线焊接 HTML。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

try:
    from PySide6.QtWebEngineCore import (
        QWebEngineDownloadRequest,
        QWebEnginePage,
        QWebEngineProfile,
        QWebEngineSettings,
    )
    from PySide6.QtWebEngineWidgets import QWebEngineView
except ImportError:  # 只装了 Essentials 时仍能打开程序
    QWebEngineDownloadRequest = None
    QWebEnginePage = None
    QWebEngineProfile = None
    QWebEngineSettings = None
    QWebEngineView = None

from ..store import Store

ONLINE_URL = "https://pro.lceda.cn/editor"

HELP_TEXT = (
    "登录嘉立创在线编辑器，打开 PCB；再点「工具 → 焊接辅助工具 → 导出 → 离线 Html」。"
    "程序会自动接收这个 HTML，并在「焊接」页「已焊接」旁加上「元件位置」列后打开。"
)


def _html_download(name: str) -> bool:
    suffix = Path(name or "").suffix.lower()
    return suffix in {".html", ".htm"}


def _safe_download_path(folder: Path, name: str) -> Path:
    raw = Path(name or "lceda_weld.html").name
    if not _html_download(raw):
        raw = "lceda_weld.html"
    stem = Path(raw).stem or "lceda_weld"
    target = folder / f"{stem}.html"
    index = 2
    while target.exists():
        target = folder / f"{stem}_{index}.html"
        index += 1
    return target


class _OnlinePage(QWebEnginePage):
    def __init__(self, profile, parent, child_factory):
        super().__init__(profile, parent)
        self._child_factory = child_factory

    def createWindow(self, _type):
        # 焊接辅助工具/登录可能弹出新窗口；给同一个 profile，Cookie 和下载都能共用。
        return self._child_factory()


class OnlinePage(QWidget):
    """把 pro.lceda.cn 放进桌面软件里，并接收它导出的离线 HTML。"""

    htmlReady = Signal(str)

    def __init__(self, store: Store, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self.export_dir = Path(store.path).parent / "exports"
        self._view: QWebEngineView | None = None
        self._profile = None
        self._children: list[QDialog] = []
        self._downloads: list = []
        self._done: set[str] = set()
        self._loaded_once = False

        title = QLabel("立创在线 EDA")
        title.setObjectName("section")

        hint = QLabel(HELP_TEXT)
        hint.setObjectName("hint")
        hint.setWordWrap(True)

        self.status = QLabel("切换到本页后加载嘉立创在线编辑器。")
        self.status.setObjectName("hint")
        self.status.setWordWrap(True)

        self.reload_btn = QPushButton("重新加载")
        self.reload_btn.clicked.connect(self.reload)

        top = QHBoxLayout()
        top.setSpacing(10)
        top.addWidget(title)
        top.addWidget(hint, 1)
        top.addWidget(self.reload_btn)

        self.stack = QVBoxLayout()
        self.stack.setContentsMargins(0, 0, 0, 0)
        self.stack.setSpacing(0)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        layout.addLayout(top)
        layout.addWidget(self.status)
        layout.addLayout(self.stack, 1)

        self._make_web()

    def _make_web(self) -> None:
        if QWebEngineView is None:
            self.status.setText(
                "当前 PySide6 没有 Qt WebEngine，无法内置在线立创 EDA。"
                "请安装 PySide6-Addons 后重新打开程序。"
            )
            return
        self.export_dir.mkdir(parents=True, exist_ok=True)
        # 在线编辑器使用默认 WebEngine profile；焊接页的本地 HTML 也共用它。
        self._profile = QWebEngineProfile.defaultProfile()
        self._profile.downloadRequested.connect(self._on_download)

        page = _OnlinePage(self._profile, self, self._new_child_page)
        self._view = QWebEngineView(self)
        self._view.setPage(page)
        self._apply_settings(self._view.settings())
        self._view.loadFinished.connect(self._load_finished)
        self.stack.addWidget(self._view)

    def _apply_settings(self, settings) -> None:
        for attr_name in (
            "JavascriptEnabled",
            "JavascriptCanOpenWindows",
            "WebGLEnabled",
            "Accelerated2dCanvasEnabled",
            "LocalContentCanAccessRemoteUrls",
        ):
            attr = getattr(QWebEngineSettings.WebAttribute, attr_name, None)
            if attr is not None:
                try:
                    settings.setAttribute(attr, True)
                except Exception:
                    pass

    def _new_child_page(self):
        dialog = QDialog(self)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.setWindowTitle("嘉立创在线 · 弹窗")
        dialog.resize(1100, 760)
        box = QVBoxLayout(dialog)
        box.setContentsMargins(0, 0, 0, 0)
        view = QWebEngineView(dialog)
        page = QWebEnginePage(self._profile, view)
        view.setPage(page)
        self._apply_settings(view.settings())
        box.addWidget(view)
        self._children.append(dialog)
        dialog.destroyed.connect(lambda: self._drop_child(dialog))
        dialog.show()
        return page

    def _drop_child(self, dialog: QDialog) -> None:
        try:
            self._children.remove(dialog)
        except ValueError:
            pass

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._loaded_once:
            return
        self._loaded_once = True
        if self._view is not None:
            self.status.setText("正在加载嘉立创在线编辑器…")
            self._view.load(QUrl(ONLINE_URL))

    def reload(self) -> None:
        if self._view is None:
            return
        self.status.setText("正在重新加载嘉立创在线编辑器…")
        self._view.load(QUrl(ONLINE_URL))

    def _load_finished(self, ok: bool) -> None:
        if not ok:
            self.status.setText("嘉立创在线编辑器加载失败；检查网络后点「重新加载」。")
            return
        self.status.setText(
            "已加载。登录后打开 PCB，再在「工具 → 焊接辅助工具 → 导出 → 离线 Html」导出；"
            "下载的 HTML 会自动送到焊接页。"
        )

    # ---------------- 离线 HTML 下载 ----------------
    def _on_download(self, item) -> None:
        if QWebEngineDownloadRequest is None:
            return
        name = item.downloadFileName() or item.suggestedFileName() or ""
        if name and not _html_download(name):
            # 不是焊接 HTML；按浏览器默认下载，不接管。
            self.status.setText(f"已开始下载 {name}（不是 HTML，未接管）。")
            item.accept()
            return
        try:
            target = _safe_download_path(self.export_dir, name)
        except OSError as exc:
            self.status.setText(f"无法准备下载目录：{exc}")
            item.cancel()
            return
        item.setDownloadDirectory(str(target.parent))
        item.setDownloadFileName(target.name)
        item.accept()
        self._downloads.append(item)
        item.isFinishedChanged.connect(
            lambda item=item, target=target: self._download_finished(item, target)
        )
        self.status.setText(f"正在接收离线 HTML：{target.name}")

    def _download_finished(self, item, target: Path) -> None:
        if str(target) in self._done:
            return
        state = item.state()
        completed = (
            QWebEngineDownloadRequest is not None
            and state == QWebEngineDownloadRequest.DownloadState.DownloadCompleted
        )
        if completed and target.is_file() and target.stat().st_size > 0:
            self._done.add(str(target))
            self.status.setText(f"已接收 {target.name}，正在焊接页打开…")
            self.htmlReady.emit(str(target))
        else:
            reason = ""
            try:
                reason = item.interruptReasonString()
            except Exception:
                pass
            self.status.setText(f"离线 HTML 下载失败。{reason}".strip())
        try:
            self._downloads.remove(item)
        except ValueError:
            pass
        item.deleteLater()
