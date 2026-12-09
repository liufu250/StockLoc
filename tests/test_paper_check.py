"""打印设置里的「检查纸张」：只发命令，不读尺寸、不改纸型。

真机不参与：BLE 会话和后台任务都换成假的，QSettings 写到临时 ini。
这里覆盖的是「不接打印机也能确定对错」的部分：
按钮叫「检查纸张」、USB 隐藏/蓝牙显示、取消不发命令、打印任务进行中不发命令、
命令送达后不伪报「已测量/已读尺寸」也不改纸型、失败后控件恢复可点。
"""

from __future__ import annotations

try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QObject, QSettings, Signal
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QPushButton

import stockloc.ui.print_settings as ps

_app = QApplication.instance() or QApplication([])


class FakeSession(QObject):
    """BleSession 的最小替身：只关心 busy 判断和手动断开次数。"""

    connected = Signal(str)
    connect_failed = Signal(str)

    def __init__(self, busy: bool = False, ready: bool = False) -> None:
        super().__init__()
        self.busy = busy
        self.ready = ready
        self.disconnects = 0
        self.connected_addresses: list[str] = []
        self.paper_checks = 0
        self.paper_check_ends = 0
        self.uncertain = 0

    @property
    def is_busy(self) -> bool:
        return self.busy

    def is_ready(self, _address: str) -> bool:
        return self.ready

    def uncertain_remaining(self) -> int:
        return self.uncertain

    def disconnect(self) -> None:
        self.disconnects += 1

    def begin_paper_check(self) -> bool:
        if self.busy:
            return False
        self.disconnect()
        self.paper_checks += 1
        return True

    def end_paper_check(self) -> None:
        self.paper_check_ends += 1

    def connect_device(self, address: str) -> None:
        self.connected_addresses.append(address)


class FakeTask(QObject):
    """BleTask 的替身：不真的跑线程，测试里手动发 ok / failed。"""

    ok = Signal(object)
    failed = Signal(str)
    finished = Signal()

    def __init__(self, fn, *args, **kwargs) -> None:
        super().__init__()
        self.fn = fn
        self.args = args
        self.kwargs = kwargs
        self.started = False

    def start(self) -> None:
        self.started = True


class PaperCheckBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.ini = Path(self.tmp.name) / "label.ini"

        def _settings(*_args, **_kwargs):
            return QSettings(str(self.ini), QSettings.IniFormat)

        self._settings_patch = mock.patch.object(ps, "QSettings", _settings)
        self._settings_patch.start()
        self.addCleanup(self._settings_patch.stop)

        printers = mock.MagicMock()
        printers.availablePrinters.return_value = []
        printers.defaultPrinterName.return_value = ""
        self._printers_patch = mock.patch.object(ps, "QPrinterInfo", printers)
        self._printers_patch.start()
        self.addCleanup(self._printers_patch.stop)

        self.tasks: list[FakeTask] = []

        def _task(fn, *args, **kwargs):
            task = FakeTask(fn, *args, **kwargs)
            self.tasks.append(task)
            return task

        self._task_patch = mock.patch.object(ps, "BleTask", _task)
        self._task_patch.start()
        self.addCleanup(self._task_patch.stop)

        self.session = FakeSession()
        self._session_patch = mock.patch.object(
            ps, "get_ble_session", lambda: self.session
        )
        self._session_patch.start()
        self.addCleanup(self._session_patch.stop)

        self.sent = mock.MagicMock(return_value="LABEL_LEARN_SENT")
        self._send_patch = mock.patch.object(ps, "send_label_learning", self.sent)
        self._send_patch.start()
        self.addCleanup(self._send_patch.stop)

    def tearDown(self) -> None:
        for task in self.tasks:
            ps._BLE_TASKS.discard(task)
        self.tmp.cleanup()

    # ---------------- 构造 ----------------
    def dialog(self, *, bt: bool = True, address: str = "AA:BB:CC:DD:EE:FF"):
        widget = ps.PrintSettingsDialog()
        self.addCleanup(widget.deleteLater)
        if bt:
            widget.transport_bt.setChecked(True)
            widget.bt_printer.clear()
            widget.bt_printer.addItem("HM-T260L-a294", address)
        else:
            widget.transport_usb.setChecked(True)
            widget.usb_printer.clear()
            widget.usb_printer.addItem("Test Printer", "Test Printer")
        return widget

    def keys(self) -> set[str]:
        return set(QSettings(str(self.ini), QSettings.IniFormat).allKeys())

    def stored(self, key: str, default=None):
        return QSettings(str(self.ini), QSettings.IniFormat).value(key, default)

    # ---------------- 交互 ----------------
    def confirm(self, answer=True):
        return mock.patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.Yes if answer else QMessageBox.No,
        )


class ButtonNameTest(PaperCheckBase):
    def test_legacy_worker_error_is_normalized(self):
        self.assertEqual(
            ps._check_paper_text("标签学习失败，不要立即重复学习。"),
            "检查纸张失败，不要立即重复检查。",
        )

    def test_button_and_row_use_check_paper_wording(self):
        widget = self.dialog()
        self.assertEqual(widget.label_learn_btn.text(), "检查纸张…")

        # 对话框里所有可见文案都不再叫「标签学习」，行标签也统一成「检查纸张」
        texts = [child.text() for child in widget.findChildren(QLabel)]
        texts += [child.text() for child in widget.findChildren(QPushButton)]
        self.assertIn("检查纸张", texts)
        for text in texts:
            self.assertNotIn("标签学习", text)
            self.assertNotIn("纸张校准", text)

    def test_button_tooltip_states_what_the_printer_does(self):
        widget = self.dialog()
        tip = widget.label_learn_btn.toolTip()
        self.assertIn("打印机", tip)
        self.assertIn("不打印图案", tip)
        self.assertIn("空白纸", tip)


class TransportVisibilityTest(PaperCheckBase):
    def test_bluetooth_shows_the_button(self):
        widget = self.dialog(bt=True)
        self.assertTrue(widget.form.isRowVisible(widget.label_learn_btn))

    def test_usb_hides_the_button(self):
        widget = self.dialog(bt=False)
        self.assertFalse(widget.form.isRowVisible(widget.label_learn_btn))

    def test_switching_back_to_bluetooth_shows_it_again(self):
        widget = self.dialog(bt=False)
        widget.transport_bt.setChecked(True)
        widget.bt_printer.clear()
        widget.bt_printer.addItem("HM-T260L-a294", "AA:BB:CC:DD:EE:FF")
        self.assertTrue(widget.form.isRowVisible(widget.label_learn_btn))


class NoCommandWhenNotAllowedTest(PaperCheckBase):
    def test_cancel_sends_nothing(self):
        widget = self.dialog()
        with self.confirm(False):
            widget._learn_label()
        self.assertEqual(self.tasks, [])
        self.assertEqual(self.session.disconnects, 0)
        self.assertTrue(widget.label_learn_btn.isEnabled())

    def test_busy_session_sends_nothing(self):
        self.session.busy = True
        widget = self.dialog()
        with self.confirm(True), mock.patch.object(QMessageBox, "information") as info:
            widget._learn_label()
        self.assertEqual(self.tasks, [])
        self.assertEqual(self.session.disconnects, 0)
        info.assert_called_once()
        self.assertIn("检查纸张", info.call_args[0][2])
        self.assertTrue(widget.label_learn_btn.isEnabled())

    def test_existing_paper_check_sends_nothing(self):
        self.session.busy = True
        widget = self.dialog()
        with self.confirm(True), mock.patch.object(QMessageBox, "information"):
            widget._learn_label()
        self.assertEqual(self.tasks, [])
        self.assertEqual(self.session.paper_checks, 0)

    def test_busy_session_checks_before_showing_confirmation(self):
        self.session.busy = True
        widget = self.dialog()
        with mock.patch.object(QMessageBox, "question") as question, mock.patch.object(
            QMessageBox, "information"
        ) as info:
            widget._learn_label()
        question.assert_not_called()
        info.assert_called_once()

    def test_uncertain_print_result_blocks_paper_check(self):
        self.session.uncertain = 12
        widget = self.dialog()
        with mock.patch.object(QMessageBox, "question") as question, mock.patch.object(
            QMessageBox, "information"
        ) as info:
            widget._learn_label()
        question.assert_not_called()
        info.assert_called_once()
        self.assertIn("12 秒", info.call_args.args[2])

    def test_missing_address_sends_nothing(self):
        widget = self.dialog()
        widget.bt_printer.clear()
        with mock.patch.object(QMessageBox, "warning") as warning:
            widget._learn_label()
        self.assertEqual(self.tasks, [])
        warning.assert_called_once()


class ConfirmAndProgressTextTest(PaperCheckBase):
    def test_confirmation_describes_printer_side_check(self):
        widget = self.dialog()
        with self.confirm(False), mock.patch.object(
            QMessageBox, "question", wraps=QMessageBox.question
        ) as question:
            widget._learn_label()
        title, body = question.call_args[0][1], question.call_args[0][2]
        self.assertEqual(title, "检查纸张")
        # 整段快照：确认框只承诺打印机侧定位/校准，不夹带任何额外结论
        self.assertEqual(
            body,
            "将让所选打印机自己做一次纸张定位 / 校准。\n"
            "· 打印机不打印图案，但可能自动走出若干张空白纸。\n"
            "· 请先确认纸卷有余量、手机汉码已断开，并等打印机停止走纸。\n"
            "· 这次只发送检查命令，不改动纸型、宽高或间隙。\n\n"
            "开始检查纸张？",
        )

    def test_progress_text_is_check_paper(self):
        widget = self.dialog()
        with self.confirm(True), mock.patch.object(
            QMessageBox, "question", wraps=QMessageBox.question
        ):
            widget._learn_label()
        self.assertEqual(widget.status.text(), "正在发送检查纸张指令…")
        # 发送期间锁住会同时触发别的动作的控件
        self.assertFalse(widget.label_learn_btn.isEnabled())
        self.assertFalse(widget.detect_btn.isEnabled())
        self.assertFalse(widget.dialog_buttons.isEnabled())
        self.assertEqual(len(self.tasks), 1)
        task = self.tasks[0]
        self.assertTrue(task.started)
        self.assertIs(task.fn, self.sent)
        self.assertEqual(task.args[0], "AA:BB:CC:DD:EE:FF")
        self.assertEqual(self.session.disconnects, 1)
        self.assertEqual(self.session.paper_checks, 1)


class SuccessDoesNotClaimMeasurementTest(PaperCheckBase):
    def test_success_reports_sent_only_and_keeps_paper_settings(self):
        widget = self.dialog()
        before_keys = self.keys()

        with self.confirm(True):
            widget._learn_label()
        self.tasks[0].ok.emit("LABEL_LEARN_SENT")
        self.tasks[0].finished.emit()

        text = widget.status.text()
        # 整段快照：只报「命令已送出」，不报任何测量/校准结论
        self.assertEqual(
            text,
            "检查纸张指令已送达，打印机可能正在走纸；请等它完全停止，"
            "再点「检测」重新连接。这只表示命令送出，不代表已校准完成，"
            "也不会读回纸张尺寸。",
        )

        # 纸型 / 宽高 / 间隙一个字都不写
        self.assertEqual(self.stored("gap", 2.0), 2.0)
        self.assertIsNone(self.stored("width"))
        self.assertIsNone(self.stored("height"))
        self.assertIsNone(self.stored("paper_profiles"))
        self.assertIsNone(self.stored("paper_profile_name"))
        self.assertEqual(self.keys(), before_keys)
        self.assertAlmostEqual(widget.gap.value(), 2.0)

        # 成功路径同样恢复控件
        self.assertTrue(widget.label_learn_btn.isEnabled())
        self.assertTrue(widget.detect_btn.isEnabled())
        self.assertTrue(widget.dialog_buttons.isEnabled())
        self.assertEqual(self.session.paper_check_ends, 1)


class FailureRecoversControlsTest(PaperCheckBase):
    def test_failure_shows_check_paper_wording_and_restores_controls(self):
        widget = self.dialog()
        with self.confirm(True):
            widget._learn_label()
        self.assertFalse(widget.label_learn_btn.isEnabled())

        with mock.patch.object(QMessageBox, "warning") as warning:
            self.tasks[0].failed.emit(
                "标签学习指令发送结果无法确认；请先观察打印机。"
            )
        self.tasks[0].finished.emit()

        self.assertIn("检查纸张未确认", widget.status.text())
        self.assertNotIn("标签学习", widget.status.text())
        title, body = warning.call_args[0][1], warning.call_args[0][2]
        self.assertEqual(title, "检查纸张未确认")
        self.assertNotIn("标签学习", body)
        self.assertIn("不要立即重复检查", body)

        self.assertTrue(widget.label_learn_btn.isEnabled())
        self.assertTrue(widget.detect_btn.isEnabled())
        self.assertTrue(widget.bt_refresh.isEnabled())
        self.assertTrue(widget.dialog_buttons.isEnabled())
        self.assertEqual(self.session.paper_check_ends, 1)
        # 失败不碰纸型
        self.assertEqual(self.stored("gap", 2.0), 2.0)
        self.assertIsNone(self.stored("width"))


if __name__ == "__main__":
    unittest.main()
