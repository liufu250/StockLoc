"""启动登录：用 WebDAV 账号验证并进入已同步的库存库。

没有本地账户，也没有自建服务；登录 = 对 ``<地址>/stockloc/<库标识>/`` 做一次
PROPFIND，目录不存在就 MKCOL，并保证 ``manifest.json`` 在。验证通过才允许
``main.py`` 创建 ``Store`` 和主窗口，所以取消/失败时不会留下半初始化的数据库。

网络请求全部在 ``QThreadPool`` 里跑；UI 线程只收结果。密码只会在勾选
「记住密码」时交给 ``dav.config`` 用系统凭据（DPAPI / 钥匙串）加密落盘。
"""

from __future__ import annotations

import re
import threading
from dataclasses import replace

from PySide6.QtCore import (
    QEventLoop,
    QObject,
    QRunnable,
    QThreadPool,
    QTimer,
    Signal,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..dav import DavAuthError, DavClient, DavError, ensure_library
from ..dav.config import (
    DavSettings,
    load_settings,
    normalize_base_url,
    save_settings,
)

LIBRARY_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
LOGIN_TIMEOUT = 15.0

LOGIN_QSS = """
QFrame#card { background: #ffffff; border: 1px solid #e2e7ef; border-radius: 12px; }
QLabel#loginTitle { font-size: 16pt; font-weight: 600; color: #1b2331; }
QLabel#hint { color: #7a8497; }
"""


def normalize_login_url(text: str) -> str:
    """校验协议与主机名，并补上结尾斜杠；不改大小写（WebDAV 路径可能区分大小写）。"""
    url = (text or "").strip()
    if not url:
        raise ValueError("请填 WebDAV 服务器地址")
    if any(ch.isspace() for ch in url):
        raise ValueError("服务器地址不能有空格")
    if not re.match(r"^https?://", url, re.IGNORECASE):
        raise ValueError("服务器地址要以 http:// 或 https:// 开头")
    host = url.split("://", 1)[1].split("/", 1)[0]
    if not host:
        raise ValueError("服务器地址缺少主机名")
    if not url.endswith("/"):
        url += "/"
    return url


def validate_library(text: str) -> str:
    """库标识会进 URL 路径，只接受小写字母/数字/下划线/横线。"""
    value = (text or "").strip()
    if not value:
        raise ValueError("请填库标识（两台设备填同一个）")
    if not LIBRARY_RE.fullmatch(value):
        raise ValueError("库标识只能用小写字母、数字、下划线或横线（1-32 位）")
    return value


def describe_login_error(exc: Exception) -> str:
    """把底层错误翻成用户能处理的一句话。"""
    if isinstance(exc, DavAuthError):
        return "账号或密码不对（坚果云要用应用密码）"
    status = int(getattr(exc, "status", 0) or 0)
    if status in (401, 403):
        return "账号或密码不对（坚果云要用应用密码）"
    if status == 429:
        return "服务器正忙（429），请稍后重试"
    if status == 404:
        return "服务器上找不到这个 WebDAV 目录，请检查地址"
    if status >= 500:
        return f"服务器出错（HTTP {status}），请稍后重试"
    if status == 0:
        return f"连不上服务器：{exc}"
    return str(exc)


class LoginSignals(QObject):
    done = Signal(object)
    failed = Signal(str)


class LoginJob(QRunnable):
    """后台验证一组 WebDAV 登录信息；不碰本机数据库。"""

    def __init__(
        self,
        settings: DavSettings,
        signals: LoginSignals,
        *,
        timeout: float = LOGIN_TIMEOUT,
    ):
        super().__init__()
        self.settings = settings
        self.signals = signals
        self.timeout = float(timeout)
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:
        if self.cancel_event.is_set():
            return
        try:
            url = normalize_login_url(self.settings.base_url)
            library = validate_library(self.settings.library)
            client = DavClient(
                normalize_base_url(url),
                self.settings.username,
                self.settings.password,
                timeout=self.timeout,
            )
            info = ensure_library(client, library)
        except ValueError as exc:
            self._emit(self.signals.failed, str(exc))
        except DavError as exc:
            self._emit(self.signals.failed, describe_login_error(exc))
        except Exception as exc:  # 证书/代理等意外错误也不该让登录窗口卡住
            self._emit(self.signals.failed, f"登录失败：{exc}")
        else:
            if not self.cancel_event.is_set():
                self._emit(self.signals.done, info)

    @staticmethod
    def _emit(signal, value) -> None:
        try:
            signal.emit(value)
        except RuntimeError:
            pass  # 窗口已经销毁：结果丢掉即可


class _ProbeReceiver(QObject):
    """自动登录的一次性等待器（QEventLoop 留在主线程）。"""

    def __init__(self):
        super().__init__()
        self.loop = QEventLoop()
        self.ok = False
        self.message = ""
        self.info = None
        self.finished = False

    def on_done(self, info) -> None:
        self.ok = True
        self.info = info
        self.finished = True
        self.loop.quit()

    def on_failed(self, message: str) -> None:
        self.ok = False
        self.message = str(message)
        self.finished = True
        self.loop.quit()

    def on_timeout(self) -> None:
        if not self.finished:
            self.message = "连不上服务器（验证超时）"
            self.finished = True
        self.loop.quit()


def probe_login(
    settings: DavSettings, *, timeout: float = LOGIN_TIMEOUT
) -> tuple[bool, str, object | None]:
    """同步等一次登录验证（只用于启动时自动登录；主线程仍会跑事件循环）。"""
    signals = LoginSignals()
    receiver = _ProbeReceiver()
    signals.done.connect(receiver.on_done)
    signals.failed.connect(receiver.on_failed)
    job = LoginJob(settings, signals, timeout=timeout)
    pool = QThreadPool()
    pool.setMaxThreadCount(1)
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(receiver.on_timeout)
    pool.start(job)
    timer.start(int((timeout + 1.0) * 1000))
    receiver.loop.exec()
    timer.stop()
    job.cancel()
    pool.waitForDone(2000)
    pool.clear()
    if not receiver.finished:
        return False, "连不上服务器（验证超时）", None
    return receiver.ok, receiver.message, receiver.info


class LoginDialog(QDialog):
    """登录窗：地址 / 账号 / 密码 / 库标识 / 记住密码。"""

    def __init__(
        self,
        settings: DavSettings | None = None,
        parent: QWidget | None = None,
        *,
        error: str = "",
    ):
        super().__init__(parent)
        self._loaded = settings or load_settings()
        self._result: DavSettings | None = None
        self._pending: DavSettings | None = None
        self._job: LoginJob | None = None
        self._running = False
        self._cancelled = False
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)

        self.setWindowTitle("登录 · 库位与 BOM 分析")
        self.setMinimumWidth(460)
        self.resize(480, 0)
        self.setStyleSheet(LOGIN_QSS)

        title = QLabel("登录 WebDAV 库存库")
        title.setObjectName("loginTitle")
        subtitle = QLabel(
            "库存通过你自己的 WebDAV 目录同步（坚果云 / Nextcloud / 群晖都行），"
            "不需要另外注册账本服务。两台设备填同一个地址、同一个库标识，就是同一个库。"
        )
        subtitle.setObjectName("hint")
        subtitle.setWordWrap(True)

        self.base_url = QLineEdit()
        self.base_url.setPlaceholderText("https://dav.jianguoyun.com/dav/")
        self.username = QLineEdit(self._loaded.username)
        self.username.setPlaceholderText("账号 / 邮箱")
        self.password = QLineEdit(self._loaded.password)
        self.password.setEchoMode(QLineEdit.Password)
        self.password.setPlaceholderText("应用密码（坚果云不要填登录密码）")
        show = QPushButton("显示")
        show.setFixedWidth(52)
        show.setCheckable(True)
        show.toggled.connect(
            lambda on: self.password.setEchoMode(
                QLineEdit.Normal if on else QLineEdit.Password
            )
        )
        password_row = QHBoxLayout()
        password_row.setSpacing(6)
        password_row.addWidget(self.password, 1)
        password_row.addWidget(show)

        self.library = QLineEdit(self._loaded.library or "default")
        self.library.setPlaceholderText("default")
        self.library.setMaximumWidth(220)
        library_hint = QLabel("两台设备填同一个库标识（小写字母/数字/下划线/横线）就是同一个库。")
        library_hint.setObjectName("hint")
        library_hint.setWordWrap(True)

        self.remember = QCheckBox("记住密码（下次启动免登录）")
        self.remember.setChecked(
            self._loaded.remember if self._loaded.configured else bool(self._loaded.password)
        )
        if not self._loaded.configured:
            self.remember.setChecked(True)

        form = QFormLayout()
        form.setSpacing(8)
        form.addRow("服务器地址", self.base_url)
        form.addRow("账号", self.username)
        form.addRow("密码", password_row)
        form.addRow("库标识", self.library)

        card = QFrame()
        card.setObjectName("card")
        card_box = QVBoxLayout(card)
        card_box.setContentsMargins(16, 14, 16, 14)
        card_box.setSpacing(8)
        card_box.addLayout(form)
        card_box.addWidget(self.remember)
        card_box.addWidget(library_hint)

        self.status = QLabel(error)
        self.status.setWordWrap(True)
        self.status.setVisible(bool(error))

        self.login_btn = QPushButton("登录")
        self.login_btn.setObjectName("accent")
        self.login_btn.setDefault(True)
        self.login_btn.clicked.connect(self._login)
        self.cancel_btn = QPushButton("退出")
        self.cancel_btn.clicked.connect(self.reject)

        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(self.cancel_btn)
        footer.addWidget(self.login_btn)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)
        layout.addWidget(title)
        layout.addWidget(subtitle)
        layout.addWidget(card)
        layout.addWidget(self.status)
        layout.addLayout(footer)

        for field in (self.base_url, self.username, self.password, self.library):
            field.returnPressed.connect(self._login)
        self._fill_fields()
        if error:
            self._set_status(error, error=True)
        self.password.setFocus()

    # ---------------- 界面 ----------------
    def _fill_fields(self) -> None:
        url = normalize_base_url(self._loaded.base_url)
        self.base_url.setText(url + "/" if url else "")
        self.library.setText(self._loaded.library or "default")

    def _set_status(self, text: str, *, error: bool = False, ok: bool = False) -> None:
        self.status.setText(text)
        self.status.setVisible(bool(text))
        color = "#c62828" if error else ("#197a45" if ok else "#7a8497")
        self.status.setStyleSheet(f"color: {color};")

    def _set_busy(self, busy: bool) -> None:
        self._running = busy
        for widget in (
            self.base_url,
            self.username,
            self.password,
            self.library,
            self.remember,
            self.login_btn,
            self.cancel_btn,
        ):
            widget.setEnabled(not busy)

    def result_settings(self) -> DavSettings | None:
        return self._result

    # ---------------- 登录 ----------------
    def _collect(self) -> DavSettings:
        return DavSettings(
            enabled=True,
            base_url=self.base_url.text().strip(),
            username=self.username.text().strip(),
            password=self.password.text(),
            library=self.library.text().strip(),
            remember=self.remember.isChecked(),
        )

    def _login(self) -> None:
        if self._running:
            return
        self._cancelled = False
        try:
            url = normalize_login_url(self.base_url.text())
            library = validate_library(self.library.text())
        except ValueError as exc:
            self._set_status(str(exc), error=True)
            return

        self.base_url.setText(url)
        self.library.setText(library)
        settings = replace(
            self._collect(),
            base_url=normalize_base_url(url),
            library=library,
        )
        self._pending = settings
        self._set_busy(True)
        self._set_status("正在验证账号并检查库目录…")

        signals = LoginSignals()
        signals.done.connect(self._on_done)
        signals.failed.connect(self._on_failed)
        self._job = LoginJob(settings, signals)
        self._pool.start(self._job)

    def _on_done(self, info) -> None:
        self._job = None
        self._set_busy(False)
        if self._cancelled:
            return
        if self._pending is None:
            self._set_status("登录状态已重置，请重试", error=True)
            return
        settings = replace(self._pending, enabled=True)
        try:
            save_settings(settings)
        except Exception as exc:
            # 存不下密码也要让本次登录可用；下次启动再填一次。
            self._set_status(f"已登录，但登录信息未能保存：{exc}", error=True)
        self._result = settings
        if getattr(info, "created", False):
            self._set_status(
                f"已创建库 {settings.library}，正在进入…", ok=True
            )
        self.accept()

    def _on_failed(self, message: str) -> None:
        self._job = None
        self._set_busy(False)
        if self._cancelled:
            return
        self._set_status(message, error=True)
        if "密码" in message or "账号" in message:
            self.password.selectAll()
            self.password.setFocus()
        else:
            self.base_url.setFocus()

    def _cancel_job(self) -> None:
        if self._job is not None:
            self._job.cancel()
            self._job = None

    def done(self, result: int) -> None:
        # 取消/关闭时停掉后台任务；已经发出的请求由 timeout 收尾。
        if result != QDialog.DialogCode.Accepted:
            self._cancelled = True
            self._cancel_job()
            self._pool.clear()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._cancel_job()
        super().closeEvent(event)


def ensure_login(
    parent: QWidget | None = None,
    settings: DavSettings | None = None,
) -> DavSettings | None:
    """启动门：能自动登录就直接返回，否则弹登录窗；取消返回 None。"""
    settings = settings or load_settings()
    error = ""
    if settings.remember and settings.configured:
        if settings.password:
            ok, message, _info = probe_login(settings)
            if ok:
                return settings
            error = f"自动登录失败：{message}"
        else:
            error = "保存的密码无法读取（可能换了电脑或系统用户），请重新输入。"
    dialog = LoginDialog(settings, parent, error=error)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    return dialog.result_settings()
