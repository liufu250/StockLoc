"""内置嘉立创在线 EDA；自动接收它导出的离线焊接 HTML。"""

from __future__ import annotations

import sys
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

try:  # Windows 默认用 Edge 内核（WebView2）：立创编辑器是重度 canvas/WebGL，Edge 走 GPU 更稳
    if sys.platform == "win32":
        from qtwebview2 import QtWebView2Widget
    else:
        QtWebView2Widget = None
except Exception:  # 没装 qtwebview2 或 .NET 运行库加载失败
    QtWebView2Widget = None

from ..store import Store

ONLINE_URL = "https://pro.lceda.cn/editor"

HELP_TEXT = (
    "登录嘉立创在线编辑器，打开 PCB；再点「工具 → 焊接辅助工具 → 导出 → 离线 Html」。"
    "程序会自动接收这个 HTML，并在「焊接」页「已焊接」旁加上「元件位置」列后打开。"
)

NO_WEB_TEXT = (
    (
        "当前 PySide6 没有 Qt WebEngine，无法内置在线立创 EDA。"
        "请安装完整版：pip install PySide6-Addons（macOS 没有 qtwebview2，只能走 Qt WebEngine），"
        "装好后重新打开程序。"
    )
    if sys.platform == "darwin"
    else (
        "当前 PySide6 没有 Qt WebEngine，Windows 上也没有 qtwebview2，无法内置在线立创 EDA。"
        "请安装 PySide6-Addons（或 pip install qtwebview2）后重新打开程序。"
    )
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
    # WebView2 的事件在 .NET 线程上回调，统一用信号转回 Qt 主线程再动界面。
    _wv2_nav = Signal(bool)
    _wv2_status = Signal(str)
    _wv2_file = Signal(str)
    _wv2_failed = Signal(str)
    _wv2_popup = Signal(str)

    def __init__(self, store: Store, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self.export_dir = Path(store.path).parent / "exports"
        self._view: QWebEngineView | None = None
        self._web2 = None
        self._using_web2 = False
        self._wv2_dir = Path(store.path).parent / "webview2"
        self._wv2_hook_error = ""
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

        self._wv2_nav.connect(self._load_finished)
        self._wv2_status.connect(self.status.setText)
        self._wv2_file.connect(self._download_ready)
        self._wv2_failed.connect(self._download_failed)
        self._wv2_popup.connect(self._open_web2_popup)

        self._make_web()

    # ---------------- 内核选择 ----------------
    def _make_web(self) -> None:
        if QtWebView2Widget is None and QWebEngineView is None:
            self.status.setText(NO_WEB_TEXT)
            return
        try:
            self.export_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.status.setText(f"无法创建下载目录：{exc}")
            return
        if QtWebView2Widget is not None and self._make_web2():
            return
        self._make_webengine()

    def _make_web2(self) -> bool:
        """Edge 内核（WebView2）；用户数据放在 data/webview2，登录态跟程序数据一起走。"""
        try:
            self._wv2_dir.mkdir(parents=True, exist_ok=True)
            view = QtWebView2Widget(
                parent=self,
                user_data_folder=str(self._wv2_dir),
                # 弹窗自己接管（开程序内窗口），不交给系统浏览器
                handle_new_window=False,
                context_menus=True,
                init_settings_hook=self._wv2_hook,
            )
        except Exception as exc:
            self._wv2_hook_error = f"启动失败：{exc}"
            return False
        view.bridge.initialization_done.connect(self._wv2_init_done)
        self._web2 = view
        self._using_web2 = True
        self.stack.addWidget(view)
        return True

    def _make_webengine(self) -> None:
        if QWebEngineView is None or self._view is not None:
            return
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

    # ---------------- WebView2 接管 ----------------
    def _wv2_hook(self, core) -> None:
        """CoreWebView2 就绪后接管下载、弹窗和导航结果；接不上就退回 WebEngine。"""
        try:
            core.DownloadStarting += self._wv2_download_starting
            core.NewWindowRequested += self._wv2_new_window
            core.NavigationCompleted += self._wv2_navigation_done
        except Exception as exc:
            self._wv2_hook_error = f"下载/弹窗接口不可用：{exc}"

    def _wv2_child_hook(self, core) -> None:
        """弹窗视图：只需要下载和继续弹窗；用户数据和主视图是同一份。"""
        try:
            core.DownloadStarting += self._wv2_download_starting
            core.NewWindowRequested += self._wv2_new_window
        except Exception as exc:
            self._wv2_status.emit(f"弹窗里的下载无法接管：{exc}")

    def _wv2_init_done(self, ok: bool, message: str) -> None:
        if ok and not self._wv2_hook_error:
            return
        reason = message or self._wv2_hook_error or "Edge 内核启动失败"
        self._drop_web2(reason)

    def _drop_web2(self, reason: str) -> None:
        """Edge 内核起不来：拆掉原生窗口，退回 Qt WebEngine，并在界面说明。"""
        view, self._web2 = self._web2, None
        self._using_web2 = False
        if view is not None:
            self.stack.removeWidget(view)
            view.deleteLater()
        self._make_webengine()
        if self._loaded_once and self._view is not None:
            self._view.load(QUrl(ONLINE_URL))
        self.status.setText(
            f"Edge 内核（WebView2）不可用：{reason}。已改用 Qt 内置内核，滚动和 3D 可能更吃力。"
        )

    def _wv2_navigation_done(self, _sender, args) -> None:
        try:
            ok = bool(args.IsSuccess)
        except Exception:
            ok = True
        self._wv2_nav.emit(ok)

    def _wv2_new_window(self, _sender, args) -> None:
        """登录/焊接辅助工具的 window.open：开程序内窗口，不放到系统浏览器。"""
        uri = str(getattr(args, "Uri", "") or "")
        if not uri:
            # about:blank 这类空弹窗拿不到内容可以托管，交给 WebView2 自己的窗口。
            return
        self._wv2_popup.emit(uri)
        args.Handled = True

    def _open_web2_popup(self, url: str) -> None:
        dialog = QDialog(self)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.setWindowTitle("嘉立创在线 · 弹窗")
        dialog.resize(1100, 760)
        box = QVBoxLayout(dialog)
        box.setContentsMargins(0, 0, 0, 0)
        view = QtWebView2Widget(
            parent=dialog,
            url=url,
            user_data_folder=str(self._wv2_dir),
            handle_new_window=False,
            context_menus=True,
            init_settings_hook=self._wv2_child_hook,
        )
        box.addWidget(view)
        self._children.append(dialog)
        dialog.destroyed.connect(lambda: self._drop_child(dialog))
        dialog.show()

    # ---------------- 离线 HTML 下载（WebView2） ----------------
    def _wv2_download_starting(self, _sender, args) -> None:
        """WebView2 的下载入口：HTML 收进 exports，其它文件交给 Edge 默认下载。"""
        try:
            item = args.DownloadOperation
            name = Path(str(args.ResultFilePath or "")).name
            if not _html_download(name):
                self._wv2_status.emit(f"已开始下载 {name}（不是 HTML，未接管）。")
                return
            target = _safe_download_path(self.export_dir, name)
            args.ResultFilePath = str(target)
            args.Handled = True  # 自己接管，不弹 Edge 的下载条
        except Exception as exc:
            self._wv2_failed.emit(f"无法接管这次下载：{exc}")
            args.Cancel = True
            return
        item.StateChanged += lambda sender, _args: self._wv2_download_state(sender, target)
        self._wv2_status.emit(f"正在接收离线 HTML：{target.name}")

    def _wv2_download_state(self, item, target: Path) -> None:
        try:
            state = str(item.State)
        except Exception:
            return
        if "Completed" in state:
            try:
                size = target.stat().st_size
            except OSError:
                size = 0
            if size > 0:
                self._wv2_file.emit(str(target))
            else:
                self._wv2_failed.emit("下载完成但文件为空")
        elif "Interrupted" in state:
            self._wv2_failed.emit(str(getattr(item, "InterruptReason", "")))

    def _download_ready(self, path: str) -> None:
        if path in self._done:
            return
        self._done.add(path)
        target = Path(path)
        self.status.setText(f"已接收 {target.name}，正在焊接页打开…")
        self.htmlReady.emit(path)

    def _download_failed(self, reason: str) -> None:
        self.status.setText(f"离线 HTML 下载失败。{reason}".strip())

    # ---------------- 弹窗（WebEngine） ----------------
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

    # ---------------- 加载 ----------------
    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._loaded_once:
            return
        self._loaded_once = True
        self.status.setText("正在加载嘉立创在线编辑器…")
        if self._using_web2 and self._web2 is not None:
            self._web2.load_url(ONLINE_URL)
        elif self._view is not None:
            self._view.load(QUrl(ONLINE_URL))

    def reload(self) -> None:
        self.status.setText("正在重新加载嘉立创在线编辑器…")
        if self._using_web2 and self._web2 is not None:
            self._web2.reload()
        elif self._view is not None:
            self._view.load(QUrl(ONLINE_URL))

    def _load_finished(self, ok: bool) -> None:
        if not ok:
            self.status.setText("嘉立创在线编辑器加载失败；检查网络后点「重新加载」。")
            return
        self.status.setText(
            "已加载。登录后打开 PCB，再在「工具 → 焊接辅助工具 → 导出 → 离线 Html」导出；"
            "下载的 HTML 会自动送到焊接页。"
        )

    # ---------------- 离线 HTML 下载（WebEngine） ----------------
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
