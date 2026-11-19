"""淘宝面板的读价脚本：只看「商品链接 + 附近文字 + ¥ 数字」，不猜、不写库。"""

from __future__ import annotations

try:  # 无头 + 禁弹窗（tests/support.py）
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import tempfile
import unittest
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from stockloc.buylist import TaobaoOffer, taobao_offers
from stockloc.store import Store
from stockloc.ui.taobao_panel import SCRAPE_JS, TaobaoPanel

_app = QApplication.instance() or QApplication([])


class ScrapeScriptTest(unittest.TestCase):
    def test_script_is_an_iife_returning_rows(self) -> None:
        # WebView2 会把脚本包成 `return (…\n)`，所以必须是一个表达式而不是语句块
        self.assertTrue(SCRAPE_JS.strip().startswith("(() =>"))
        self.assertTrue(SCRAPE_JS.strip().endswith(")()"))
        for needle in (r"item\.taobao\.com", r"detail\.tmall\.com", "¥", "out.push"):
            self.assertIn(needle, SCRAPE_JS)

    def test_rows_are_filtered_and_price_is_lower_bound(self) -> None:
        rows = [
            {"href": "https://item.taobao.com/item.htm?id=1", "title": "10K 0603",
             "price": "¥1.20"},
            {"href": "https://item.taobao.com/item.htm?id=2", "title": "无价广告"},
            {"href": "https://detail.tmall.com/item.htm?id=3", "title": "2.5-3.1",
             "price": "2.5-3.1", "priceHigh": "3.1"},
        ]
        offers = taobao_offers(rows)
        self.assertEqual([offer.price for offer in offers], [1.2, 2.5])
        self.assertEqual(offers[1].price_high, 3.1)
        self.assertIn("–3.10", offers[1].price_text)

    def test_garbage_input_is_ignored(self) -> None:
        self.assertEqual(taobao_offers([]), [])
        self.assertEqual(taobao_offers([None, "text", {"title": ""}]), [])
        self.assertEqual(taobao_offers([{"price": "abc"}]), [])


class PanelWithoutBrowserTest(unittest.TestCase):
    """没装 qtwebview2/WebEngine 时也要能打开面板、给出人话提示。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "stock.db")
        self.panel = TaobaoPanel(self.store)

    def tearDown(self) -> None:
        self.panel.deleteLater()
        self.store.conn.close()
        self.tmp.cleanup()
        _app.processEvents()

    def test_read_prices_without_page_explains(self) -> None:
        self.panel.set_keyword("10kΩ 0402")
        self.assertIn("10kΩ", self.panel.search_edit.text())
        self.panel.read_prices()
        self.assertIn("还没有打开淘宝页面", self.panel.status.text())

    def test_offer_selection_emits(self) -> None:
        got: list[TaobaoOffer] = []
        self.panel.offerSelected.connect(got.append)
        self.panel._set_offers(
            [TaobaoOffer(title="10K 0603", url="https://item.taobao.com/1", price=0.5)]
        )
        self.assertEqual(self.panel.list.count(), 1)
        self.assertFalse(self.panel.pick_btn.isEnabled())
        self.panel.list.setCurrentRow(0)
        self.assertTrue(self.panel.pick_btn.isEnabled())
        self.panel.pick_btn.click()
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0].price, 0.5)
        self.assertIn("¥0.50", self.panel.list.item(0).text())

    def test_double_click_opens_product_page(self) -> None:
        """双击候选打开商品页（看数量价/运费），不再直接填价。"""
        from unittest import mock

        got: list[TaobaoOffer] = []
        self.panel.offerSelected.connect(got.append)
        offer = TaobaoOffer(
            title="10K 0603", url="https://item.taobao.com/item.htm?id=9", price=0.5
        )
        self.panel._set_offers([offer])
        with mock.patch.object(self.panel, "load_url", return_value=True) as load:
            self.panel.list.itemDoubleClicked.emit(self.panel.list.item(0))
        load.assert_called_once_with(offer.url)
        self.assertEqual(got, [])
        self.assertIn("商品页", self.panel.status.text())

    def test_double_click_without_link_explains(self) -> None:
        self.panel._set_offers([TaobaoOffer(title="无链接广告", price=0.01)])
        self.panel.list.itemDoubleClicked.emit(self.panel.list.item(0))
        self.assertIn("没有商品链接", self.panel.status.text())

    def test_double_click_is_blocked_while_running(self) -> None:
        self.panel._set_offers(
            [TaobaoOffer(title="10K 0603", url="https://item.taobao.com/1", price=0.5)]
        )
        self.panel.allow_page_open = False
        self.panel.list.itemDoubleClicked.emit(self.panel.list.item(0))
        self.assertIn("自动询价正在跑", self.panel.status.text())

    def test_search_without_keyword_explains(self) -> None:
        self.panel.search_edit.clear()
        self.panel.search_current()
        self.assertIn("搜索词", self.panel.status.text())


if __name__ == "__main__":
    unittest.main()
