"""启动登录：用内置的坚果云 WebDAV 验证并进入库存库。

没有本地账户，也没有自建服务；登录 = 对 ``<地址>/stockloc/<库标识>/`` 做一次
PROPFIND，目录不存在就 MKCOL，并保证 ``manifest.json`` 在。验证通过才允许
``main.py`` 创建 ``Store`` 和主窗口，所以取消/失败时不会留下半初始化的数据库。

地址默认是内置的坚果云 WebDAV（``config.DAV_BASE``）；老用户保存过自定义地址
时沿用自定义地址。登录页还提供「注册账号」向导（注册 → 应用密码 → 用同一套
登录校验建库）和「仅本机使用，暂不同步」。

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
    Qt,
    QUrl,
    Signal,
)
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..dav import DavAuthError, DavClient, DavError, ensure_library
from ..dav.config import (
    ACCOUNT_URL,
    LOGIN_URL,
    SIGNUP_URL,
    TUTORIAL_URL,
    DavSettings,
    effective_base_url,
    is_builtin_base_url,
    load_settings,
    normalize_base_url,
    save_local_mode,
    save_settings,
)
from . import theme

LIBRARY_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
LOGIN_TIMEOUT = 15.0

# 注册向导用的坚果云网页入口集中在 ``dav.config``：
# 注册 /d/signup、账户页 /d/account、登录 /d/login、教程 /s/tutorial。
# 坚果云没有 /d/register 与 /d/develop（实测 HTTP 501），别改回去。
# 下面两个旧名保留给现有引用（测试从这里取地址）。
REGISTER_URL = SIGNUP_URL
APP_PASSWORD_URL = ACCOUNT_URL

LOGIN_QSS = f"""
QFrame#card {{ background: {theme.SURFACE}; border: 1px solid {theme.BORDER};
    border-radius: {theme.RADIUS}px; }}
QLabel#loginTitle {{ font-size: 16pt; font-weight: 600; color: {theme.TEXT}; }}
QLabel#stepTitle {{ font-size: 11.5pt; font-weight: 600; color: {theme.TEXT}; }}
QLabel#hint {{ color: {theme.TEXT_MUTED}; }}
QLabel#warn {{ color: {theme.WARN}; background: #fff7e6;
    border-radius: {theme.RADIUS_SM}px; padding: 7px 10px; }}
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


def _remember_by_default(settings: DavSettings) -> bool:
    """新用户默认记住密码；已保存过账号但没勾「记住」的用户保持原选择。"""
    if settings.remember:
        return True
    return not settings.username and not settings.password


def _server_name(base_url: str) -> str:
    if is_builtin_base_url(base_url):
        return "坚果云 WebDAV（内置）"
    return "自定义 WebDAV（沿用已保存地址）"


def _server_text(base_url: str) -> str:
    return f"服务器：{_server_name(base_url)}"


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
    """登录窗：内置服务器地址 / 账号 / 应用密码 / 库标识 / 记住密码。"""

    def __init__(
        self,
        settings: DavSettings | None = None,
        parent: QWidget | None = None,
        *,
        error: str = "",
    ):
        super().__init__(parent)
        self._loaded = settings or load_settings()
        self._effective_base = effective_base_url(self._loaded.base_url)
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

        title = QLabel("登录并同步库存")
        title.setObjectName("loginTitle")
        if is_builtin_base_url(self._effective_base):
            intro = (
                "库存通过内置的坚果云 WebDAV 目录同步，不需要另外注册账本服务。"
                "两台设备用同一个坚果云账号、同一个库标识，就是同一个库。"
            )
        else:
            intro = (
                "库存通过已保存的自定义 WebDAV 地址同步（沿用旧配置）。"
                "两台设备填同一个地址、同一个库标识，就是同一个库。"
            )
        subtitle = QLabel(intro)
        subtitle.setObjectName("hint")
        subtitle.setWordWrap(True)

        self.server_label = QLabel(_server_text(self._effective_base))
        self.address_label = QLabel(self._effective_base)
        self.address_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.address_label.setObjectName("hint")

        self.username = QLineEdit(self._loaded.username)
        self.username.setPlaceholderText("坚果云账号 / 邮箱")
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
        self.remember.setChecked(_remember_by_default(self._loaded))

        form = QFormLayout()
        form.setSpacing(8)
        form.addRow(self.server_label)
        form.addRow("地址", self.address_label)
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
        self.register_btn = QPushButton("注册账号")
        self.register_btn.clicked.connect(self._open_register)
        self.local_btn = QPushButton("仅本机使用，暂不同步")
        self.local_btn.setToolTip("不登录、不联网；本地库存照常使用，之后可随时在设置里登录并同步。")
        self.local_btn.clicked.connect(self._use_local_only)

        local_row = QHBoxLayout()
        local_row.addWidget(self.local_btn)
        local_row.addStretch(1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(self.cancel_btn)
        footer.addWidget(self.register_btn)
        footer.addWidget(self.login_btn)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)
        layout.addWidget(title)
        layout.addWidget(subtitle)
        layout.addWidget(card)
        layout.addWidget(self.status)
        layout.addLayout(local_row)
        layout.addLayout(footer)

        for field in (self.username, self.password, self.library):
            field.returnPressed.connect(self._login)
        self._fill_fields()
        if error:
            self._set_status(error, error=True)
        self.password.setFocus()

    # ---------------- 界面 ----------------
    def _fill_fields(self) -> None:
        self.library.setText(self._loaded.library or "default")

    def _set_status(self, text: str, *, error: bool = False, ok: bool = False) -> None:
        self.status.setText(text)
        self.status.setVisible(bool(text))
        color = "#c62828" if error else ("#197a45" if ok else "#7a8497")
        self.status.setStyleSheet(f"color: {color};")

    def _set_busy(self, busy: bool) -> None:
        self._running = busy
        for widget in (
            self.username,
            self.password,
            self.library,
            self.remember,
            self.login_btn,
            self.cancel_btn,
            self.register_btn,
            self.local_btn,
        ):
            widget.setEnabled(not busy)

    def result_settings(self) -> DavSettings | None:
        return self._result

    # ---------------- 登录 / 本机模式 / 注册 ----------------
    def _collect(self) -> DavSettings:
        return DavSettings(
            enabled=True,
            base_url=self._effective_base,
            username=self.username.text().strip(),
            password=self.password.text(),
            library=self.library.text().strip(),
            remember=self.remember.isChecked(),
            local_only=False,
        )

    def _login(self) -> None:
        if self._running:
            return
        self._cancelled = False
        try:
            url = normalize_login_url(self._effective_base)
            library = validate_library(self.library.text())
        except ValueError as exc:
            self._set_status(str(exc), error=True)
            return

        self._effective_base = url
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
        settings = replace(self._pending, enabled=True, local_only=False)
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
            self.username.setFocus()

    def _use_local_only(self) -> None:
        """不登录、不联网：只记住「本机模式」，不保存任何账号。"""
        if self._running:
            return
        try:
            settings = save_local_mode(
                base_url=self._effective_base,
                library=self.library.text().strip() or "default",
            )
        except Exception as exc:
            self._set_status(f"无法保存本机模式：{exc}", error=True)
            return
        self._result = settings
        self.accept()

    def _open_register(self) -> None:
        if self._running:
            return
        wizard = RegisterWizard(self._loaded, self)
        if wizard.exec() != QDialog.DialogCode.Accepted:
            return
        self._result = wizard.result_settings()
        self.accept()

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


class RegisterWizard(QDialog):
    """内置注册向导：注册坚果云 → 申请应用密码 → 用登录校验建库。

    三步都不写本机凭据；只有最后一步验证成功后才调用 ``save_settings``。
    取消时停掉后台任务，不留下账号、密码或库目录。
    """

    def __init__(
        self,
        settings: DavSettings | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._loaded = settings or load_settings()
        self._base_url = effective_base_url(self._loaded.base_url)
        self._result: DavSettings | None = None
        self._pending: DavSettings | None = None
        self._job: LoginJob | None = None
        self._running = False
        self._cancelled = False
        self._step = 0
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)

        self.setWindowTitle("注册并登录 · 坚果云同步")
        self.setMinimumWidth(520)
        self.resize(560, 0)
        self.setStyleSheet(LOGIN_QSS)

        title = QLabel("用坚果云账号同步库存")
        title.setObjectName("loginTitle")
        subtitle = QLabel(
            f"当前服务器：{_server_name(self._base_url)}　·　{self._base_url}"
        )
        subtitle.setObjectName("hint")
        subtitle.setWordWrap(True)
        subtitle.setTextInteractionFlags(Qt.TextSelectableByMouse)

        self.pages = QStackedWidget()
        self.pages.addWidget(self._register_page())
        self.pages.addWidget(self._app_password_page())
        self.pages.addWidget(self._account_page())

        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setVisible(False)

        self.back_btn = QPushButton("上一步")
        self.back_btn.clicked.connect(self._back)
        self.next_btn = QPushButton("下一步")
        self.next_btn.setObjectName("accent")
        self.next_btn.setDefault(True)
        self.next_btn.clicked.connect(self._next)
        self.cancel_btn = QPushButton("取消")
        self.cancel_btn.clicked.connect(self.reject)

        footer = QHBoxLayout()
        footer.addWidget(self.back_btn)
        footer.addStretch(1)
        footer.addWidget(self.cancel_btn)
        footer.addWidget(self.next_btn)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)
        layout.addWidget(title)
        layout.addWidget(subtitle)
        layout.addWidget(self.pages)
        layout.addWidget(self.status)
        layout.addLayout(footer)
        self._update_step()

    # ---------------- 三步页面 ----------------
    def _register_page(self) -> QWidget:
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(0, 4, 0, 0)
        box.setSpacing(8)
        heading = QLabel("第 1 步：注册坚果云账号")
        heading.setObjectName("stepTitle")
        body = QLabel(
            "坚果云账号只用于在电脑/手机之间同步库存，不会上传到本程序以外的服务。"
            "没有账号时先在浏览器里注册；已经有的账号直接点「下一步」。"
        )
        body.setWordWrap(True)
        self.register_url = QLineEdit(SIGNUP_URL)
        self.register_url.setReadOnly(True)
        self.register_url.setCursorPosition(0)
        self.open_register_btn = QPushButton("打开注册页")
        self.open_register_btn.clicked.connect(self._open_register_page)
        self.copy_register_btn = QPushButton("复制链接")
        self.copy_register_btn.clicked.connect(
            lambda: self._copy(SIGNUP_URL, self.copy_register_btn)
        )
        row = QHBoxLayout()
        row.addWidget(self.register_url, 1)
        row.addWidget(self.copy_register_btn)
        row.addWidget(self.open_register_btn)
        hint = QLabel("打不开浏览器时，复制上面的网址到任意设备打开即可。")
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        box.addWidget(heading)
        box.addWidget(body)
        box.addLayout(row)
        box.addWidget(hint)
        box.addStretch(1)
        return page

    def _app_password_page(self) -> QWidget:
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(0, 4, 0, 0)
        box.setSpacing(8)
        heading = QLabel("第 2 步：申请应用密码")
        heading.setObjectName("stepTitle")
        body = QLabel(
            "点下面的「打开账户页」登录坚果云（没登录会先跳到登录页），"
            "进入『账户信息 → 安全选项 → 第三方应用管理』，点『添加应用』生成应用密码。\n"
            "这里拿到的应用密码只显示一次，请复制保存。"
        )
        body.setWordWrap(True)
        self.app_password_url = QLineEdit(ACCOUNT_URL)
        self.app_password_url.setReadOnly(True)
        self.app_password_url.setCursorPosition(0)
        self.open_password_btn = QPushButton("打开账户页")
        self.open_password_btn.clicked.connect(self._open_password_page)
        self.copy_password_btn = QPushButton("复制链接")
        self.copy_password_btn.clicked.connect(
            lambda: self._copy(ACCOUNT_URL, self.copy_password_btn)
        )
        row = QHBoxLayout()
        row.addWidget(self.app_password_url, 1)
        row.addWidget(self.copy_password_btn)
        row.addWidget(self.open_password_btn)
        warning = QLabel(
            "重要：登录时填「应用密码」，不是坚果云登录密码。"
            "登录密码填进去会得到 401（账号或密码不对）。"
        )
        warning.setObjectName("warn")
        warning.setWordWrap(True)
        fallback = QLabel(
            f"打不开浏览器、或者想自己在网页里找：登录页 {LOGIN_URL}　·　"
            f"图文教程 {TUTORIAL_URL}"
        )
        fallback.setObjectName("hint")
        fallback.setWordWrap(True)
        fallback.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.copy_login_btn = QPushButton("复制登录页链接")
        self.copy_login_btn.clicked.connect(
            lambda: self._copy(LOGIN_URL, self.copy_login_btn)
        )
        self.copy_tutorial_btn = QPushButton("复制教程链接")
        self.copy_tutorial_btn.clicked.connect(
            lambda: self._copy(TUTORIAL_URL, self.copy_tutorial_btn)
        )
        fallback_row = QHBoxLayout()
        fallback_row.addWidget(self.copy_login_btn)
        fallback_row.addWidget(self.copy_tutorial_btn)
        fallback_row.addStretch(1)
        box.addWidget(heading)
        box.addWidget(body)
        box.addLayout(row)
        box.addWidget(warning)
        box.addWidget(fallback)
        box.addLayout(fallback_row)
        box.addStretch(1)
        return page

    def _account_page(self) -> QWidget:
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(0, 4, 0, 0)
        box.setSpacing(8)
        heading = QLabel("第 3 步：登录并建库")
        heading.setObjectName("stepTitle")
        body = QLabel(
            "填坚果云邮箱和应用密码。验证成功后会在这个账号的 WebDAV 根目录下"
            "创建 stockloc/<库标识>/，并直接进入主窗口。"
        )
        body.setObjectName("hint")
        body.setWordWrap(True)

        self.username = QLineEdit(self._loaded.username)
        self.username.setPlaceholderText("坚果云账号 / 邮箱")
        self.password = QLineEdit(self._loaded.password)
        self.password.setEchoMode(QLineEdit.Password)
        self.password.setPlaceholderText("应用密码（不是登录密码）")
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
        library_hint = QLabel(
            "两台设备填同一个库标识就是同一个库；只用一台设备保持 default 即可。"
        )
        library_hint.setObjectName("hint")
        library_hint.setWordWrap(True)

        self.remember = QCheckBox("记住密码（下次启动免登录）")
        self.remember.setChecked(_remember_by_default(self._loaded))

        form = QFormLayout()
        form.setSpacing(8)
        form.addRow("邮箱", self.username)
        form.addRow("应用密码", password_row)
        form.addRow("库标识", self.library)

        box.addWidget(heading)
        box.addWidget(body)
        box.addLayout(form)
        box.addWidget(self.remember)
        box.addWidget(library_hint)
        box.addStretch(1)
        return page

    # ---------------- 导航 ----------------
    @property
    def step(self) -> int:
        return self._step

    def _update_step(self) -> None:
        self.pages.setCurrentIndex(self._step)
        self.back_btn.setEnabled(self._step > 0 and not self._running)
        self.next_btn.setText("登录并进入" if self._step == 2 else "下一步")
        self.next_btn.setEnabled(not self._running)

    def _back(self) -> None:
        if self._running or self._step <= 0:
            return
        self._step -= 1
        self._set_status("")
        self._update_step()

    def _next(self) -> None:
        if self._running:
            return
        if self._step < 2:
            self._step += 1
            self._set_status("")
            self._update_step()
            return
        self._submit()

    # ---------------- 登录校验（复用 LoginJob / ensure_library） ----------------
    def _submit(self) -> None:
        if self._running:
            return
        self._cancelled = False
        try:
            url = normalize_login_url(self._base_url)
            library = validate_library(self.library.text())
        except ValueError as exc:
            self._set_status(str(exc), error=True)
            return
        username = self.username.text().strip()
        password = self.password.text()
        if not username:
            self._set_status("请填坚果云账号（邮箱）", error=True)
            self.username.setFocus()
            return
        if not password:
            self._set_status("请填应用密码（不是登录密码）", error=True)
            self.password.setFocus()
            return

        self._base_url = url
        self.library.setText(library)
        settings = DavSettings(
            enabled=True,
            base_url=normalize_base_url(url),
            username=username,
            password=password,
            library=library,
            remember=self.remember.isChecked(),
            local_only=False,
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
        if self._cancelled or self._pending is None:
            return
        settings = replace(self._pending, enabled=True, local_only=False)
        try:
            save_settings(settings)
        except Exception as exc:
            # 和登录窗一致：保存失败也让本次进入主窗口，下次再填一次。
            self._set_status(f"已登录，但登录信息未能保存：{exc}", error=True)
        self._result = settings
        if getattr(info, "created", False):
            self._set_status(f"已创建库 {settings.library}，正在进入…", ok=True)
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
            self.username.setFocus()

    def _set_busy(self, busy: bool) -> None:
        self._running = busy
        for widget in (
            self.username,
            self.password,
            self.library,
            self.remember,
            self.back_btn,
            self.next_btn,
        ):
            widget.setEnabled(not busy)
        # 取消始终可用：正在验证时也能停掉，且不落盘任何凭据。
        self.cancel_btn.setEnabled(True)

    def _set_status(self, text: str, *, error: bool = False, ok: bool = False) -> None:
        self.status.setText(text)
        self.status.setVisible(bool(text))
        color = "#c62828" if error else ("#197a45" if ok else "#7a8497")
        self.status.setStyleSheet(f"color: {color};")

    def result_settings(self) -> DavSettings | None:
        return self._result

    # ---------------- 外部链接 / 复制 ----------------
    def _open_register_page(self) -> None:
        self._open_url(SIGNUP_URL, "注册页")

    def _open_password_page(self) -> None:
        self._open_url(ACCOUNT_URL, "账户页")

    def _open_url(self, url: str, name: str) -> None:
        if not QDesktopServices.openUrl(QUrl(url)):
            self._set_status(
                f"没能打开浏览器，请点「复制链接」把网址复制出来手动打开{name}"
                f"（{url}）",
                error=True,
            )

    def _copy(self, text: str, button: QPushButton) -> None:
        QApplication.clipboard().setText(text)
        button.setText("已复制")

    # ---------------- 生命周期 ----------------
    def _cancel_job(self) -> None:
        if self._job is not None:
            self._job.cancel()
            self._job = None

    def done(self, result: int) -> None:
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
    """启动门：本机模式/自动登录成功就直接返回，否则弹登录窗；取消返回 None。"""
    settings = settings or load_settings()
    if settings.local_only:
        return replace(
            settings, enabled=False, username="", password="", remember=False
        )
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
