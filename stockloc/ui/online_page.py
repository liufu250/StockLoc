"""内置嘉立创在线 EDA；自动接收它导出的离线焊接 HTML。"""

from __future__ import annotations

import sys
from pathlib import Path
from urllib.parse import urlparse

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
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
        QWebEngineScript,
        QWebEngineSettings,
    )
    from PySide6.QtWebEngineWidgets import QWebEngineView
except ImportError:  # 只装了 Essentials 时仍能打开程序
    QWebEngineDownloadRequest = None
    QWebEnginePage = None
    QWebEngineProfile = None
    QWebEngineScript = None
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


# 立创/嘉立创的登录、注册页路径；弹窗一旦离开这些路径、回到 lceda.cn 的应用页，
# 就说明登录完成（密码/扫码都走这套 passport 页面）。
_LOGIN_HOSTS = ("lceda.cn", "jlc.com")
_LOGIN_PATHS = (
    "/login",
    "/register",
    "/back-pwd",
    "/modify-pwd",
    "/set-phone",
    "/modify-phone",
    "/set-email",
    "/modify-email",
    "/logoff",
    "/window/",
    "/m/",
)

# 登录页在 iframe 里用 JLC_CAS_CLOSE_WINDOW_LOGIN 通知宿主关窗；弹窗里 window.top
# 就是自己，网站原本的关窗逻辑失效，这里补一个监听让登录页自带的关闭按钮能用。
POPUP_GUARD_JS = """
(function () {
  if (window.__stocklocPopupGuard) return;
  window.__stocklocPopupGuard = true;
  window.addEventListener("message", function (event) {
    var data = event.data;
    if (typeof data === "string") {
      try { data = JSON.parse(data); } catch (e) { return; }
    }
    if (!data || typeof data !== "object") return;
    if (data.type === "JLC_CAS_CLOSE_WINDOW_LOGIN" ||
        data.type === "JLC_CAS_CLOSE_WINDOW_FROZEN") {
      try { window.close(); } catch (e) {}
    }
  }, false);
})();
"""


def _host_matches(host: str, suffix: str) -> bool:
    host = (host or "").lower().rstrip(".")
    return host == suffix or host.endswith("." + suffix)


def _is_login_url(url: str) -> bool:
    """是不是立创/嘉立创的登录、注册等认证页（弹窗是否属于登录窗口）。"""
    try:
        parsed = urlparse(url or "")
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if not host or not any(_host_matches(host, suffix) for suffix in _LOGIN_HOSTS):
        return False
    path = (parsed.path or "/").lower()
    for prefix in _LOGIN_PATHS:
        if prefix.endswith("/"):
            if path.startswith(prefix):
                return True
        elif path == prefix or path.startswith(prefix + "/"):
            return True
    return False


def _login_finished(start_url: str, current_url: str) -> bool:
    """登录弹窗是不是已经回到 pro.lceda.cn 的应用页（登录成功）。"""
    if not _is_login_url(start_url) or not current_url:
        return False
    try:
        parsed = urlparse(current_url)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if not _host_matches(host, "lceda.cn"):
        return False
    return not _is_login_url(current_url)


class _Popup:
    """程序内弹窗状态；登录弹窗在登录成功后需要自动收掉并刷新主页面。"""

    def __init__(self, dialog: QDialog, start_url: str):
        self.dialog = dialog
        self.start_url = start_url
        self.last_url = start_url
        self.login = _is_login_url(start_url)
        self.login_done = False
        self.closed = False
        self.view = None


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
    _wv2_popup_nav = Signal(object, str, bool)
    _wv2_popup_close = Signal(object)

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
        self._popups: list[_Popup] = []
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
        self._wv2_popup_nav.connect(self._on_popup_nav)
        self._wv2_popup_close.connect(self._on_popup_close_request)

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

    def _wv2_child_hook(self, core, popup: _Popup | None = None) -> None:
        """弹窗视图：接管下载和继续弹窗；登录完成/页面要求关窗时收起弹窗。"""
        try:
            core.DownloadStarting += self._wv2_download_starting
            core.NewWindowRequested += self._wv2_new_window
        except Exception as exc:
            self._wv2_status.emit(f"弹窗里的下载无法接管：{exc}")
        if popup is None:
            return
        try:
            core.WindowCloseRequested += lambda *_args: self._wv2_popup_close.emit(popup)
        except Exception as exc:
            self._wv2_status.emit(f"弹窗关闭事件不可用：{exc}")
        try:
            core.NavigationCompleted += lambda sender, args: self._wv2_popup_nav.emit(
                popup,
                str(getattr(sender, "Source", "") or ""),
                bool(getattr(args, "IsSuccess", True)),
            )
        except Exception as exc:
            self._wv2_status.emit(f"弹窗跳转事件不可用：{exc}")
        try:
            core.AddScriptToExecuteOnDocumentCreatedAsync(POPUP_GUARD_JS)
        except Exception:
            pass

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
        dialog.setWindowTitle("嘉立创登录" if _is_login_url(url) else "嘉立创在线 · 弹窗")
        dialog.resize(1100, 760)
        box = QVBoxLayout(dialog)
        box.setContentsMargins(0, 0, 0, 0)
        popup = _Popup(dialog, url)
        self._popups.append(popup)

        def hook(core, popup=popup):
            self._wv2_child_hook(core, popup)

        try:
            view = QtWebView2Widget(
                parent=dialog,
                url=url,
                user_data_folder=str(self._wv2_dir),
                handle_new_window=False,
                context_menus=True,
                init_settings_hook=hook,
            )
        except Exception as exc:
            self._drop_popup(popup)
            dialog.deleteLater()
            self.status.setText(f"无法打开立创弹窗：{exc}")
            return
        popup.view = view
        box.addWidget(view)
        dialog.destroyed.connect(lambda: self._drop_popup(popup))
        dialog.show()
        if popup.login:
            self.status.setText("已打开立创登录窗口；登录完成后会自动关闭并刷新编辑器。")

    def _drop_popup(self, popup: _Popup) -> None:
        popup.closed = True
        try:
            self._popups.remove(popup)
        except ValueError:
            pass

    def _on_popup_nav(self, popup: _Popup, url: str, ok: bool) -> None:
        """弹窗每次跳转：登录页转到应用页就说明登录成功，直接收掉。

        弹窗是独立的 WebView2 控件，没有 window.opener，网站登录成功后只会把自己
        导航到 /editor，不会通知宿主关窗；这里按地址变化替它收尾。
        """
        if popup.closed:
            return
        if url:
            popup.last_url = url
        if not ok:
            return
        if not popup.login and popup.start_url in ("", "about:blank"):
            # window.open() 先开空白页、再在页面里跳到登录页的情况。
            if _is_login_url(url):
                popup.start_url = url
                popup.login = True
                popup.dialog.setWindowTitle("嘉立创登录")
                self.status.setText("已打开立创登录窗口；登录完成后会自动关闭并刷新编辑器。")
            return
        if not popup.login:
            return
        if _login_finished(popup.start_url, popup.last_url):
            popup.login_done = True
            self._close_popup(popup)

    def _on_popup_close_request(self, popup: _Popup) -> None:
        """网站自己调 window.close()：按当前地址判断是不是登录成功后的关闭。"""
        if popup.closed:
            return
        if popup.login and _login_finished(popup.start_url, popup.last_url):
            popup.login_done = True
        self._close_popup(popup)

    def _close_popup(self, popup: _Popup) -> None:
        if popup.closed:
            return
        popup.closed = True
        try:
            popup.dialog.close()
        except RuntimeError:
            pass
        if popup.login_done:
            QTimer.singleShot(300, self._refresh_after_login)

    def _refresh_after_login(self) -> None:
        """登录 Cookie 已在同一 profile 里；主页面若还没显示已登录就刷新一次。"""
        self.status.setText("登录完成，正在确认编辑器登录状态…")
        if self._using_web2 and self._web2 is not None:
            try:
                self._web2.evaluate_js(
                    "return !!(document.querySelector('#userbar.logined'));",
                    self._after_login_probe,
                )
            except Exception as exc:
                self.status.setText(f"登录完成，刷新编辑器失败：{exc}")
        elif self._view is not None:
            try:
                self._view.page().runJavaScript(
                    "!!(document.querySelector && document.querySelector('#userbar.logined'))",
                    self._after_login_probe,
                )
            except Exception as exc:
                self.status.setText(f"登录完成，刷新编辑器失败：{exc}")

    def _after_login_probe(self, result) -> None:
        logined = False
        if isinstance(result, dict):
            logined = bool(result.get("result"))
        elif result is not None:
            logined = bool(result)
        if logined:
            self.status.setText("已登录嘉立创账号。")
            return
        self.reload()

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
        popup = _Popup(dialog, "")
        popup.view = view
        self._popups.append(popup)
        view.setPage(page)
        self._apply_settings(view.settings())
        box.addWidget(view)
        dialog.destroyed.connect(lambda: self._drop_popup(popup))
        close_signal = getattr(page, "windowCloseRequested", None)
        if close_signal is not None:
            close_signal.connect(lambda *_: self._on_popup_close_request(popup))
        page.urlChanged.connect(
            lambda url, popup=popup: self._on_webengine_popup_url(popup, url.toString())
        )
        self._add_webengine_popup_guard(page)
        dialog.show()
        return page

    def _on_webengine_popup_url(self, popup: _Popup, url: str) -> None:
        """WebEngine 的弹窗拿到第一个真实网址后才能判断是不是登录窗口。"""
        if popup.closed or not url:
            return
        if not popup.start_url:
            if not url.lower().startswith(("http://", "https://")):
                return
            popup.start_url = url
            popup.last_url = url
            popup.login = _is_login_url(url)
            if popup.login:
                popup.dialog.setWindowTitle("嘉立创登录")
                self.status.setText("已打开立创登录窗口；登录完成后会自动关闭并刷新编辑器。")
            return
        popup.last_url = url
        if popup.login and _login_finished(popup.start_url, url):
            popup.login_done = True
            self._close_popup(popup)

    def _add_webengine_popup_guard(self, page) -> None:
        # 只插到弹窗自己的 page.scripts()，不能动 profile 的全局脚本。
        if QWebEngineScript is None:
            return
        try:
            script = QWebEngineScript()
            script.setName("stockloc_popup_guard")
            script.setSourceCode(POPUP_GUARD_JS)
            script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentReady)
            script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
            script.setRunsOnSubFrames(False)
            page.scripts().insert(script)
        except Exception:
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
