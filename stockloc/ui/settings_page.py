"""设置页（电脑端）：账号、同步库、AI、手机访问、打印、更新与数据。

这一页只是「入口 + 现状」：真正的编辑仍在各自的面板里做
（``LoginDialog`` / ``AISettingsDialog`` / ``PrintSettingsDialog`` /
``UpdateDialog`` / ``MobileDialog``），免得同一份配置有两套写法。

除了「刷新库列表」（后台线程读一次 WebDAV 目录），页面本身不碰网络：
AI 只读已保存的配置，更新只读「上次检查/下载」的记录，「检查更新」按钮才把
请求交给 ``UpdateDialog``（它自己带后台线程和进度）。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QSettings, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .. import update
from ..ai_client import THINKING_LABELS, load_ai_settings
from ..dav.config import (
    DavSettings,
    effective_base_url,
    is_builtin_base_url,
    normalize_library,
    save_settings,
)
from ..store import Store
from . import theme
from .panels import page_layout

PAGE_QSS = f"""
QFrame#setCard {{ background: {theme.SURFACE}; border: 1px solid {theme.BORDER};
    border-radius: {theme.RADIUS}px; }}
QLabel#cardTitle {{ font-weight: 600; font-size: 10.5pt; color: {theme.TEXT}; }}
QLabel#kvKey {{ color: {theme.TEXT_MUTED}; font-size: {theme.FONT_SIZE_SMALL_PT}pt; }}
QLabel#kvVal {{ color: {theme.TEXT}; }}
QLabel#kvMono {{ color: {theme.TEXT}; font-family: "Cascadia Mono", "Menlo", "Consolas", monospace; }}
"""

# 退出登录时如果手机端正在连着，要先说清楚会发生什么。
MOBILE_NOTE = "手机访问服务会一起停掉（登录后按原来的开关恢复）。"


def _mono(text: str) -> bool:
    """地址、Key 这类会误读的内容用等宽字体；工具函数给测试用。"""
    return bool(text) and any(ch in text for ch in "/:@_")


# 后台线程可能比设置页活得久（读 WebDAV 目录时网络阻塞）。QThread 在运行中被
# 销毁会让进程 abort，所以不放页面做 parent，先在模块里挂住（同 update_dialog）。
_ACTIVE_WORKERS: set[QThread] = set()


def _keep(worker: QThread) -> None:
    _ACTIVE_WORKERS.add(worker)
    worker.finished.connect(lambda: _ACTIVE_WORKERS.discard(worker))


class _LibraryListWorker(QThread):
    """后台列同一账号下的库目录（``stockloc/`` 下一级）。"""

    done = Signal(list)
    failed = Signal(str)

    def __init__(self, settings: DavSettings, parent: QObject | None = None):
        super().__init__(parent)
        self.settings = settings

    def run(self) -> None:  # noqa: D102 —— QThread 约定
        from ..dav import DavClient
        from ..dav.config import normalize_base_url

        try:
            client = DavClient(
                normalize_base_url(self.settings.base_url),
                self.settings.username,
                self.settings.password,
                timeout=10.0,
            )
            entries = client.propfind("stockloc", 1)
        except Exception as exc:  # 网络/鉴权都只写一行提示
            self.failed.emit(str(exc))
            return
        names = sorted(
            entry.name for entry in entries if entry.is_dir and entry.name
        )
        self.done.emit(names)


class SettingsPage(QWidget):
    """整页设置：卡片式分区，每张卡片的按钮打开对应的老面板。"""

    # 主窗口据此把「重新同步全部 / 刷新各页」接回自己的槽。
    dataChanged = Signal()
    # 换了同步库或退出登录后，登录态变了；主窗口刷新状态栏与账号标签。
    accountChanged = Signal(object)
    # 「登录并同步…」：走主窗口的登录窗（不读凭据、不清密码）。
    loginRequested = Signal()
    # 请求主窗口重新打开登录窗（退出登录走这个，由主窗口负责 hide/show）。
    reloginRequested = Signal()

    def __init__(self, store: Store, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self.dav_settings = DavSettings()
        self._update_hint = ""
        self._mobile_hint = ""
        self._lib_worker: _LibraryListWorker | None = None

        self.setStyleSheet(PAGE_QSS)
        outer = page_layout(self)

        title = QLabel("设置")
        title.setObjectName("section")
        subtitle = QLabel(
            "账号与同步库、AI 识图、手机访问、标签打印、在线更新都在这里。"
            "账号和库改动后会自动重新同步一次；退出登录会回到登录界面，本地库存不受影响。"
        )
        subtitle.setObjectName("hint")
        subtitle.setWordWrap(True)

        header = QVBoxLayout()
        header.setSpacing(2)
        header.addWidget(title)
        header.addWidget(subtitle)

        content = QWidget()
        self._content = QVBoxLayout(content)
        self._content.setContentsMargins(0, 0, 6, 0)
        self._content.setSpacing(theme.GAP)
        self._content.addWidget(self._account_card())
        self._content.addWidget(self._library_card())
        self._content.addWidget(self._ai_card())
        self._content.addWidget(self._mobile_card())
        self._content.addWidget(self._print_card())
        self._content.addWidget(self._update_card())
        self._content.addWidget(self._data_card())
        self._content.addWidget(self._about_card())
        self._content.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(content)

        outer.addLayout(header)
        outer.addWidget(scroll, 1)

        self.refresh()

    # ---------------- 卡片骨架 ----------------
    def _card(self, title: str, hint: str = "") -> tuple[QFrame, QVBoxLayout]:
        frame = QFrame()
        frame.setObjectName("setCard")
        box = QVBoxLayout(frame)
        box.setContentsMargins(14, 12, 14, 12)
        box.setSpacing(8)
        head = QLabel(title)
        head.setObjectName("cardTitle")
        box.addWidget(head)
        if hint:
            note = QLabel(hint)
            note.setObjectName("hint")
            note.setWordWrap(True)
            box.addWidget(note)
        return frame, box

    def _kv(self, label: str, value: str, *, mono: bool = False) -> QWidget:
        row = QWidget()
        line = QHBoxLayout(row)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(10)
        key = QLabel(label)
        key.setObjectName("kvKey")
        key.setFixedWidth(72)
        val = QLabel(value or "—")
        val.setObjectName("kvMono" if mono else "kvVal")
        val.setWordWrap(True)
        val.setTextInteractionFlags(Qt.TextSelectableByMouse)
        line.addWidget(key, 0, Qt.AlignTop)
        line.addWidget(val, 1)
        return row

    @staticmethod
    def _clear_detail(layout: QVBoxLayout) -> None:
        """清空「键值」区：先摘出控件并 **立即** 隐藏，再交给 deleteLater。

        只 deleteLater 不看可见性的话，控件要等下一轮事件循环才消失；这期间
        （以及窗口重新 show 时）Qt 会把它们再显示出来，卡片外就会冒出孤立的小字。
        """
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.hide()
                widget.deleteLater()

    # ---------------- 账号 ----------------
    def _account_card(self) -> QFrame:
        frame, box = self._card(
            "账号与登录",
            "登录 = 用一个 WebDAV（默认坚果云）账号验证，库存通过这个账号在电脑和手机之间同步。"
            "「本机模式」不联网、不保存账号，之后随时可以在这里登录。",
        )
        self.account_state = QLabel("")
        self.account_state.setObjectName("summary")
        self.account_state.setWordWrap(True)
        self.account_detail = QVBoxLayout()
        self.account_detail.setSpacing(2)

        self.login_btn = QPushButton("登录并同步…")
        self.login_btn.setObjectName("accent")
        self.login_btn.clicked.connect(self._open_login)
        self.logout_btn = QPushButton("退出登录")
        self.logout_btn.setObjectName("danger")
        self.logout_btn.setToolTip(
            "清除本机保存的 WebDAV 密码并回到登录界面；本地库存库不会被删除"
        )
        self.logout_btn.clicked.connect(self._request_logout)
        self._confirmed_logout = False
        self.sync_btn = QPushButton("多设备同步…")
        self.sync_btn.setToolTip("地址、账号、库标识、立即同步与同步状态")
        self.sync_btn.clicked.connect(self._open_sync)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addWidget(self.login_btn)
        actions.addWidget(self.sync_btn)
        actions.addStretch(1)
        actions.addWidget(self.logout_btn)

        box.addWidget(self.account_state)
        box.addLayout(self.account_detail)
        box.addLayout(actions)
        return frame

    def _fill_account(self) -> None:
        settings = self.dav_settings
        self._clear_detail(self.account_detail)
        local = settings.local_only or not settings.enabled
        if local:
            self.account_state.setText("本机模式（未同步）")
            self.account_detail.addWidget(
                self._kv("服务器", "不联网，库存只在本机")
            )
            self.account_detail.addWidget(self._kv("库标识", normalize_library(settings.library)))
            self.login_btn.setText("登录并同步…")
            self.logout_btn.setEnabled(False)
            self.logout_btn.setToolTip(
                "当前是本机模式，没有登录信息可清；想联网同步点「登录并同步…」"
            )
            self.sync_btn.setEnabled(False)
            return
        base = effective_base_url(settings.base_url)
        server = (
            "坚果云 WebDAV（内置）" if is_builtin_base_url(base) else "自定义 WebDAV"
        )
        self.account_state.setText("已登录" if settings.configured else "还没填服务器地址")
        self.account_detail.addWidget(self._kv("服务器", server))
        self.account_detail.addWidget(self._kv("地址", base, mono=True))
        self.account_detail.addWidget(
            self._kv("账号", settings.username or "（未填）", mono=_mono(settings.username))
        )
        self.account_detail.addWidget(
            self._kv(
                "密码",
                "已保存（系统凭据加密）" if settings.remember and settings.password
                else ("仅本次运行" if settings.password else "未保存"),
            )
        )
        self.account_detail.addWidget(
            self._kv("库标识", normalize_library(settings.library))
        )
        self.login_btn.setText("切换账号 / 重新登录…")
        self.logout_btn.setEnabled(True)
        self.logout_btn.setToolTip(
            "清除本机保存的 WebDAV 密码并回到登录界面；本地库存库不会被删除"
        )
        self.sync_btn.setEnabled(True)

    def _open_login(self) -> None:
        self.loginRequested.emit()

    def _open_sync(self) -> None:
        window = self.window()
        opener = getattr(window, "open_sync_dialog", None)
        if callable(opener):
            opener()
            self.refresh()

    # ---------------- 同步库 ----------------
    def _library_card(self) -> QFrame:
        frame, box = self._card(
            "存储库",
            "库标识决定数据存在远端的哪个目录（stockloc/<库标识>）。"
            "同一个账号下可以有多个库，比如 home / work；换库后本机库存会作为独立的一份重新同步，"
            "每个库各自保存自己的同步游标和已发布段号。",
        )
        self.library_edit = QComboBox()
        self.library_edit.setEditable(True)
        self.library_edit.setInsertPolicy(QComboBox.NoInsert)
        self.library_edit.setMinimumWidth(220)
        self.library_edit.lineEdit().setPlaceholderText("新库标识，小写字母/数字/-/_")

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(QLabel("库标识"))
        row.addWidget(self.library_edit, 1)

        self.library_note = QLabel("")
        self.library_note.setObjectName("hint")
        self.library_note.setWordWrap(True)

        self.library_apply_btn = QPushButton("切换并同步")
        self.library_apply_btn.setObjectName("accent")
        self.library_apply_btn.setToolTip("保存新库标识并立即同步；本机改动会重新发布到新库")
        self.library_apply_btn.clicked.connect(self._apply_library)
        self.library_list_btn = QPushButton("刷新库列表")
        self.library_list_btn.setToolTip("列出这个账号下已有的库（需要联网）")
        self.library_list_btn.clicked.connect(self.refresh_libraries)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addWidget(self.library_apply_btn)
        buttons.addWidget(self.library_list_btn)
        buttons.addStretch(1)

        box.addLayout(row)
        box.addWidget(self.library_note)
        box.addLayout(buttons)
        return frame

    def _fill_library(self) -> None:
        settings = self.dav_settings
        local = settings.local_only or not settings.enabled
        current = normalize_library(settings.library)
        self.library_edit.blockSignals(True)
        self.library_edit.clear()
        self.library_edit.addItem(current)
        self.library_edit.setCurrentText(current)
        self.library_edit.blockSignals(False)
        self.library_apply_btn.setEnabled(not local)
        self.library_list_btn.setEnabled(not local)
        if local:
            self.library_note.setText(
                "本机模式没有远端库；登录后可以选或新建一个库。"
            )
        else:
            self.library_note.setText(
                f"当前库：{current}　·　远端目录：stockloc/{current}/"
            )

    def _apply_library(self) -> None:
        settings = self.dav_settings
        if settings.local_only or not settings.enabled:
            QMessageBox.information(self, "还没登录", "先点上面的「登录并同步…」。")
            return
        raw = self.library_edit.currentText().strip()
        target = normalize_library(raw)
        if target != raw.strip():
            self.library_note.setText(
                f"库标识会自动规整为小写并去掉不支持的字符：{raw.strip()} → {target}"
            )
            return
        if target == normalize_library(settings.library):
            self.library_note.setText(f"已经在用库 {target}，没有变化。")
            return
        answer = self._confirm(
            "切换存储库",
            f"把同步目标从 {normalize_library(settings.library)} 换成 {target}？\n\n"
            "本机库存不会被清空：它会在新库下重新发布一遍（远端已有同名库时按 oplog 合并），"
            "新库的已有数据也会拉回来。",
        )
        if not answer:
            return
        new_settings = DavSettings(
            enabled=True,
            base_url=settings.base_url,
            username=settings.username,
            password=settings.password,
            library=target,
            remember=settings.remember,
            local_only=False,
        )
        try:
            save_settings(new_settings)
        except Exception as exc:  # 配置写不进去也别把界面卡住
            QMessageBox.warning(self, "没保存上", f"库标识没能写入设置：{exc}")
            return
        self.dav_settings = new_settings
        self.accountChanged.emit(new_settings)
        self._fill_library()
        self.library_note.setText(
            f"已切到库 {target}，正在同步；本机改动会按新库重新发布一遍。"
        )
        self.dataChanged.emit()

    def refresh_libraries(self) -> None:
        """列出同一账号下已有的库；联网失败只写提示，不弹窗。

        请求放在后台线程里：WebDAV 慢的时候（坚果云挂住十几秒）界面不能跟着一起卡。
        """
        settings = self.dav_settings
        if settings.local_only or not settings.enabled or not settings.configured:
            self.library_note.setText("先登录并同步，才有远端的库列表。")
            return
        if self._lib_worker is not None and self._lib_worker.isRunning():
            return
        self.library_note.setText("正在读取远端库列表…")
        self.library_list_btn.setEnabled(False)
        worker = _LibraryListWorker(settings)
        worker.done.connect(self._on_libraries)
        worker.failed.connect(self._on_libraries_failed)
        worker.finished.connect(self._on_libraries_finished)
        self._lib_worker = worker
        _keep(worker)
        worker.start()

    def _on_libraries(self, names: list[str]) -> None:
        current = normalize_library(self.dav_settings.library)
        if not names:
            self.library_note.setText(
                "这个账号下还没有库目录；直接在上面输入库标识，第一次同步会新建。"
            )
            return
        self.library_edit.blockSignals(True)
        self.library_edit.clear()
        for name in names:
            self.library_edit.addItem(name)
        self.library_edit.setCurrentText(current)
        self.library_edit.blockSignals(False)
        self.library_note.setText(
            f"远端有 {len(names)} 个库：{('、'.join(names))}　·　当前库：{current}"
        )

    def _on_libraries_failed(self, message: str) -> None:
        self.library_note.setText(f"读不到远端库列表：{message}")

    def _on_libraries_finished(self) -> None:
        self.library_list_btn.setEnabled(True)
        worker, self._lib_worker = self._lib_worker, None
        if worker is not None:
            worker.wait(2000)
            worker.deleteLater()

    def shutdown(self) -> None:
        """窗口关闭时调用：等后台读库线程收尾，别让 QThread 在运行中被销毁。"""
        worker, self._lib_worker = self._lib_worker, None
        if worker is not None and worker.isRunning():
            worker.wait(2000)

    # ---------------- AI ----------------
    def _ai_card(self) -> QFrame:
        frame, box = self._card(
            "AI 识图",
            "AI 用于整图识图、AI 重排、BOM 解析和订单解析；"
            "接口按 OpenAI 兼容格式调用，API Key 用系统凭据加密后只存本机。",
        )
        self.ai_state = QLabel("")
        self.ai_state.setObjectName("summary")
        self.ai_detail = QVBoxLayout()
        self.ai_detail.setSpacing(2)

        self.ai_thinking = QComboBox()
        for level in ("off", "low", "high"):
            self.ai_thinking.addItem(THINKING_LABELS.get(level, level), level)
        self.ai_thinking.setFixedWidth(220)
        self.ai_thinking.currentIndexChanged.connect(self._save_thinking)

        thinking_row = QHBoxLayout()
        thinking_row.setSpacing(8)
        thinking_row.addWidget(QLabel("思考等级"))
        thinking_row.addWidget(self.ai_thinking)
        thinking_row.addWidget(
            self._hint("和识图页顶部的「思考」是同一项；关最省 token。"), 1
        )

        self.ai_config_btn = QPushButton("AI 识图设置…")
        self.ai_config_btn.setObjectName("accent")
        self.ai_config_btn.clicked.connect(self._open_ai_settings)
        ai_buttons = QHBoxLayout()
        ai_buttons.setSpacing(8)
        ai_buttons.addWidget(self.ai_config_btn)
        ai_buttons.addStretch(1)

        box.addWidget(self.ai_state)
        box.addLayout(self.ai_detail)
        box.addLayout(thinking_row)
        box.addLayout(ai_buttons)
        return frame

    def _hint(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("hint")
        label.setWordWrap(True)
        return label

    def _fill_ai(self) -> None:
        settings = load_ai_settings()
        self._clear_detail(self.ai_detail)
        configured = settings.configured
        self.ai_state.setText("已配置" if configured else "未配置（只能离线识图）")
        self.ai_detail.addWidget(
            self._kv(
                "接口地址",
                settings.base_url or "（未填）",
                mono=True,
            )
        )
        self.ai_detail.addWidget(
            self._kv("模型", settings.model or "（未填）", mono=_mono(settings.model))
        )
        self.ai_detail.addWidget(
            self._kv(
                "API Key",
                "已保存（系统凭据加密）" if settings.api_key else "未保存（接口可能不需要）",
            )
        )
        index = self.ai_thinking.findData(settings.thinking)
        if index >= 0 and index != self.ai_thinking.currentIndex():
            self.ai_thinking.blockSignals(True)
            self.ai_thinking.setCurrentIndex(index)
            self.ai_thinking.blockSignals(False)

    def _save_thinking(self, _index: int) -> None:
        level = str(self.ai_thinking.currentData() or "off")
        QSettings("stockloc", "ai").setValue("thinking", level)
        QSettings("stockloc", "ai").sync()
        window = self.window()
        sync = getattr(window, "sync_thinking_setting", None)
        if callable(sync):
            sync()
        self.dataChanged.emit()

    def _open_ai_settings(self) -> None:
        window = self.window()
        opener = getattr(window, "open_ai_settings", None)
        if callable(opener):
            opener()
        else:
            from .ai_settings import AISettingsDialog

            AISettingsDialog(self).exec()
        self._fill_ai()

    # ---------------- 手机访问 ----------------
    def _mobile_card(self) -> QFrame:
        frame, box = self._card(
            "手机访问",
            "同一个 Wi-Fi 下手机用浏览器 / App 连到这台电脑（HTTPS 可选，默认明文）。"
            "开关打开后随程序启动自动监听；关闭这个窗口不会停服务。",
        )
        self.mobile_state = QLabel("")
        self.mobile_state.setObjectName("summary")
        self.mobile_detail = QVBoxLayout()
        self.mobile_detail.setSpacing(2)
        self.mobile_btn = QPushButton("手机访问设置…")
        self.mobile_btn.setObjectName("accent")
        self.mobile_btn.clicked.connect(self._open_mobile)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.mobile_btn)
        row.addStretch(1)
        box.addWidget(self.mobile_state)
        box.addLayout(self.mobile_detail)
        box.addLayout(row)
        return frame

    def _fill_mobile(self) -> None:
        enabled = bool(QSettings("stockloc", "mobile").value("enabled", False, type=bool))
        self.mobile_state.setText("已开启" if enabled else "未开启")
        self._clear_detail(self.mobile_detail)
        if not enabled:
            self.mobile_detail.addWidget(
                self._kv("提示", "打开开关后手机才能连；只在可信网络里用明文 HTTP")
            )
            return
        try:
            from .mobile_dialog import mobile_service

            service = mobile_service(self.store)
            running = service.running
            address = service.primary_url if running else "未监听（端口可能被占用）"
            secure = bool(getattr(service, "tls", False))
        except Exception as exc:  # 服务实例建不起来也不该拦住整页
            running = False
            secure = False
            address = f"读不到服务状态：{exc}"
        self.mobile_detail.addWidget(self._kv("地址", address, mono=True))
        self.mobile_detail.addWidget(
            self._kv("传输", "HTTPS" if running and secure else "HTTP")
        )
        if self._mobile_hint:
            self.mobile_detail.addWidget(self._kv("状态", self._mobile_hint))

    def _open_mobile(self) -> None:
        from .mobile_dialog import show_mobile_dialog

        dialog = show_mobile_dialog(self.window())
        self._mobile_hint = "面板已打开，改完开关后回来这里刷新"
        self.refresh()
        return dialog

    # ---------------- 打印 ----------------
    def _print_card(self) -> QFrame:
        frame, box = self._card(
            "标签打印",
            "蓝牙（BLE）或 USB 打印机、分辨率、抗锯齿、偏移、份数和检查纸张都在打印设置里。",
        )
        self.print_state = QLabel("")
        self.print_state.setObjectName("summary")
        self.print_detail = QVBoxLayout()
        self.print_detail.setSpacing(2)
        self.print_btn = QPushButton("打印设置…")
        self.print_btn.setObjectName("accent")
        self.print_btn.clicked.connect(self._open_print_settings)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.print_btn)
        row.addStretch(1)
        box.addWidget(self.print_state)
        box.addLayout(self.print_detail)
        box.addLayout(row)
        return frame

    def _fill_print(self) -> None:
        settings = QSettings("stockloc", "label")
        transport = str(settings.value("transport", "bt") or "bt").lower()
        name = ""
        if transport == "usb":
            name = str(settings.value("printer", "") or "")
        else:
            name = str(settings.value("ble_name", "") or "")
        self._clear_detail(self.print_detail)
        self.print_state.setText(
            f"{'USB' if transport == 'usb' else '蓝牙'} · {name}" if name else "未选择打印机"
        )
        self.print_detail.addWidget(self._kv("连接", "USB" if transport == "usb" else "蓝牙"))
        self.print_detail.addWidget(
            self._kv("打印机", name or "（还没选，点下面的按钮扫描）", mono=_mono(name))
        )
        self.print_detail.addWidget(
            self._kv("分辨率", f"{int(settings.value('dpi', 203) or 203)} dpi")
        )
        self.print_detail.addWidget(
            self._kv("份数", str(int(settings.value("copies", 1) or 1)))
        )

    def _open_print_settings(self) -> None:
        from .print_settings import PrintSettingsDialog

        if PrintSettingsDialog(self).exec() == PrintSettingsDialog.Accepted:
            self._fill_print()

    # ---------------- 在线更新 ----------------
    def _update_card(self) -> QFrame:
        frame, box = self._card(
            "在线更新",
            "从 Gitee 读版本清单，下载安装包并校验 sha256 后才安装；"
            "安装前一定会先问，不会静默升级。启动 5 秒后的静默检查也能在这里关掉。",
        )
        self.update_state = QLabel("")
        self.update_state.setObjectName("summary")
        self.update_detail = QVBoxLayout()
        self.update_detail.setSpacing(2)

        self.auto_check = QCheckBox("启动时自动静默检查更新")
        self.auto_check.setToolTip("只检查，不下载、不安装；发现新版本时在「⋯」菜单里标记出来")
        self.auto_check.setChecked(update.auto_check_enabled())
        self.auto_check.toggled.connect(self._save_auto_check)

        self.update_btn = QPushButton("检查更新…")
        self.update_btn.setObjectName("accent")
        self.update_btn.setToolTip("检查、下载、校验、安装；更新说明也在那里")
        self.update_btn.clicked.connect(self._open_update)
        self.repo_btn = QPushButton("打开更新源")
        self.repo_btn.setToolTip("在浏览器里打开 Gitee 发布页，手动下载也可以")
        self.repo_btn.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(update.release_page()))
        )

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.update_btn)
        row.addWidget(self.repo_btn)
        row.addWidget(self.auto_check)
        row.addStretch(1)

        box.addWidget(self.update_state)
        box.addLayout(self.update_detail)
        box.addLayout(row)
        return frame

    def refresh_update(self) -> None:
        """主窗口静默检查完（或在「⋯」里手动检查完）后把结论同步到这页。"""
        self._fill_update()

    def _fill_update(self) -> None:
        self._clear_detail(self.update_detail)
        platform = update.platform_key()
        self.update_state.setText(f"当前版本 {update.current_version()}")
        self.update_detail.addWidget(self._kv("当前版本", update.current_version()))
        self.update_detail.addWidget(
            self._kv("平台", update.platform_label(platform))
        )
        self.update_detail.addWidget(
            self._kv("更新源", f"gitee.com/{update.load_repo()}", mono=True)
        )
        action = getattr(self.window(), "update_action", None)
        text = action.text() if action is not None else ""
        if text.startswith("检查更新（有新版本"):
            self.update_state.setText(f"有新版本：{text.split('新版本 ', 1)[-1].rstrip('）')}")
        if self._update_hint:
            self.update_detail.addWidget(self._kv("上次结果", self._update_hint))

    def _save_auto_check(self, enabled: bool) -> None:
        update.save_auto_check(bool(enabled))
        self._update_hint = (
            "已开启启动时静默检查更新" if enabled else "已关闭启动时静默检查更新"
        )
        self._fill_update()

    def _open_update(self) -> None:
        from .update_dialog import UpdateDialog

        dialog = UpdateDialog(self.window())
        dialog.exec()
        self._update_hint = "已打开检查更新面板；结果看那边的状态行"
        self._fill_update()

    # ---------------- 数据 ----------------
    def _data_card(self) -> QFrame:
        frame, box = self._card(
            "数据与备份",
            "备份直接复制 data 文件夹；导出的库存 CSV 可以给别的电脑用。",
        )
        self.data_state = QLabel("")
        self.data_state.setObjectName("summary")
        self.data_detail = QVBoxLayout()
        self.data_detail.setSpacing(2)
        self.open_dir_btn = QPushButton("打开数据文件夹")
        self.open_dir_btn.clicked.connect(self._open_data_dir)
        self.export_btn = QPushButton("导出库存 CSV…")
        self.export_btn.clicked.connect(self._export_inventory)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.open_dir_btn)
        row.addWidget(self.export_btn)
        row.addStretch(1)
        box.addWidget(self.data_state)
        box.addLayout(self.data_detail)
        box.addLayout(row)
        return frame

    def _fill_data(self) -> None:
        stats = self.store.stats()
        self._clear_detail(self.data_detail)
        path = Path(self.store.path)
        self.data_state.setText(
            f"{stats['boxes']} 个盒子 · {stats['filled']} 个有料格位 · {stats['parts']} 种物料"
        )
        self.data_detail.addWidget(self._kv("数据库", str(path), mono=True))
        try:
            size = path.stat().st_size
            text = f"{size / 1024 / 1024:.1f} MB"
        except OSError:
            text = "（读不到文件大小）"
        self.data_detail.addWidget(self._kv("占用", text))

    def _open_data_dir(self) -> None:
        QDesktopServices.openUrl(
            QUrl.fromLocalFile(str(Path(self.store.path).parent.resolve()))
        )

    def _export_inventory(self) -> None:
        window = self.window()
        exporter = getattr(window, "export_inventory", None)
        if callable(exporter):
            exporter()

    # ---------------- 关于 ----------------
    def _about_card(self) -> QFrame:
        from .. import __version__

        frame, box = self._card("关于")
        self.about_label = QLabel(
            f"库位管家 {__version__}　·　电脑端与手机端共用同一份 update.json 和同步库。\n"
            "「使用说明」和「引导教程」在右上角「⋯」菜单里。"
        )
        self.about_label.setObjectName("hint")
        self.about_label.setWordWrap(True)
        box.addWidget(self.about_label)
        return frame

    # ---------------- 刷新 / 动作 ----------------
    def set_dav_settings(self, settings: DavSettings) -> None:
        """主窗口登录态变化后调用（登录窗、同步面板保存都会走这里）。"""
        self.dav_settings = settings
        self._fill_account()
        self._fill_library()
        self._fill_mobile()

    def refresh(self) -> None:
        window = self.window()
        settings = getattr(window, "dav_settings", None)
        if isinstance(settings, DavSettings):
            self.dav_settings = settings
        self._fill_account()
        self._fill_library()
        self._fill_ai()
        self._fill_mobile()
        self._fill_print()
        self._fill_update()
        self._fill_data()

    def showEvent(self, event) -> None:  # noqa: N802 —— Qt 命名
        super().showEvent(event)
        # 每次切回来都重新读一遍：别的面板（AI / 打印 / 更新）可能改过配置。
        self.refresh()

    def _confirm(self, title: str, text: str) -> bool:
        return (
            QMessageBox.question(
                self,
                title,
                text,
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            == QMessageBox.Yes
        )

    def logout(self) -> bool:
        """退出登录的第一步：只负责确认。真正的清凭据/停服务/回登录窗在主窗口。

        返回 True 表示用户确认继续；按钮和主窗口都按这个返回值决定要不要往下走。
        """
        return self._confirm(
            "退出登录",
            "退出登录会清除本机保存的 WebDAV 密码，并回到登录界面。\n"
            f"本地库存库不会被删除，数据仍在：\n{self.store.path}\n\n"
            f"{MOBILE_NOTE}\n\n继续退出登录？",
        )

    def _request_logout(self) -> None:
        """按钮入口：先确认，用户同意后才让主窗口做真正的退出。

        ``reloginRequested`` 由主窗口接成 ``_logout``；那边还会再问一次，
        为避免两次弹窗，这里在 emit 前先把确认结果告诉主窗口。
        """
        if not self.logout():
            return
        self._confirmed_logout = True
        self.reloginRequested.emit()
        self._confirmed_logout = False
