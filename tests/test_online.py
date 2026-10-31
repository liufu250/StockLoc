try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import tempfile
import unittest
from pathlib import Path

from stockloc.ui.online_page import _html_download, _safe_download_path


class DownloadNameTests(unittest.TestCase):
    def test_html_names(self) -> None:
        self.assertTrue(_html_download("焊接辅助.html"))
        self.assertTrue(_html_download("weld.HTM"))
        self.assertFalse(_html_download("weld.zip"))
        self.assertFalse(_html_download(""))

    def test_keeps_name_and_avoids_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            first = _safe_download_path(base, "嘉立创 焊接.html")
            self.assertEqual(first.name, "嘉立创 焊接.html")
            first.write_text("x", encoding="utf-8")
            second = _safe_download_path(base, "嘉立创 焊接.html")
            self.assertEqual(second.name, "嘉立创 焊接_2.html")
            self.assertNotEqual(first, second)


if __name__ == "__main__":
    unittest.main()
