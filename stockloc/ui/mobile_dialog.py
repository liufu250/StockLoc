"""手机访问面板：开关、访问地址、配对码、已配对设备、可选 HTTPS。

默认走明文 HTTP（手机端 Flutter App 直接连，不需要证书）；HTTPS 只是可选项，
打开后才生成证书、显示安装步骤。开关状态记在 QSettings("stockloc", "mobile")；
关闭时服务完全不监听端口。开关打开后随程序启动自动监听（见 autostart_mobile），
不需要先打开面板。面板关掉不影响服务，程序退出时由 QApplication.aboutToQuit 停掉。
"""

from __future__ import annotations

import shutil
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlsplit

from PySide6.QtCore import QSettings, Qt, QTimer
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..mobile.app import DEFAULT_PLAIN_PORT, DEFAULT_PORT, MobileApp
from ..mobile.certs import DEFAULT_HOST, normalize_host
from ..mobile.ota import read_apk_version
from ..store import Store

CARD_QSS = """
QFrame#card { background: #ffffff; border: 1px solid #e2e7ef; border-radius: 12px; }
QLabel#mobileTitle { font-size: 16pt; font-weight: 600; color: #1b2331; }
QLabel#cardTitle { font-weight: 600; font-size: 10.5pt; color: #1b2331; }
QLabel#primaryAddr {
    font-family: "Cascadia Mono", "SF Mono", "Menlo", "Consolas", monospace;
    font-size: 13.5pt; font-weight: 600; color: #1b2331;
}
QLabel#code {
    font-family: "Cascadia Mono", "SF Mono", "Menlo", "Consolas", monospace;
    font-size: 28pt; font-weight: 600; letter-spacing: 4px; color: #1b2331;
}
QLabel#appVersion {
    font-family: "Cascadia Mono", "SF Mono", "Menlo", "Consolas", monospace;
    font-size: 11.5pt; font-weight: 600; color: #1b2331;
}
QCheckBox#power { font-size: 10.5pt; font-weight: 600; }
"""

try:  # 二维码是可选的：没装 segno 时面板降级成只显示文字，不影响其它功能
    import segno as _segno
except Exception:  # 装坏了也不能拖垮面板
    _segno = None

# 面板上的二维码约 200×200：边长不足 200 时放大整倍数，静区固定 8 像素。
QR_MIN_PIXELS = 200
QR_QUIET_PX = 8
PAIR_SCHEME = "stockloc://pair"


def _origin(url: str) -> str:
    """把地址裁成 scheme://host:port：去掉路径、查询与结尾斜杠；不合法返回空串。

    二维码里只能放 origin（手机端会拼 /api/pair），所以带了路径的地址也要裁干净。
    """
    text = str(url or "").strip()
    if not text:
        return ""
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:  # 端口不是数字 / 超出范围
        return ""
    if parts.scheme.lower() not in {"http", "https"}:
        return ""
    if "@" in parts.netloc or not parts.hostname or port is None:
        return ""
    return f"{parts.scheme.lower()}://{parts.netloc}"


def pair_payload(origin: str, code: str) -> str:
    """扫码载荷：stockloc://pair?host=<urlquote(origin)>&code=<6 位码>&v=1。

    origin 或码不合法时返回空串——调用方据此只显示文字，不画一张错的二维码。
    """
    clean = _origin(origin)
    text = str(code or "").strip()
    if not clean or not (len(text) == 6 and text.isascii() and text.isdigit()):
        return ""
    return f"{PAIR_SCHEME}?host={quote(clean, safe='')}&code={text}&v=1"


def pair_qr_image(payload: str) -> QImage | None:
    """把载荷画成白底黑块的 QImage；没装 segno 或载荷为空时返回 None。

    缩放取整数倍（模块边界对齐像素，扫起来不糊），整张图不小于 QR_MIN_PIXELS。
    """
    if _segno is None or not payload:
        return None
    try:
        qr = _segno.make(payload, error="m", micro=False)
        matrix = qr.matrix
    except Exception:  # segno 内部出错也只降级，别让面板崩
        return None

    modules = len(matrix)
    scale = max(1, -(-(QR_MIN_PIXELS - 2 * QR_QUIET_PX) // modules))
    side = modules * scale + 2 * QR_QUIET_PX
    image = QImage(side, side, QImage.Format_RGB32)
    image.fill(0xFFFFFFFF)
    for row, cells in enumerate(matrix):
        for col, dark in enumerate(cells):
            if not dark:
                continue
            x0 = QR_QUIET_PX + col * scale
            y0 = QR_QUIET_PX + row * scale
            for y in range(y0, y0 + scale):
                for x in range(x0, x0 + scale):
                    image.setPixel(x, y, 0xFF000000)
    return image



_SERVICE: MobileApp | None = None
_QUIT_HOOKED = False


def _saved_tls() -> bool:
    """HTTPS 是可选项，默认关：手机端 App 直接走明文 HTTP。"""
    try:
        return bool(QSettings("stockloc", "mobile").value("tls", False, type=bool))
    except Exception:
        return False


def _saved_port(*, tls: bool) -> int:
    """沿用保存的端口；没保存过时，明文默认 8760、HTTPS 默认 8761。"""
    default = DEFAULT_PORT if tls else DEFAULT_PLAIN_PORT
    settings = QSettings("stockloc", "mobile")
    try:
        port = int(settings.value("port", default) or default)
    except (TypeError, ValueError):
        return default
    return port if 0 < port < 65536 else default


def mobile_service(store: Store) -> MobileApp:
    """进程内唯一的手机访问服务：启动自动监听和面板共用，免得两边抢同一个端口。"""
    global _SERVICE
    if _SERVICE is None:
        tls = _saved_tls()
        _SERVICE = MobileApp(
            store, root=store.path.parent, port=_saved_port(tls=tls), tls=tls
        )
    return _SERVICE


def _replace_service(store: Store, *, tls: bool, port: int) -> MobileApp:
    """换一个传输方式不同的实例；调用方负责先停掉旧实例。"""
    global _SERVICE
    _SERVICE = MobileApp(store, root=store.path.parent, port=port, tls=tls)
    return _SERVICE


def autostart_mobile(store: Store) -> tuple[str, bool]:
    """程序启动时按上次的开关状态恢复监听，返回 (状态栏提示, 是否失败)。

    失败（端口被占、证书生成失败、防火墙）只返回一行文字，不弹窗、不抛异常，
    也不改保存的开关：下次启动还会再试，用户打开面板手动开时能看到完整原因。
    """
    global _QUIT_HOOKED
    if not QSettings("stockloc", "mobile").value("enabled", False, type=bool):
        return "", False
    service = mobile_service(store)
    if service.running:
        return f"手机访问已在监听：{service.primary_url}", False
    try:
        service.start()
    except Exception as exc:  # 自动启动失败不能影响主程序
        return f"手机访问自动启动失败：{exc}（设置 → 手机访问 里可重试）", True

    # 面板没打开过也要在退出时停服务：释放端口并收回 mDNS 广播。
    app = QApplication.instance()
    if app is not None and not _QUIT_HOOKED:
        app.aboutToQuit.connect(service.stop)
        _QUIT_HOOKED = True
    return f"手机访问已监听：{service.primary_url}", False


class MobileDialog(QDialog):
    def __init__(self, store: Store, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self.setWindowTitle("手机访问")
        self.setWindowModality(Qt.NonModal)
        self.setMinimumSize(720, 560)
        self.resize(780, 820)
        self.setStyleSheet(CARD_QSS)

        self._settings = QSettings("stockloc", "mobile")
        # 服务实例与启动自动监听共用，避免两边各开一个抢同一个端口。
        self._service = mobile_service(store)
        self._ticks = 0
        # 二维码状态：payload 给测试与保存按钮看，_qr_key 用来跳过没变化的重复绘制。
        self.qr_payload = ""
        self._qr_image: QImage | None = None
        self._qr_key: tuple[str, bool] | None = None

        # ---- 顶部：开关 ----
        title = QLabel("手机访问")
        title.setObjectName("mobileTitle")
        subtitle = QLabel(
            "在同一个 Wi-Fi 下，用手机打开下面的 HTTP 地址（默认 "
            f"{DEFAULT_HOST}）。电脑会通过 mDNS 广播这个名字；"
            "解析不了 .local 的手机用备用 IP 地址。传输默认不加密，只在可信网络使用；"
            "需要加密时在下面的「HTTPS（可选）」里打开。"
            "开关打开后，服务随程序启动自动监听端口（不用先打开这个面板）。"
        )
        subtitle.setObjectName("hint")
        subtitle.setWordWrap(True)

        self.switch = QCheckBox("启用手机访问")
        self.switch.setObjectName("power")
        title_row = QHBoxLayout()
        title_row.setSpacing(12)
        title_row.addWidget(title)
        title_row.addStretch(1)
        title_row.addWidget(self.switch)

        self.status = QLabel("")
        self.status.setWordWrap(True)

        # ---- 滚动内容 ----
        content = QWidget()
        body = QVBoxLayout(content)
        body.setContentsMargins(0, 0, 6, 0)
        body.setSpacing(12)
        body.addWidget(self._address_card())
        body.addWidget(self._pair_card())
        body.addWidget(self._device_card())
        body.addWidget(self._cert_card())
        body.addWidget(self._app_card())
        body.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(content)

        # ---- 底部 ----
        self.close_btn = QPushButton("关闭")
        self.close_btn.clicked.connect(self.close)
        footer_hint = QLabel("关闭这个窗口不会停止服务；退出程序时会自动停止并释放端口。")
        footer_hint.setObjectName("hint")
        footer_hint.setWordWrap(True)
        footer = QHBoxLayout()
        footer.addWidget(footer_hint, 1)
        footer.addWidget(self.close_btn)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(12)
        layout.addLayout(title_row)
        layout.addWidget(subtitle)
        layout.addWidget(self.status)
        layout.addWidget(scroll, 1)
        layout.addLayout(footer)

        # ---- 事件 ----
        self.switch.toggled.connect(self._on_toggle)

        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._on_quit)

        saved = self._settings.value("enabled", False, type=bool)
        self.switch.blockSignals(True)
        self.switch.setChecked(bool(saved))
        self.switch.blockSignals(False)
        self._refresh_all()
        if saved:
            # 等窗口显示后再启动，失败只写在状态行里，不弹模态框。
            QTimer.singleShot(0, self._start_service)

    # ---------------- 卡片 ----------------
    def _card(self, title: str) -> tuple[QFrame, QVBoxLayout]:
        frame = QFrame()
        frame.setObjectName("card")
        box = QVBoxLayout(frame)
        box.setContentsMargins(14, 12, 14, 12)
        box.setSpacing(8)
        label = QLabel(title)
        label.setObjectName("cardTitle")
        box.addWidget(label)
        return frame, box

    def _address_card(self) -> QFrame:
        frame, box = self._card("访问地址")

        # 主地址：域名，第一行、稍大、一键复制。
        self.primary_addr = QLabel("服务未启动")
        self.primary_addr.setObjectName("primaryAddr")
        self.primary_addr.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.primary_addr.setWordWrap(True)
        self.copy_addr_btn = QPushButton("复制地址")
        self.copy_addr_btn.clicked.connect(self._copy_address)
        primary_row = QHBoxLayout()
        primary_row.setSpacing(10)
        primary_row.addWidget(self.primary_addr, 1)
        primary_row.addWidget(self.copy_addr_btn)

        # mDNS 广播状态：广播中 / 未装 zeroconf / 广播失败。
        self.mdns_label = QLabel("")
        self.mdns_label.setObjectName("hint")
        self.mdns_label.setWordWrap(True)

        # 这台电脑的身份：手机记住 server_id，两台电脑同网段时靠实例名区分。
        self.identity_label = QLabel("")
        self.identity_label.setObjectName("hint")
        self.identity_label.setWordWrap(True)
        self.identity_label.setTextInteractionFlags(Qt.TextSelectableByMouse)

        # 域名（写进证书 SAN，也写进 mDNS 广播）。
        self.host_edit = QLineEdit()
        self.host_edit.setPlaceholderText(DEFAULT_HOST)
        self.host_edit.setMaximumWidth(260)
        self.host_edit.returnPressed.connect(self._apply_host)
        self.apply_host_btn = QPushButton("应用域名")
        self.apply_host_btn.clicked.connect(self._apply_host)
        host_row = QHBoxLayout()
        host_row.setSpacing(8)
        host_row.addWidget(QLabel("域名："))
        host_row.addWidget(self.host_edit)
        host_row.addWidget(self.apply_host_btn)
        host_row.addStretch(1)

        # 备用 IP：默认折叠，只有安卓解析不了 .local 时才需要。
        self.fallback_toggle = QToolButton()
        self.fallback_toggle.setText("备用地址（部分安卓不解析 .local）")
        self.fallback_toggle.setCheckable(True)
        self.fallback_toggle.setAutoRaise(True)
        self.fallback_toggle.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.fallback_toggle.setArrowType(Qt.RightArrow)
        self.fallback_toggle.toggled.connect(self._toggle_fallback)

        self.addr_list = QListWidget()
        self.addr_list.setMaximumHeight(86)
        self.addr_list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.addr_list.setVisible(False)
        self.addr_list.itemSelectionChanged.connect(self._sync_copy_fallback)
        self.copy_fallback_btn = QPushButton("复制所选 IP 地址")
        self.copy_fallback_btn.clicked.connect(self._copy_fallback)
        self.copy_fallback_btn.setVisible(False)

        self.addr_hint = QLabel("")
        self.addr_hint.setObjectName("hint")
        self.addr_hint.setWordWrap(True)

        box.addLayout(primary_row)
        box.addWidget(self.mdns_label)
        box.addWidget(self.identity_label)
        box.addLayout(host_row)
        box.addWidget(self.fallback_toggle)
        box.addWidget(self.addr_list)
        box.addWidget(self.copy_fallback_btn)
        box.addWidget(self.addr_hint)
        return frame

    def _pair_card(self) -> QFrame:
        frame, box = self._card("配对码")
        self.code_label = QLabel("— — —")
        self.code_label.setObjectName("code")
        self.code_left = QLabel("启动后生成 6 位一次性配对码")
        self.code_left.setObjectName("hint")
        self.code_left.setWordWrap(True)

        self.refresh_code_btn = QPushButton("换一个")
        self.refresh_code_btn.clicked.connect(self._refresh_code_clicked)
        self.save_qr_btn = QPushButton("保存二维码")
        self.save_qr_btn.clicked.connect(self._save_qr)
        self.save_qr_btn.setEnabled(False)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addWidget(self.save_qr_btn)
        buttons.addWidget(self.refresh_code_btn)
        buttons.addStretch(1)

        text_col = QVBoxLayout()
        text_col.setSpacing(8)
        text_col.addWidget(self.code_label)
        text_col.addWidget(self.code_left)
        text_col.addLayout(buttons)
        text_col.addStretch(1)

        # 二维码：手机 App 扫码就带上地址和配对码，不用手打。
        self.qr_label = QLabel()
        self.qr_label.setAlignment(Qt.AlignCenter)
        self.qr_label.setVisible(False)
        self.qr_hint = QLabel("")
        self.qr_hint.setObjectName("hint")
        self.qr_hint.setWordWrap(True)
        self.qr_hint.setMaximumWidth(QR_MIN_PIXELS)
        self.qr_hint.setAlignment(Qt.AlignCenter)
        self.qr_hint.setVisible(False)
        qr_col = QVBoxLayout()
        qr_col.setSpacing(6)
        qr_col.addWidget(self.qr_label)
        qr_col.addWidget(self.qr_hint)
        qr_col.addStretch(1)

        pair_row = QHBoxLayout()
        pair_row.setSpacing(18)
        pair_row.addLayout(text_col, 1)
        pair_row.addLayout(qr_col)

        hint = QLabel(
            "配对码 180 秒内有效，用一次就失效；同一台手机连续输错 5 次会锁 5 分钟。"
            "手机端也可以直接扫上面的二维码，自动填好地址和配对码。"
        )
        hint.setObjectName("hint")
        hint.setWordWrap(True)

        box.addLayout(pair_row)
        box.addWidget(hint)
        return frame

    def _device_card(self) -> QFrame:
        frame, box = self._card("已配对设备")
        self.devices_table = QTableWidget(0, 4)
        self.devices_table.setHorizontalHeaderLabels(["设备", "平台", "最后使用", "IP"])
        self.devices_table.verticalHeader().setVisible(False)
        self.devices_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.devices_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.devices_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.devices_table.setMinimumHeight(112)
        header = self.devices_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.devices_table.itemSelectionChanged.connect(self._sync_revoke_buttons)

        self.devices_hint = QLabel("还没有配对设备。")
        self.devices_hint.setObjectName("hint")

        self.revoke_btn = QPushButton("吊销所选")
        self.revoke_btn.clicked.connect(self._revoke_selected)
        self.revoke_all_btn = QPushButton("全部吊销")
        self.revoke_all_btn.setObjectName("danger")
        self.revoke_all_btn.clicked.connect(self._revoke_all)

        row = QHBoxLayout()
        row.addWidget(self.devices_hint, 1)
        row.addWidget(self.revoke_btn)
        row.addWidget(self.revoke_all_btn)

        box.addWidget(self.devices_table)
        box.addLayout(row)
        return frame

    def _cert_card(self) -> QFrame:
        """HTTPS 是可选能力：默认只显示风险提示，打开开关后才显示证书与安装步骤。"""
        frame, box = self._card("HTTPS（可选）")

        self.tls_switch = QCheckBox("启用 HTTPS（手机需要先安装证书）")
        self.tls_switch.setObjectName("power")
        self.tls_switch.toggled.connect(self._on_toggle_tls)

        self.tls_hint = QLabel("")
        self.tls_hint.setObjectName("hint")
        self.tls_hint.setWordWrap(True)

        # 明文是默认路径，风险提示必须一眼能看到。
        self.http_warning = QLabel(
            "⚠ 同一 Wi-Fi 下传输不加密，别在公共/公司网络使用。"
        )
        self.http_warning.setObjectName("hint")
        self.http_warning.setWordWrap(True)
        self.http_warning.setStyleSheet("color: #9a5b00;")

        # 打开 HTTPS 后才显示：证书地址、导出按钮与 iOS/Android 信任步骤。
        self.cert_details = QWidget()
        details = QVBoxLayout(self.cert_details)
        details.setContentsMargins(0, 0, 0, 0)
        details.setSpacing(8)

        self.cert_url_label = QLabel("服务启动后显示证书下载地址")
        self.cert_url_label.setObjectName("hint")
        self.cert_url_label.setWordWrap(True)
        self.cert_url_label.setTextInteractionFlags(Qt.TextSelectableByMouse)

        self.cert_path_label = QLabel("")
        self.cert_path_label.setObjectName("hint")
        self.cert_path_label.setWordWrap(True)
        self.cert_path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)

        self.copy_cert_btn = QPushButton("复制证书地址")
        self.copy_cert_btn.clicked.connect(self._copy_cert_url)
        self.export_cert_btn = QPushButton("导出证书…")
        self.export_cert_btn.clicked.connect(self._export_cert)
        row = QHBoxLayout()
        row.addWidget(self.copy_cert_btn)
        row.addWidget(self.export_cert_btn)
        row.addStretch(1)

        self.trust_hint = QLabel(
            "开启 HTTPS 后，手机需要重新信任一次证书：先删掉旧的 StockLoc 证书，"
            "再按下面的步骤重新安装。"
        )
        self.trust_hint.setObjectName("hint")
        self.trust_hint.setWordWrap(True)

        steps = QLabel(
            "iOS / iPadOS：Safari 打开证书地址 → 允许下载描述文件 → 设置 → 已下载描述文件 → 安装；"
            "再到 设置 → 通用 → 关于本机 → 证书信任设置，对本证书打开「完全信任」。\n"
            "Android：Chrome 打开证书地址下载 .crt → 设置 → 安全 → 加密与凭据 → 安装证书 → "
            "CA 证书 → 选择下载的文件（不同机型菜单名略有差异）。\n"
            "装好后用上面的 https 地址打开。第一次仍可能提示证书警告，确认证书名称后再继续。"
        )
        steps.setObjectName("hint")
        steps.setWordWrap(True)
        steps.setTextInteractionFlags(Qt.TextSelectableByMouse)

        details.addWidget(self.cert_url_label)
        details.addWidget(self.cert_path_label)
        details.addLayout(row)
        details.addWidget(self.trust_hint)
        details.addWidget(steps)

        box.addWidget(self.tls_switch)
        box.addWidget(self.tls_hint)
        box.addWidget(self.http_warning)
        box.addWidget(self.cert_details)
        return frame

    def _app_card(self) -> QFrame:
        """手机 App 是侧载 APK：这里发布更新包，手机端自己来拉。"""
        frame, box = self._card("手机 App 更新包")

        self.app_version_label = QLabel("")
        self.app_version_label.setObjectName("appVersion")
        self.app_version_label.setWordWrap(True)
        self.app_version_label.setTextInteractionFlags(Qt.TextSelectableByMouse)

        self.publish_app_btn = QPushButton("发布手机更新包…")
        self.publish_app_btn.clicked.connect(self._publish_app)

        hint = QLabel(
            "选一个 .apk：面板会读出 versionCode / versionName，算 sha256 后拷到 "
            "数据目录的 app_dist/，手机端请求 /api/app/latest 就能看到新版本。"
            "读不出信息时会让你手填。"
        )
        hint.setObjectName("hint")
        hint.setWordWrap(True)

        self.app_hint = QLabel("")
        self.app_hint.setObjectName("hint")
        self.app_hint.setWordWrap(True)

        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(self.app_version_label, 1)
        row.addWidget(self.publish_app_btn)

        box.addLayout(row)
        box.addWidget(hint)
        box.addWidget(self.app_hint)
        return frame

    # ---------------- 开关 ----------------
    def _on_toggle(self, checked: bool) -> None:
        if checked:
            self._start_service()
        else:
            self._stop_service()

    def _start_service(self) -> None:
        if self._service.running:
            self._refresh_all()
            return
        try:
            self._service.start()
        except Exception as exc:
            self.switch.blockSignals(True)
            self.switch.setChecked(False)
            self.switch.blockSignals(False)
            self._settings.setValue("enabled", False)
            self._refresh_all()
            self._set_status(f"启动失败：{exc}", error=True)
            return

        self._settings.setValue("enabled", True)
        self._settings.setValue("port", self._service.port)
        self._timer.start()
        self._refresh_all()

    def _stop_service(self) -> None:
        self._service.stop()
        self._settings.setValue("enabled", False)
        self._timer.stop()
        self._refresh_all()

    def _on_toggle_tls(self, checked: bool) -> None:
        """切换传输方式：停服务 → 换实例（HTTPS 才生成证书）→ 按原开关重启。"""
        was_running = self._service.running
        port = self._service.port if was_running else _saved_port(tls=checked)
        self._service.stop()
        service = _replace_service(self.store, tls=checked, port=port)
        self._service = service
        self._settings.setValue("tls", checked)

        if not was_running:
            # 服务本来就没开：只记住选择，等打开「启用手机访问」时再启动。
            self._refresh_all()
            self._set_status(
                f"传输方式已设为{'HTTPS' if checked else '明文 HTTP'}，打开开关后生效",
                ok=True,
            )
            return

        try:
            service.start()
        except Exception as exc:  # 切换失败只写状态行，不弹模态框
            self._settings.setValue("enabled", False)
            self.switch.blockSignals(True)
            self.switch.setChecked(False)
            self.switch.blockSignals(False)
            self._timer.stop()
            self._refresh_all()
            self._set_status(
                f"切换为{'HTTPS' if checked else '明文 HTTP'}失败：{exc}", error=True
            )
            return

        self._settings.setValue("enabled", True)
        self._settings.setValue("port", service.port)
        self._timer.start()
        self._refresh_all()
        if checked:
            self._set_status(
                f"已切换为 HTTPS，端口 {service.port}；手机需要重新信任证书", ok=True
            )
        else:
            self._set_status(f"已切换为明文 HTTP，端口 {service.port}", ok=True)

    def _on_quit(self) -> None:
        self._service.stop()

    # ---------------- 刷新 ----------------
    def _refresh_all(self) -> None:
        self._refresh_status()
        self._refresh_addresses()
        self._refresh_mdns()
        self._refresh_identity()
        self._refresh_code()
        self._refresh_devices()
        self._refresh_cert()
        self._refresh_app()

    def _refresh_status(self) -> None:
        if self._service.running:
            scheme = "HTTPS" if self._service.tls else "HTTP（明文）"
            self._set_status(
                f"运行中 · {scheme} · 端口 {self._service.port} · "
                f"已配对 {self._service.paired_count} 台设备",
                ok=True,
            )
        else:
            self._set_status("未启动 · 不会监听任何端口", ok=False)

    def _set_status(self, text: str, *, ok: bool = False, error: bool = False) -> None:
        self.status.setText(text)
        if error:
            color = "#c62828"
        elif ok:
            color = "#197a45"
        else:
            color = "#7a8497"
        self.status.setStyleSheet(f"color: {color};")

    def _refresh_addresses(self) -> None:
        url = self._service.primary_url
        self.primary_addr.setText(url or "服务未启动")
        self.copy_addr_btn.setEnabled(bool(url))

        if self._service.tls:
            self.addr_hint.setText(
                "手机和电脑要在同一个局域网；Windows 防火墙第一次询问时只勾「专用网络」。"
                "换 Wi-Fi 或 IP 变了，关掉再打开开关会重签证书；改域名也会重签，"
                "手机需要重新信任一次证书。"
            )
        else:
            self.addr_hint.setText(
                "手机和电脑要在同一个局域网；Windows 防火墙第一次询问时只勾「专用网络」。"
                "改域名后手机要用新地址打开；传输走明文 HTTP，别在公共/公司网络使用。"
            )

        self.addr_list.clear()
        addresses = self._service.addresses()
        for address in addresses:
            text = address + ("（本机测试）" if "127.0.0.1" in address else "")
            self.addr_list.addItem(text)
        if addresses:
            self.addr_list.setCurrentRow(0)
        self._sync_copy_fallback()

        # 别在用户正打字时把输入框改掉。
        if not self.host_edit.hasFocus():
            self.host_edit.setText(self._service.host)

    def _sync_copy_fallback(self) -> None:
        has_rows = self.addr_list.count() > 0
        self.copy_fallback_btn.setEnabled(
            has_rows and self.addr_list.currentItem() is not None
        )

    def _toggle_fallback(self, checked: bool) -> None:
        self.fallback_toggle.setArrowType(Qt.DownArrow if checked else Qt.RightArrow)
        self.addr_list.setVisible(checked)
        self.copy_fallback_btn.setVisible(checked)

    def _refresh_mdns(self) -> None:
        """一行讲清楚手机现在能不能用域名找到这台电脑。"""
        discovery = self._service.discovery
        if not discovery.available:
            text = (
                "mDNS：未安装 zeroconf，手机解析不了域名。"
                "请在路由器里给 "
                f"{self._service.host} 配一条指向本机 IP 的静态 DNS，"
                "或让手机用下面的备用 IP 地址。"
            )
            color = "#9a5b00"
        elif not self._service.running:
            text = "mDNS：服务未启动时不广播（开关打开后随程序启动广播）"
            color = "#7a8497"
        elif discovery.state == "running":
            ips = "、".join(discovery.ips) or "暂无局域网地址"
            host = discovery.host
            fqdn = host if host.endswith(".local") else f"{host}.local"
            text = f"mDNS 广播中：{discovery.instance}（{fqdn}:{discovery.port}）→ {ips}"
            if discovery.name_conflict:
                text += f"；实例名冲突，已改为 {discovery.instance}"
            color = "#197a45"
        elif discovery.state == "error":
            text = (
                f"mDNS 广播失败：{discovery.error or '未知原因'}。"
                "可以先用下面的备用 IP 地址。"
            )
            color = "#c62828"
        else:
            text = "mDNS：未广播"
            color = "#7a8497"
        self.mdns_label.setText(text)
        self.mdns_label.setStyleSheet(f"color: {color};")

    def _refresh_identity(self) -> None:
        """这台电脑的身份：手机认 server_id，人认「实例名 · 显示名」。

        两台电脑 + 两台手机时，用户在手机上看到的就是这一行里的 server_id 与
        实例名；两台电脑的 server_id 不同，手机不会连错。
        """
        self.identity_label.setText(
            f"这台：{self._service.discovery.instance} · {self._service.server_name}"
            f"（server_id {self._service.server_id}，手机据此认机器）"
        )

    def _copy_address(self) -> None:
        address = self._service.primary_url
        if not address:
            return
        QApplication.clipboard().setText(address)
        self._set_status(f"已复制：{address}", ok=True)

    def _copy_fallback(self) -> None:
        item = self.addr_list.currentItem()
        if item is None:
            return
        address = item.text().replace("（本机测试）", "").strip()
        if not address:
            return
        QApplication.clipboard().setText(address)
        self._set_status(f"已复制备用地址：{address}", ok=True)

    def _apply_host(self) -> None:
        raw = self.host_edit.text()
        target = normalize_host(raw)
        self.host_edit.setText(target)
        if target == self._service.host:
            if raw.strip().lower().rstrip(".") != target:
                self._set_status(
                    f"域名不合法，已回退到 {target}", error=True
                )
            else:
                self._set_status(f"域名未变化：{target}", ok=False)
            return

        was_running = self._service.running
        try:
            _changed, host = self._service.apply_host(target)
        except Exception as exc:
            # 重签/重启失败：开关跟着服务的真实状态走，别让界面说谎。
            self.switch.blockSignals(True)
            self.switch.setChecked(self._service.running)
            self.switch.blockSignals(False)
            self._settings.setValue("enabled", self._service.running)
            self._settings.setValue("host", self._service.host)
            self._refresh_all()
            self._set_status(
                f"域名已改为 {self._service.host}，但重启服务失败：{exc}", error=True
            )
            return

        self._settings.setValue("host", host)
        self.host_edit.setText(host)
        self._refresh_all()
        # 明文模式没有证书，别弹「证书已重签」这种对不上的提示。
        if self._service.tls:
            if was_running:
                message = (
                    f"访问地址已改成 {self._service.primary_url}\n\n"
                    "证书已经重签，手机需要重新信任一次证书："
                    "先删掉旧的 StockLoc 证书，再重新下载并安装。"
                )
            else:
                message = (
                    f"域名已改成 {host}。\n\n"
                    "下次打开开关会按新域名重签证书，手机需要重新信任一次证书。"
                )
            QMessageBox.information(self, "域名已更新", message)
        self._set_status(f"域名已更新：{host}", ok=True)

    def _refresh_code(self) -> None:
        code: str | None = None
        left = 0.0
        if self._service.running:
            code, left = self._service.pairing_code()

        if not self._service.running:
            self.code_label.setText("— — —")
            self.code_left.setText("启动后生成 6 位一次性配对码")
            self.refresh_code_btn.setEnabled(False)
        elif not code:
            self.code_label.setText("— — —")
            self.code_left.setText("配对码已过期，点「换一个」重新生成")
            self.refresh_code_btn.setEnabled(True)
        else:
            self.code_label.setText(f"{code[:3]} {code[3:]}")
            self.code_left.setText(f"{int(left) // 60}:{int(left) % 60:02d} 后失效")
            self.refresh_code_btn.setEnabled(True)
        self._refresh_qr()

    def _refresh_qr(self) -> None:
        """按「当前主地址 + 当前配对码」重建二维码。

        码刷新、换域名、换端口、切 HTTP/HTTPS 都会走到这里（都经 _refresh_all）；
        内容没变就不重画，倒计时每秒喊一次也不会闪。
        """
        payload = ""
        if self._service.running:
            code, _left = self._service.pairing_code()
            payload = pair_payload(self._service.primary_url, code or "")

        key = (payload, _segno is not None)
        if key == self._qr_key:
            return
        self._qr_key = key
        self.qr_payload = payload
        self._qr_image = pair_qr_image(payload)

        if self._qr_image is None:
            self.qr_label.clear()
            self.qr_label.setVisible(False)
            self.save_qr_btn.setEnabled(False)
            if _segno is None:
                text = "未安装 segno，无法显示二维码"
            elif self._service.running:
                text = "没有可扫码的配对码"
            else:
                text = "服务启动后显示二维码"
            self.qr_hint.setText(text)
            self.qr_hint.setVisible(True)
            return

        self.qr_label.setPixmap(QPixmap.fromImage(self._qr_image))
        self.qr_label.setVisible(True)
        self.save_qr_btn.setEnabled(True)
        self.qr_hint.setText("手机 App 扫码，自动填好地址和配对码")
        self.qr_hint.setVisible(True)

    def _save_qr(self) -> bool:
        """把当前二维码存成 PNG；按钮与测试都走这里，写失败只落在状态行。"""
        if self._qr_image is None:
            self._set_status("当前没有二维码可保存", error=True)
            return False
        target, _ = QFileDialog.getSaveFileName(
            self,
            "保存配对二维码",
            str(Path.home() / "stockloc-pair.png"),
            "PNG 图片 (*.png);;所有文件 (*)",
        )
        if not target:
            return False
        path = Path(target)
        if path.suffix.lower() != ".png":
            path = path.with_name(path.name + ".png")
        if not self._qr_image.save(str(path), "PNG"):
            self._set_status(f"保存失败：{path}", error=True)
            return False
        self._set_status(f"二维码已保存：{path}", ok=True)
        return True

    def _refresh_code_clicked(self) -> None:
        if not self._service.running:
            return
        self._service.refresh_pairing_code()
        self._refresh_code()
        self._set_status("已生成新的配对码", ok=True)

    def _refresh_devices(self) -> None:
        selected = None
        row = self.devices_table.currentRow()
        if row >= 0:
            item = self.devices_table.item(row, 0)
            if item is not None:
                selected = item.data(Qt.UserRole)

        devices = [d for d in self._service.devices() if not d.get("revoked")]
        self.devices_table.setRowCount(0)
        for index, device in enumerate(devices):
            self.devices_table.insertRow(index)
            first = QTableWidgetItem(device.get("name") or "未命名设备")
            first.setData(Qt.UserRole, device.get("token_id", ""))
            self.devices_table.setItem(index, 0, first)
            self.devices_table.setItem(
                index, 1, QTableWidgetItem(device.get("platform") or "—")
            )
            self.devices_table.setItem(
                index, 2, QTableWidgetItem(_fmt_time(device.get("last_seen", "")))
            )
            self.devices_table.setItem(
                index, 3, QTableWidgetItem(device.get("last_ip") or "—")
            )
            if selected and device.get("token_id") == selected:
                self.devices_table.selectRow(index)

        if devices:
            self.devices_hint.setText(f"共 {len(devices)} 台。吊销后该 token 立即失效。")
        else:
            self.devices_hint.setText("还没有配对设备。")
        self._sync_revoke_buttons()

    def _sync_revoke_buttons(self) -> None:
        has_rows = self.devices_table.rowCount() > 0
        has_selection = self.devices_table.currentRow() >= 0
        self.revoke_btn.setEnabled(has_rows and has_selection)
        self.revoke_all_btn.setEnabled(has_rows)

    def _refresh_cert(self) -> None:
        tls = self._service.tls
        # 证书控件与开关状态都以服务实例为准，界面不能说谎。
        self.tls_switch.blockSignals(True)
        self.tls_switch.setChecked(tls)
        self.tls_switch.blockSignals(False)

        self.cert_details.setVisible(tls)
        self.http_warning.setVisible(not tls)
        self.tls_hint.setText(
            "" if tls else "默认关：手机 App 直接连明文 HTTP，不需要安装证书。"
        )

        running = self._service.running
        url = self._service.cert_download_url() if running else ""
        self.cert_url_label.setText(url or "服务启动后显示证书下载地址")
        path = self._service.cert_path
        self.cert_path_label.setText(f"证书文件：{path}")
        self.copy_cert_btn.setEnabled(bool(url))
        self.export_cert_btn.setEnabled(tls and path.exists())

    # ---------------- 手机 App 更新包 ----------------
    def _refresh_app(self) -> None:
        meta = self._service.dist.latest()
        if meta["has_update_meta"]:
            self.app_version_label.setText(
                f"当前发布：{meta['version_name']}（code {meta['version_code']}）"
                f" · {_mb(meta['size'])} · {_fmt_time(meta['published_at'])}"
            )
        else:
            self.app_version_label.setText("还没有发布更新包（手机端会显示已是最新）")

    def _set_app_hint(self, text: str, *, ok: bool = False, error: bool = False) -> None:
        self.app_hint.setText(text)
        self.app_hint.setStyleSheet(
            f"color: {'#c62828' if error else '#197a45' if ok else '#7a8497'};"
        )

    def _publish_app(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "发布手机更新包",
            str(Path.home()),
            "Android 安装包 (*.apk);;所有文件 (*)",
        )
        if path:
            self.publish_apk(path)

    def publish_apk(
        self,
        path: str | Path,
        *,
        version_code: int | None = None,
        version_name: str = "",
        notes: str = "",
    ) -> bool:
        """发布一份 APK：按钮和自动化测试都走这里；失败只写卡片状态行，不弹模态框。"""
        source = Path(path)
        if not source.is_file():
            self._set_app_hint(f"发布失败：找不到文件 {source}", error=True)
            return False
        if source.suffix.lower() != ".apk":
            self._set_app_hint("发布失败：只接受 .apk 文件", error=True)
            return False

        code = int(version_code or 0)
        name = (version_name or "").strip()
        if code <= 0:
            # 优先 aapt2 / apkanalyzer，其次按文件名 stockloc-<code>-<name>.apk 解析。
            parsed = read_apk_version(source)
            if parsed is not None:
                code, parsed_name = parsed
                name = name or parsed_name
        if code <= 0:
            text, ok = QInputDialog.getText(
                self,
                "填写 versionCode",
                f"没能从 {source.name} 读出发布信息。\n请输入 versionCode（正整数）：",
            )
            if not ok or not text.strip().isdigit() or int(text.strip()) <= 0:
                self._set_app_hint("发布失败：需要填写 versionCode", error=True)
                return False
            code = int(text.strip())
            if not name:
                text, ok = QInputDialog.getText(
                    self, "填写 versionName", "请输入 versionName（例如 1.0.1，可留空）："
                )
                name = text.strip() if ok else ""

        try:
            meta = self._service.dist.publish(
                source,
                version_code=code,
                version_name=name,
                notes=notes,
            )
        except Exception as exc:  # 拷贝/写盘失败只影响 OTA，不该打断面板
            self._set_app_hint(f"发布失败：{exc}", error=True)
            return False

        self._refresh_app()
        self._set_app_hint(
            f"已发布 {meta['version_name']}（code {meta['version_code']} · "
            f"{_mb(meta['size'])}）；手机端下次检查更新就能拿到。",
            ok=True,
        )
        return True

    def _tick(self) -> None:
        if not self.isVisible():
            return
        self._refresh_code()
        self._refresh_mdns()
        self._ticks += 1
        if self._ticks % 2 == 0:
            self._refresh_devices()

    # ---------------- 设备操作 ----------------
    def _selected_token_id(self) -> str:
        row = self.devices_table.currentRow()
        if row < 0:
            return ""
        item = self.devices_table.item(row, 0)
        return str(item.data(Qt.UserRole) or "") if item is not None else ""

    def _revoke_selected(self) -> None:
        token_id = self._selected_token_id()
        if not token_id:
            return
        row = self.devices_table.currentRow()
        item = self.devices_table.item(row, 0)
        name = item.text() if item is not None else "这台设备"
        answer = QMessageBox.question(
            self,
            "吊销设备",
            f"吊销「{name}」？这台手机会立刻掉线，需要重新配对。",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        self._service.revoke(token_id)
        self._refresh_devices()

    def _revoke_all(self) -> None:
        active = [d for d in self._service.devices() if not d.get("revoked")]
        if not active:
            return
        answer = QMessageBox.question(
            self,
            "全部吊销",
            f"吊销全部 {len(active)} 台设备？每台手机都需要重新配对。",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        count = self._service.revoke_all()
        self._set_status(f"已吊销 {count} 台设备", ok=True)
        self._refresh_devices()

    # ---------------- 证书 ----------------
    def _copy_cert_url(self) -> None:
        url = self._service.cert_download_url()
        if not url:
            return
        QApplication.clipboard().setText(url)
        self._set_status(f"已复制证书地址：{url}", ok=True)

    def _export_cert(self) -> None:
        source = self._service.cert_path
        if not source.exists():
            QMessageBox.information(self, "没有证书", "先打开开关生成证书。")
            return
        target, _ = QFileDialog.getSaveFileName(
            self,
            "导出证书",
            str(Path.home() / "stockloc-cert.pem"),
            "证书 (*.pem *.crt);;所有文件 (*)",
        )
        if not target:
            return
        try:
            shutil.copyfile(source, target)
        except OSError as exc:
            QMessageBox.warning(self, "导出失败", str(exc))
            return
        self._set_status(f"证书已导出：{target}", ok=True)

    def closeEvent(self, event) -> None:
        # 只隐藏窗口；开关仍然有效，服务继续跑。
        super().closeEvent(event)


_DIALOG: MobileDialog | None = None


def show_mobile_dialog(parent: QWidget) -> MobileDialog:
    """菜单入口：复用同一个面板，避免重复创建服务。"""
    global _DIALOG
    store = getattr(parent, "store", None)
    if store is None:
        raise RuntimeError("手机访问面板需要主窗口的 Store")
    if _DIALOG is None:
        _DIALOG = MobileDialog(store, parent)
    _DIALOG.show()
    _DIALOG.raise_()
    _DIALOG.activateWindow()
    return _DIALOG


def _fmt_time(text: str) -> str:
    if not text:
        return "—"
    try:
        value = datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone()
    except ValueError:
        return text
    return value.strftime("%Y-%m-%d %H:%M")


def _mb(size: int | float) -> str:
    return f"{int(size or 0) / (1024 * 1024):.1f} MB"
