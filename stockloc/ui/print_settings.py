"""打印设置：蓝牙 / USB、打印机、分辨率、偏移、间隙、份数。"""

from __future__ import annotations

from PySide6.QtCore import QSettings, Qt
from PySide6.QtPrintSupport import QPrinterInfo
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..printing import printer_online
from .label import DEFAULT_HALFTONE, HALFTONE_CHOICES, halftone_key
from .printer_ble import (
    BLE_PROFILE_CHOICES,
    BleTask,
    ble_profile_key,
    get_ble_session,
    scan_ble,
    send_label_learning,
)

_BLE_TASKS: set = set()

_HALFTONE_HINTS = {
    "auto": "USB 交给打印机驱动做半色调；蓝牙用清晰阈值。",
    "threshold": "超采样后按 128 灰度切黑白，边缘最锐利。",
    "floyd": "误差扩散，斜边更柔和；小字可能略有噪点。",
    "bayer": "有序抖动，灰度过渡均匀；小字可能发花。",
}


def _check_paper_text(message: str) -> str:
    """worker 的旧文案还叫「标签学习」，界面统一叫「检查纸张」。"""
    return (
        (message or "")
        .replace("标签学习", "检查纸张")
        .replace("重复学习", "重复检查")
    )


def _looks_like_printer(name: str) -> bool:
    lower = (name or "").lower()
    return any(key in lower for key in ("printer", "hprt", "hm-t", "t260", "label"))


class PrintSettingsDialog(QDialog):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.settings = QSettings("stockloc", "label")
        self.setWindowTitle("打印设置")
        self.setMinimumWidth(480)

        self.transport_bt = QRadioButton("蓝牙")
        self.transport_usb = QRadioButton("USB")
        saved_transport = str(self.settings.value("transport", "bt")).lower()
        if saved_transport == "usb":
            self.transport_usb.setChecked(True)
        else:
            self.transport_bt.setChecked(True)
        self.transport_bt.toggled.connect(self._sync_transport)
        conn_row = QHBoxLayout()
        conn_row.setSpacing(12)
        conn_row.addWidget(self.transport_bt)
        conn_row.addWidget(self.transport_usb)
        conn_row.addStretch(1)

        # ---- 蓝牙 ----
        self.bt_printer = QComboBox()
        self.bt_printer.setMinimumWidth(250)
        self.bt_printer.currentIndexChanged.connect(self._unchecked)
        bt_refresh = QPushButton("刷新")
        bt_refresh.setFixedWidth(56)
        bt_refresh.clicked.connect(lambda: self.reload_bt(scan=True))
        self.bt_refresh = bt_refresh
        bt_row = QHBoxLayout()
        bt_row.setSpacing(6)
        bt_row.addWidget(self.bt_printer, 1)
        bt_row.addWidget(bt_refresh)
        self.bt_box = QWidget()
        self.bt_box.setLayout(bt_row)

        # ---- USB ----
        self.usb_printer = QComboBox()
        self.usb_printer.setMinimumWidth(250)
        self.usb_printer.currentIndexChanged.connect(self._unchecked)
        usb_refresh = QPushButton("刷新")
        usb_refresh.setFixedWidth(56)
        usb_refresh.clicked.connect(self.reload_usb)
        usb_row = QHBoxLayout()
        usb_row.setSpacing(6)
        usb_row.addWidget(self.usb_printer, 1)
        usb_row.addWidget(usb_refresh)
        self.usb_box = QWidget()
        self.usb_box.setLayout(usb_row)

        self.status = QLabel("")
        self.status.setObjectName("hint")
        self.detect_btn = QPushButton("检测")
        self.detect_btn.setFixedWidth(56)
        self.detect_btn.clicked.connect(self._detect)
        status_row = QHBoxLayout()
        status_row.setSpacing(6)
        status_row.addWidget(self.status, 1)
        status_row.addWidget(self.detect_btn)

        self.dpi = QComboBox()
        for value in (203, 300):
            self.dpi.addItem(f"{value} dpi", value)
        self.dpi.setCurrentIndex(
            max(0, self.dpi.findData(int(self.settings.value("dpi", 203) or 203)))
        )

        # 打印时的抗锯齿（灰度 → 黑白）算法；两路打印机都吃这个设置。
        self.halftone = QComboBox()
        self.halftone.setMinimumWidth(250)
        for key, label in HALFTONE_CHOICES:
            self.halftone.addItem(label, key)
        self.halftone.setCurrentIndex(
            max(
                0,
                self.halftone.findData(
                    halftone_key(self.settings.value("halftone", DEFAULT_HALFTONE))
                ),
            )
        )
        self.halftone.currentIndexChanged.connect(self._sync_halftone_hint)

        self.offset_x = QDoubleSpinBox()
        self.offset_y = QDoubleSpinBox()
        for box, key in ((self.offset_x, "offset_x"), (self.offset_y, "offset_y")):
            box.setRange(-10, 10)
            box.setDecimals(1)
            box.setSingleStep(0.1)
            box.setSuffix(" mm")
            box.setValue(float(self.settings.value(key, 0.0) or 0.0))
            box.setFixedWidth(90)
        offset_row = QHBoxLayout()
        offset_row.setSpacing(6)
        offset_row.addWidget(QLabel("X"))
        offset_row.addWidget(self.offset_x)
        offset_row.addWidget(QLabel("Y"))
        offset_row.addWidget(self.offset_y)
        offset_row.addStretch(1)

        self.gap = QDoubleSpinBox()
        self.gap.setRange(0, 5)
        self.gap.setDecimals(1)
        self.gap.setSingleStep(0.5)
        self.gap.setSuffix(" mm")
        self.gap.setValue(float(self.settings.value("gap", 2.0) or 0.0))
        self.gap.setFixedWidth(90)

        self.copies = QSpinBox()
        self.copies.setRange(1, 50)
        self.copies.setValue(int(self.settings.value("copies", 1) or 1))
        self.copies.setFixedWidth(90)

        # 蓝牙写入节奏：只给三个中文档位，具体分片/流控数字在 ble_worker.PROFILES 里。
        self.ble_profile = QComboBox()
        self.ble_profile.setMinimumWidth(250)
        for key, label in BLE_PROFILE_CHOICES:
            self.ble_profile.addItem(label, key)
        saved_profile = ble_profile_key()
        self.ble_profile.setCurrentIndex(
            max(0, self.ble_profile.findData(saved_profile))
        )
        self.label_learn_btn = QPushButton("检查纸张…")
        self.label_learn_btn.setToolTip(
            "由打印机自己做一次纸张定位/校准：不打印图案，可能走空白纸；"
            "命令送达不代表已校准完成，也读不到纸张尺寸。"
        )
        self.label_learn_btn.clicked.connect(self._learn_label)

        self.halftone_hint = QLabel("")
        self.halftone_hint.setObjectName("hint")
        self.halftone_hint.setWordWrap(True)

        self.hint = QLabel("")
        self.hint.setObjectName("hint")
        self.hint.setWordWrap(True)

        form = QFormLayout()
        form.setSpacing(10)
        form.addRow("连接", conn_row)
        form.addRow("蓝牙打印机", self.bt_box)
        form.addRow("USB 打印机", self.usb_box)
        form.addRow("状态", status_row)
        form.addRow("分辨率", self.dpi)
        form.addRow("抗锯齿", self.halftone)
        form.addRow("", self.halftone_hint)
        form.addRow("偏移", offset_row)
        form.addRow("间隙", self.gap)
        form.addRow("份数", self.copies)
        form.addRow("蓝牙写入", self.ble_profile)
        form.addRow("检查纸张", self.label_learn_btn)
        form.addRow("", self.hint)
        self.form = form

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("保存")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        self.dialog_buttons = buttons

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 14)
        layout.setSpacing(14)
        layout.addLayout(form)
        layout.addWidget(buttons)

        self.reload_bt()
        self.reload_usb()
        self._sync_halftone_hint()
        self._sync_transport()

    # ---------------- 设备列表 ----------------
    def reload_bt(self, scan: bool = False) -> None:
        if scan:
            self.status.setText("扫描中…")
            self.status.setStyleSheet("color: #8b95a7;")
            self.bt_refresh.setEnabled(False)
            task = BleTask(scan_ble, 6.0)
            task.ok.connect(self._scan_done)
            task.failed.connect(self._scan_failed)
            self._bt_task = task
            _BLE_TASKS.add(task)
            task.finished.connect(lambda: _BLE_TASKS.discard(task))
            task.start()
            return
        self._fill_bt([])

    def _scan_done(self, found) -> None:
        self.bt_refresh.setEnabled(True)
        items = [
            (name, address)
            for address, name, _rssi in found
            if _looks_like_printer(name)
        ]
        self._fill_bt(items)

    def _scan_failed(self, message: str) -> None:
        self.bt_refresh.setEnabled(True)
        QMessageBox.warning(self, "扫描失败", message)
        self._fill_bt([])

    def _fill_bt(self, items: list[tuple[str, str]]) -> None:
        saved_addr = str(self.settings.value("ble_address", ""))
        saved_name = str(self.settings.value("ble_name", ""))
        current = str(self.bt_printer.currentData() or "")
        if saved_addr and all(address != saved_addr for _, address in items):
            items.append((saved_name or saved_addr, saved_addr))
        self.bt_printer.blockSignals(True)
        self.bt_printer.clear()
        for name, address in items:
            self.bt_printer.addItem(name, address)
            self.bt_printer.setItemData(self.bt_printer.count() - 1, address, Qt.ToolTipRole)
        if not items:
            self.bt_printer.addItem("没有找到蓝牙打印机", "")
        else:
            wanted = current or saved_addr
            index = self.bt_printer.findData(wanted)
            if index >= 0:
                self.bt_printer.setCurrentIndex(index)
        self.bt_printer.blockSignals(False)
        if self.transport_bt.isChecked():
            self._unchecked()

    def reload_usb(self) -> None:
        saved = str(self.settings.value("printer", ""))
        current = str(self.usb_printer.currentData() or "")
        infos = QPrinterInfo.availablePrinters()
        self.usb_printer.blockSignals(True)
        self.usb_printer.clear()
        for info in infos:
            name = info.printerName()
            self.usb_printer.addItem(name, name)
        if infos:
            wanted = current or saved or QPrinterInfo.defaultPrinterName()
            index = self.usb_printer.findData(wanted)
            if index >= 0:
                self.usb_printer.setCurrentIndex(index)
        else:
            self.usb_printer.addItem("没有安装打印机", "")
        self.usb_printer.blockSignals(False)
        if self.transport_usb.isChecked():
            self._unchecked()

    # ---------------- 状态 ----------------
    def _sync_transport(self, *_args) -> None:
        bt = self.transport_bt.isChecked()
        self.form.setRowVisible(self.bt_box, bt)
        self.form.setRowVisible(self.usb_box, not bt)
        self.form.setRowVisible(self.gap, bt)
        self.form.setRowVisible(self.ble_profile, bt)
        self.form.setRowVisible(self.label_learn_btn, bt)
        self.hint.setText(
            (
                "蓝牙是 BLE；刷新会扫描附近设备，检测会连接并保持链路。\n"
                "打印机要开机；没电可插 USB 供电（不影响 BLE）。手机汉码先断开。\n"
                "打印卡顿或中途断连时，先试「保守」，信号好再用「快速」。\n"
                if bt
                else "USB 用系统里已安装的打印机；检测看队列状态。\n"
            )
            + "偏移单位毫米，正数向右 / 向下。"
        )
        self._unchecked()

    def _sync_halftone_hint(self, *_args) -> None:
        key = str(self.halftone.currentData() or DEFAULT_HALFTONE)
        self.halftone_hint.setText(_HALFTONE_HINTS.get(key, ""))

    def _unchecked(self, *_args) -> None:
        if self.transport_bt.isChecked():
            text = "未检测" if self.bt_printer.currentData() else "没有找到蓝牙打印机"
        else:
            text = "未检测" if self.usb_printer.currentData() else "没有安装打印机"
        self.status.setText(text)
        self.status.setStyleSheet("color: #8b95a7;")

    def _detect(self) -> None:
        if self.transport_bt.isChecked():
            address = str(self.bt_printer.currentData() or "")
            if not address:
                QMessageBox.warning(self, "没有打印机", "点「刷新」扫描附近的蓝牙打印机。")
                return
            session = get_ble_session()
            session.connected.connect(self._bt_connected, Qt.UniqueConnection)
            session.connect_failed.connect(
                self._bt_connect_failed, Qt.UniqueConnection
            )
            if session.is_ready(address):
                self.status.setText("在线（已连接）")
                self.status.setStyleSheet("color: #197a45;")
                return
            self.detect_btn.setEnabled(False)
            self.status.setText("检测中…")
            self.status.setStyleSheet("color: #8b95a7;")
            session.connect_device(address)
            return
        else:
            name = str(self.usb_printer.currentData() or "")
            if not name:
                QMessageBox.warning(self, "没有打印机", "先在系统里安装打印机驱动。")
                return
            online, reason = printer_online(name)
        if online:
            self.status.setText("在线")
            self.status.setStyleSheet("color: #197a45;")
        else:
            self.status.setText(reason)
            self.status.setStyleSheet("color: #c62828;")

    def _bt_connected(self, address: str) -> None:
        if address != str(self.bt_printer.currentData() or ""):
            return
        self.detect_btn.setEnabled(True)
        self.status.setText("在线（已连接）")
        self.status.setStyleSheet("color: #197a45;")

    def _bt_connect_failed(self, message: str) -> None:
        self.detect_btn.setEnabled(True)
        self.status.setText(message)
        self.status.setStyleSheet("color: #c62828;")

    def _learn_label(self) -> None:
        address = str(self.bt_printer.currentData() or "")
        if not address:
            QMessageBox.warning(self, "没有打印机", "点「刷新」扫描附近的蓝牙打印机。")
            return
        session = get_ble_session()
        if session.is_busy:
            QMessageBox.information(
                self, "打印任务进行中", "请等当前打印任务结束后，再检查纸张。"
            )
            return
        remaining = session.uncertain_remaining()
        if remaining:
            QMessageBox.information(
                self,
                "打印结果待确认",
                f"上一张打印结果仍待确认，请等待约 {remaining} 秒并先检查是否已出纸，"
                "再检查纸张。",
            )
            return
        answer = QMessageBox.question(
            self,
            "检查纸张",
            "将让所选打印机自己做一次纸张定位 / 校准。\n"
            "· 打印机不打印图案，但可能自动走出若干张空白纸。\n"
            "· 请先确认纸卷有余量、手机汉码已断开，并等打印机停止走纸。\n"
            "· 这次只发送检查命令，不改动纸型、宽高或间隙。\n\n"
            "开始检查纸张？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        if not session.begin_paper_check():
            QMessageBox.information(
                self, "操作进行中", "请等当前打印或检查纸张任务结束后再试。"
            )
            return
        self.label_learn_btn.setEnabled(False)
        self.detect_btn.setEnabled(False)
        self.bt_refresh.setEnabled(False)
        self.dialog_buttons.setEnabled(False)
        self.status.setText("正在发送检查纸张指令…")
        self.status.setStyleSheet("color: #8b95a7;")
        task = BleTask(
            send_label_learning,
            address,
            str(self.ble_profile.currentData() or "balanced"),
        )
        task.ok.connect(self._label_learning_sent)
        task.failed.connect(self._label_learning_failed)
        task.finished.connect(session.end_paper_check)
        self._label_learning_task = task
        _BLE_TASKS.add(task)
        task.finished.connect(lambda: _BLE_TASKS.discard(task))
        task.start()

    def _label_learning_sent(self, _result) -> None:
        self._finish_label_learning(
            "检查纸张指令已送达，打印机可能正在走纸；请等它完全停止，"
            "再点「检测」重新连接。这只表示命令送出，不代表已校准完成，"
            "也不会读回纸张尺寸。",
            "#8b6d00",
        )

    def _label_learning_failed(self, message: str) -> None:
        reason = _check_paper_text(str(message))
        # worker 也用「检查纸张指令…」开头，避免状态栏拼成「未确认：检查纸张指令…」
        for prefix in ("检查纸张指令", "检查纸张"):
            if reason.startswith(prefix):
                reason = reason[len(prefix):]
                break
        self._finish_label_learning(f"检查纸张未确认：{reason}", "#c62828")
        QMessageBox.warning(
            self,
            "检查纸张未确认",
            f"{reason}\n\n先看打印机是否在走纸，不要立即重复检查。",
        )

    def _finish_label_learning(self, message: str, color: str) -> None:
        self.label_learn_btn.setEnabled(True)
        self.detect_btn.setEnabled(True)
        self.bt_refresh.setEnabled(True)
        self.dialog_buttons.setEnabled(True)
        self.status.setText(message)
        self.status.setStyleSheet(f"color: {color};")

    # ---------------- 保存 ----------------
    def _save(self) -> None:
        if self.transport_bt.isChecked():
            address = str(self.bt_printer.currentData() or "")
            if not address:
                QMessageBox.warning(
                    self,
                    "没有打印机",
                    "没有找到蓝牙打印机。\n点「刷新」扫描附近的设备。",
                )
                return
            self.settings.setValue("ble_address", address)
            self.settings.setValue("ble_name", self.bt_printer.currentText())
        else:
            name = str(self.usb_printer.currentData() or "")
            if not name:
                QMessageBox.warning(
                    self,
                    "没有打印机",
                    "没有找到打印机。\n先在系统里安装驱动，再点「刷新」。",
                )
                return
            self.settings.setValue("printer", name)
        self.settings.setValue("transport", "bt" if self.transport_bt.isChecked() else "usb")
        self.settings.setValue("dpi", int(self.dpi.currentData() or 203))
        self.settings.setValue(
            "halftone", halftone_key(self.halftone.currentData())
        )
        self.settings.setValue("offset_x", self.offset_x.value())
        self.settings.setValue("offset_y", self.offset_y.value())
        self.settings.setValue("gap", self.gap.value())
        self.settings.setValue("copies", self.copies.value())
        self.settings.setValue(
            "ble_profile", str(self.ble_profile.currentData() or "balanced")
        )
        self.settings.sync()
        from .printer_link import get_printer_link

        get_printer_link().reload()
        self.accept()
