try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import time
import unittest

from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox

_app = QApplication.instance() or QApplication([])


class HeadlessTest(unittest.TestCase):
    """测试进程的硬约定：无头运行，对话框直接返回默认值、不停下来等人点。"""

    def test_platform_is_offscreen(self):
        self.assertEqual(_app.platformName(), "offscreen")

    def test_dialogs_do_not_block(self):
        started = time.monotonic()
        self.assertEqual(
            QMessageBox.question(None, "标题", "内容"), QMessageBox.StandardButton.No
        )
        self.assertNotEqual(QDialog().exec(), QDialog.DialogCode.Accepted)
        self.assertEqual(QFileDialog.getOpenFileName(None, "选文件"), ("", ""))
        self.assertLess(time.monotonic() - started, 2)


if __name__ == "__main__":
    unittest.main()
