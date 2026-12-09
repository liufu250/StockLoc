"""搜索页采集的分页逻辑：先按销量排序，再读前两页。

不发网络请求：``LcscFetcher`` 用注入的假浏览器把「点销量 → 读卡片 → 点第 2 页
→ 读卡片」这条状态机跑一遍，验证卡片会合并且上限是 ``CARD_PAGES * CARD_PAGE_SIZE``。
"""

from __future__ import annotations

try:  # 无头 + 禁弹窗（tests/support.py）
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import json
import unittest
from unittest import mock

from stockloc.ui import lcsc_fetch
from stockloc.ui.lcsc_fetch import (
    CARD_PAGE_SIZE,
    CARD_PAGES,
    LcscFetcher,
    page_js,
)


class FakePage:
    """假 ``QWebEnginePage``：记录跑过的脚本，按脚本类型回放预设结果。"""

    def __init__(self, fetcher: "FakeFetcher") -> None:
        self._owner = fetcher

    def runJavaScript(self, script, callback) -> None:  # noqa: N802 —— Qt 命名
        self._owner.run(script, callback)


class FakeView:
    def __init__(self, fetcher: "FakeFetcher") -> None:
        self._owner = fetcher
        self._page = FakePage(fetcher)

    def page(self):
        return self._page

    def load(self, url) -> None:  # noqa: N802 —— Qt 命名
        self._owner.load(url.toString())

    def loadFinished(self):  # noqa: N802 —— Qt 命名
        return self._owner.loaded


class FakeFetcher:
    """把搜索页的行为模拟成脚本：点销量、读卡片、翻页。"""

    def __init__(self, pages: list[list[dict]]) -> None:
        self.pages = pages
        self.current_page = 0
        self.sorted = False
        self.scripts: list[str] = []
        self.loaded = _Signal()
        self.view = FakeView(self)

    def load(self, url: str) -> None:
        for listener in self.loaded.listeners:
            listener(True)

    def run(self, script: str, callback) -> None:
        self.scripts.append(script)
        if script.strip() == lcsc_fetch.SORT_JS.strip():
            self.sorted = True
            callback("1")
            return
        if "const want =" in script:  # page_js
            want = int(script.split('"')[1])
            if want - 1 < len(self.pages):
                self.current_page = want - 1
                callback("1")
            else:
                callback("0")
            return
        # CARDS_JS：把当前页卡片塞回去
        cards = self.pages[self.current_page] if self.current_page < len(self.pages) else []
        callback(json.dumps({"cards": cards}))


class _Signal:
    def __init__(self) -> None:
        self.listeners: list = []

    def connect(self, listener) -> None:  # noqa: N802 —— Qt 命名
        self.listeners.append(listener)


def card(code: str, price: float) -> dict:
    return {
        "pid": code[1:],
        "code": code,
        "tiers": [[100, price]],
        "text": (
            f"型号品牌TEST封装0603类目贴片电阻编号{code}"
            "阻值10kΩ精度±1%功率100mW"
        ),
    }


class PageScriptsTest(unittest.TestCase):
    def test_page_js_asks_for_the_wanted_page(self) -> None:
        script = page_js(2)
        self.assertIn('"2"', script)
        self.assertIn("size-\\[32px\\]", script)

    def test_constants_describe_a_top_60_run(self) -> None:
        self.assertEqual(CARD_PAGE_SIZE, 30)
        self.assertEqual(CARD_PAGES * CARD_PAGE_SIZE, 60)


class PagingTest(unittest.TestCase):
    """跑一遍「按销量 → 前两页 60 张卡片」。"""

    def setUp(self) -> None:
        self.scripts: list[str] = []
        self.pages = [
            [card(f"C{1000 + i}", 0.01 + i / 1000) for i in range(30)],
            [card(f"C{2000 + i}", 0.02 + i / 1000) for i in range(30)],
        ]

    def _run(self, pages, *, settle_ms: int = 0):
        fake = FakeFetcher(pages)
        fetcher = LcscFetcher(cache_path=None, use_cache=False)
        fetcher._view = fake.view
        payloads: list[dict] = []
        done: list[bool] = []
        fetcher.cardsReady.connect(payloads.append)
        fetcher.finished.connect(lambda: done.append(True))
        with mock.patch.object(lcsc_fetch, "_SETTLE_MS", settle_ms), mock.patch.object(
            lcsc_fetch, "_RETRY_MS", settle_ms
        ):
            fetcher.search(["10K 0603"])
            # 手动把排队中的定时器跑完（QTimer 需要事件循环；这里直接驱动回调）
            self._drive(fetcher)
        return fetcher, payloads, done, fake

    def _drive(self, fetcher) -> None:
        """用假页面跑完「排序 → 第 1 页 → 第 2 页」这几步（不依赖真实事件循环）。"""
        for _ in range(6):
            if fetcher._stage != "cards":
                break
            fetcher._poll_cards()

    def test_collects_both_pages_in_sales_order(self) -> None:
        fetcher, payloads, done, fake = self._run(self.pages)
        self.assertTrue(done, "整批应该走完")
        self.assertEqual(len(payloads), 1)
        payload = payloads[0]
        self.assertEqual(payload["query"], "10K 0603")
        self.assertTrue(payload["sorted"], "要先切到「销量」排序")
        codes = [c["code"] for c in payload["cards"]]
        self.assertEqual(len(codes), 60)
        self.assertEqual(codes[0], "C1000")
        self.assertEqual(codes[-1], "C2029")
        self.assertEqual(fake.current_page, 1)

    def test_duplicate_codes_across_pages_are_merged(self) -> None:
        """第 2 页若和第一页有重复，同一编号只留一条（按销量顺序）。"""
        pages = [
            [card(f"C{1000 + i}", 0.01) for i in range(30)],
            [card("C1000", 0.01)] + [card(f"C{2000 + i}", 0.02) for i in range(29)],
        ]
        _fetcher, payloads, _done, _fake = self._run(pages)
        self.assertEqual(len(payloads[0]["cards"]), 59)

    def test_missing_second_page_keeps_the_first(self) -> None:
        """只有一页结果（或第 2 页点不开）时，按已读到的收尾，不整批失败。"""
        _fetcher, payloads, done, _fake = self._run([self.pages[0]])
        self.assertTrue(done)
        self.assertEqual(len(payloads[0]["cards"]), 30)

    def test_empty_search_reports_failure(self) -> None:
        fetcher = LcscFetcher(cache_path=None, use_cache=False)
        fetcher._view = FakeFetcher([[]]).view
        messages: list[str] = []
        fetcher.statusText.connect(messages.append)
        done: list[bool] = []
        fetcher.finished.connect(lambda: done.append(True))
        with mock.patch.object(lcsc_fetch, "_RETRY_MS", 0), mock.patch.object(
            lcsc_fetch, "_SETTLE_MS", 0
        ):
            fetcher.search(["10K 0603"])
            for _ in range(lcsc_fetch._MAX_TRIES + 3):
                if fetcher._stage != "cards":
                    break
                fetcher._poll_cards()
        self.assertTrue(done, "重试到上限后应该跳过这个词并收尾")
        self.assertTrue(
            any("没有结果" in text or "还没" in text for text in messages),
            f"要给出原因：{messages}",
        )


if __name__ == "__main__":
    unittest.main()
