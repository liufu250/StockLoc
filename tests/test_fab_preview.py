"""直接打开 Gerber 不建假 BOM；离线场景使用制造坐标和独立两面纹理。"""

import base64
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from tests import support  # noqa: F401
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QMessageBox

from stockloc.gerber import load_fab
from stockloc.store import Store
from stockloc.ui.fab_preview import write_preview
from stockloc.ui.gerber_view import PlacementMark
from stockloc.ui.weld_page import WeldPage
from tests.test_fab_positions import sample
from tests.test_gerber_view import BOTTOM_PAD, MASK, OUTLINE, PAD

_app = QApplication.instance() or QApplication([])


class LocalFabTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "板.zip"
        with zipfile.ZipFile(self.path, "w") as package:
            for name, text in (("board.GKO", OUTLINE), ("board.GTL", PAD),
                               ("board.GBL", BOTTOM_PAD), ("board.GTS", MASK)):
                package.writestr(name, text)

    def _page(self):
        store = Store(self.root / "test.db")
        self.addCleanup(store.conn.close)
        page = WeldPage(store)
        self.addCleanup(page.deleteLater)
        self.addCleanup(page.close)
        return store, page

    def test_direct_open_leaves_library_unchanged_and_bad_zip_keeps_active_view(self):
        store, page = self._page()
        with mock.patch.object(page, "_ensure_web", side_effect=AssertionError("不应该打开立创页面")):
            page.open_path(str(self.path))
        self.assertIs(page.stack.currentWidget(), page._fab_view)
        self.assertTrue(page._fab_view.has_board())
        self.assertEqual(store.bom_boards(), [])
        self.assertEqual(page._rows, [])
        self.assertEqual(page.file_label.toolTip(), str(self.path))
        page._model_side("bottom")
        bad = self.root / "坏.zip"
        bad.write_bytes(b"broken")
        with mock.patch.object(QMessageBox, "warning") as warning:
            page.open_path(str(bad))
        warning.assert_called_once()
        self.assertEqual(page._fab_view.side(), "bottom")
        self.assertEqual(page.file_label.toolTip(), str(self.path))

    def test_exact_ref_search_shows_source_value_and_reports_missing_coordinates(self):
        store, page = self._page()
        with zipfile.ZipFile(self.path, "a") as package:
            package.writestr("FlyingProbeTesting.json", sample([
                [0, 3, "C2", 8, "B"], [0, 3, "C2", 8, "B"], [90, 6, "C20", 18, "T"]
            ]))
        page.open_path(str(self.path))
        self.assertEqual(len(page._fab_view._placements), 2)
        page.fab_ref.setText(" c2 ")
        page.fab_ref.returnPressed.emit()
        self.assertEqual(page._fab_view._selected, {"C2"})
        self.assertEqual(page._fab_view.side(), "bottom")
        self.assertIn("未提供元件值", page.status.text())

        board = store.add_bom_board("含 BOM 的板", [
            {"bottom": ["c2"], "value": "100nF", "footprint": "C0603"},
            {"top": ["C20", "C3"], "value": "10uF"},
        ], kind="weld")
        store.set_bom_board_file(board, "fab", self.path.name, self.path.read_bytes())
        self.assertTrue(page.load_board(board))
        self.assertIn("BOM 位号匹配 2/3", page.file_label.toolTip())
        row = next(row for row in page._rows if any(ref.upper() == "C2" for ref in row.refs))
        token = page._row_token(row)
        page.set_weld_mark(token, True)
        self.assertEqual(page._fab_view._welded, {ref.upper() for ref in row.refs})
        page.set_weld_mark(token, False)
        self.assertEqual(page._fab_view._welded, set())
        page.fab_ref.setText("C2")
        page.fab_ref.returnPressed.emit()
        self.assertIn("BOM：值 100nF · 封装 C0603", page.status.text())
        self.assertEqual(page._fab_view._selected, {"C2"})
        self.assertIn("值 10uF", page._fab_view.ref_detail("C20"))
        page.fab_ref.setText("C3")
        page.fab_ref.returnPressed.emit()
        self.assertEqual(page._fab_view._selected, set())
        self.assertIn("C3 没有板上坐标", page.status.text())

    def test_standalone_contains_mm_geometry_two_textures_and_only_inline_scripts(self):
        fab = load_fab(self.path)
        fab.drills = [(12.0, 8.0, 1.2)]
        mark = PlacementMark("U1", 8, 10, 3, 2, 45, "bottom")
        target = self.root / "板.html"
        write_preview(target, fab, [mark], "测试</script>板", welded_refs=("u1",))
        content = target.read_text(encoding="utf-8")
        data = json.JSONDecoder().raw_decode(content.split("window.fabData=", 1)[1])[0]
        self.assertNotIn('<script src=', content)
        self.assertNotIn('测试</script>', content)
        self.assertEqual((data['width'], data['height'], data['thickness']), (40, 20, 1.6))
        self.assertEqual(data['drills'], [[12.0, 8.0, 1.2]])
        self.assertEqual(data['placements'][0]['side'], 'bottom')
        self.assertEqual(data['welded'], ['U1'])
        self.assertIn("setWelded", content)
        self.assertIn("0xff4d4f", content)
        self.assertIn("0x2fbf71", content)
        self.assertIn("attribute float selectedMark", content)
        self.assertIn("attribute float hoveredMark", content)
        self.assertIn("0xffd34d", content)
        self.assertIn("vec3 markColor = mix(statusColor, hot, vMarkSelected)", content)
        self.assertNotEqual(data['top'], data['bottom'])
        for side in ('top', 'bottom'):
            image = QImage.fromData(base64.b64decode(data[side].split(',', 1)[1]))
            self.assertFalse(image.isNull())
            self.assertEqual(image.pixelColor(round(image.width() * 12 / 40), round(image.height() * (1 - 8 / 20))).alpha(), 0)
