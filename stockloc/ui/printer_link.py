"""窗口右上角的打印机连接状态：蓝牙 / USB 的连接、断开。"""

from __future__ import annotations

from PySide6.QtCore import QObject, QSettings, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QWidget,
)


class StatusDot(QWidget):
    """打印机状态圆点：自己画圆，不靠 QSS 的 border-radius（8px 小图上会画成方块）。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedSize(8, 8)
        self._color = "#8b95a7"

    def set_color(self, color: str) -> None:
        self._color = color
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self._color))
        painter.drawEllipse(0, 0, 8, 8)
        painter.end()

from ..printing import printer_online
from .printer_ble import get_ble_session

_LINK: "PrinterLink | None" = None


class PrinterLink(QObject):
    changed = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._settings = QSettings("stockloc", "label")
        self._session = get_ble_session()
        self._session.connected.connect(self._bt_connected)
        self._session.connect_failed.connect(self._bt_failed)
        self._session.disconnected.connect(self._bt_disconnected)

        self._transport = "bt"
        self._bt_address = ""
        self._bt_name = ""
        self._bt_state = "disconnected"
        self._bt_error = ""
        self._usb_name = ""
        self._usb_connected = False
        self._usb_checked = False
        self._usb_error = ""
        self.reload()

    # ---------------- 状态 ----------------
    @property
    def transport(self) -> str:
        return self._transport

    @property
    def bt_state(self) -> str:
        return self._bt_state

    @property
    def bt_error(self) -> str:
        return self._bt_error

    @property
    def bt_name(self) -> str:
        return self._bt_name

    @property
    def bt_address(self) -> str:
        return self._bt_address

    @property
    def usb_connected(self) -> bool:
        return self._usb_connected

    @property
    def usb_error(self) -> str:
        return self._usb_error

    @property
    def usb_name(self) -> str:
        return self._usb_name

    def reload(self) -> None:
        self._settings.sync()
        old_transport = self._transport
        old_bt = self._bt_address
        old_usb = self._usb_name

        self._transport = str(self._settings.value("transport", "bt")).lower()
        self._bt_address = str(self._settings.value("ble_address", ""))
        self._bt_name = str(self._settings.value("ble_name", "")) or self._bt_address
        self._usb_name = str(self._settings.value("printer", ""))

        if old_transport != "bt" and self._transport == "bt":
            self._session.enable_auto_connect()

        if self._transport != "bt":
            if self._bt_state in ("connected", "connecting") or self._session.is_ready(
                old_bt
            ):
                self._session.disconnect()
            self._bt_state = "disconnected"
            self._bt_error = ""
        elif old_bt != self._bt_address:
            if old_bt:
                self._session.disconnect()
            self._bt_state = "disconnected"
            self._bt_error = ""
        elif self._session.is_ready(self._bt_address):
            self._bt_state = "connected"

        if self._transport == "usb" and (
            old_transport != "usb"
            or old_usb != self._usb_name
            or not self._usb_checked
        ):
            self._usb_connected, self._usb_error = self._check_usb()
            self._usb_checked = True

        self.changed.emit()

    # ---------------- 蓝牙 ----------------
    def set_transport(self, transport: str) -> None:
        transport = "usb" if transport == "usb" else "bt"
        if transport == self._transport:
            return
        self._transport = transport
        self._settings.setValue("transport", transport)
        self._settings.sync()

        if transport == "usb":
            if self._bt_state in ("connected", "connecting") or self._session.is_ready(
                self._bt_address
            ):
                self._session.disconnect()
            self._bt_state = "disconnected"
            self._bt_error = ""
            self._usb_connected, self._usb_error = self._check_usb()
            self._usb_checked = True
        else:
            self._session.enable_auto_connect()
            self._bt_state = (
                "connected" if self._session.is_ready(self._bt_address) else "disconnected"
            )
            self._bt_error = ""
        self.changed.emit()

    def connect_bt(self) -> None:
        if not self._bt_address:
            self._bt_state = "error"
            self._bt_error = "没有配置蓝牙打印机，先在打印设置里选择"
            self.changed.emit()
            return
        self._bt_state = "connecting"
        self._bt_error = ""
        self.changed.emit()
        self._session.connect_device(self._bt_address)

    def disconnect_bt(self) -> None:
        self._bt_state = "disconnected"
        self._bt_error = ""
        self.changed.emit()
        self._session.disconnect()

    def _bt_connected(self, address: str) -> None:
        if address == self._bt_address:
            self._bt_state = "connected"
            self._bt_error = ""
            self.changed.emit()

    def _bt_failed(self, message: str) -> None:
        if self._transport == "bt":
            self._bt_state = "error"
            self._bt_error = message
            self.changed.emit()

    def _bt_disconnected(self) -> None:
        self._bt_state = "disconnected"
        self.changed.emit()

    # ---------------- USB ----------------
    def connect_usb(self) -> None:
        self._usb_connected, self._usb_error = self._check_usb()
        self._usb_checked = True
        self.changed.emit()

    def disconnect_usb(self) -> None:
        self._usb_connected = False
        self._usb_error = ""
        self._usb_checked = True
        self.changed.emit()

    def _check_usb(self) -> tuple[bool, str]:
        if not self._usb_name:
            return False, "没有选择 USB 打印机"
        online, reason = printer_online(self._usb_name)
        return online, "" if online else reason


class PrinterLinkWidget(QWidget):
    """顶栏里的打印机连接胶囊：左边「蓝牙 / USB」，右边状态点和连接按钮。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.link = get_printer_link()

        self.dot = StatusDot()
        self.text = QLabel("")
        self.text.setObjectName("hint")
        self.transport = QComboBox()
        self.transport.addItem("蓝牙", "bt")
        self.transport.addItem("USB", "usb")
        self.transport.setFixedWidth(72)
        self.transport.setToolTip("选择蓝牙或 USB 连接")
        self.transport.currentIndexChanged.connect(self._transport_changed)
        self.btn = QPushButton("连接")
        self.btn.setObjectName("ghost")
        self.btn.setFixedWidth(56)
        self.btn.setCursor(Qt.PointingHandCursor)
        self.btn.clicked.connect(self._toggle)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(self.transport)
        layout.addWidget(self.dot)
        layout.addWidget(self.text)
        layout.addWidget(self.btn)

        # 状态文字长度会变（未连接 / 连接中… / 连接失败），给它固定一段宽度，
        # 免得顶栏右边的东西跟着左右抖。
        self.text.setMinimumWidth(58)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._compact = False

        self.link.changed.connect(self.refresh)
        self.refresh()

    def set_compact(self, compact: bool) -> None:
        """窄窗口时只留状态点：字省了，颜色还看得出连没连。"""
        if compact == self._compact:
            return
        self._compact = compact
        self.text.setVisible(not compact)
        self.dot.setToolTip(self.text.toolTip())
        self.adjustSize()

    def _transport_changed(self, _index: int) -> None:
        self.link.set_transport(str(self.transport.currentData() or "bt"))

    def _toggle(self) -> None:
        link = self.link
        if link.transport == "bt":
            if link.bt_state in ("connected", "connecting"):
                link.disconnect_bt()
            else:
                link.connect_bt()
        else:
            if link.usb_connected:
                link.disconnect_usb()
            else:
                link.connect_usb()

    def refresh(self) -> None:
        link = self.link
        wanted = 0 if link.transport == "bt" else 1
        self.transport.blockSignals(True)
        self.transport.setCurrentIndex(wanted)
        self.transport.blockSignals(False)

        if link.transport == "bt":
            state = link.bt_state
            if state == "connected":
                color = "#197a45"
                text = "已连接"
                button = "断开"
                enabled = True
                tip = f"蓝牙：{link.bt_name or link.bt_address}"
            elif state == "connecting":
                color = "#2563eb"
                text = "连接中…"
                button = "取消"
                enabled = True
                tip = "蓝牙：正在连接打印机…"
            elif state == "error":
                color = "#c62828"
                text = "连接失败"
                button = "连接"
                enabled = True
                tip = f"蓝牙：{link.bt_error or '连接失败'}"
            else:
                color = "#8b95a7"
                text = "未连接"
                button = "连接"
                enabled = True
                tip = (
                    f"蓝牙：点击连接 {link.bt_name}"
                    if link.bt_address
                    else "蓝牙：还没有选择打印机，先在打印设置里选择"
                )
        else:
            if link.usb_connected:
                color = "#197a45"
                text = "在线"
                button = "断开"
                enabled = True
                tip = f"USB：{link.usb_name} · 断开只让本程序暂停使用，不会删除系统打印机"
            elif link.usb_error:
                color = "#c62828"
                text = "离线"
                button = "连接"
                enabled = True
                tip = f"USB：{link.usb_error}"
            else:
                color = "#8b95a7"
                text = "已断开"
                button = "连接"
                enabled = True
                tip = "USB：点击连接，重新检查 USB 打印机"

        self.dot.set_color(color)
        self.text.setText(text)
        self.text.setStyleSheet(f"color: {color};")
        self.btn.setText(button)
        self.btn.setEnabled(enabled)
        self.setToolTip(tip)
        self.text.setToolTip(tip)
        self.btn.setToolTip(tip)


def get_printer_link() -> PrinterLink:
    global _LINK
    if _LINK is None:
        from PySide6.QtWidgets import QApplication

        _LINK = PrinterLink(QApplication.instance())
    return _LINK
