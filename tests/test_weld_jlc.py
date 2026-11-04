"""悬停浮层的嘉立创参数对比：真实夹具、纯缓存读取、后台预热。"""

from __future__ import annotations

try:  # 无头 + 禁弹窗
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import json
import tempfile
import time
import unittest
from pathlib import Path

from PySide6.QtCore import QEventLoop, QPoint, QPointF, QTimer
from PySide6.QtGui import QEnterEvent
from PySide6.QtWidgets import QApplication

from stockloc.jlc import JlcLookup
from stockloc.store import Store
from stockloc.ui import weld_page as wp
from stockloc.weld import InventoryIndex, WeldRow

_app = QApplication.instance() or QApplication([])
FIXTURES = Path(__file__).parent / "fixtures" / "jlc"


class NoLimit:
    def acquire(self) -> None:
        pass


def fixture_transport(keyword: str, _timeout: float) -> dict:
    """按编号/型号找夹具；找不到就返回一个空响应。"""
    path = FIXTURES / f"{keyword.upper()}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    for candidate in FIXTURES.glob("*.json"):
        data = json.loads(candidate.read_text(encoding="utf-8"))
        items = data.get("data", {}).get("componentPageInfo", {}).get("list", [])
        for item in items:
            model = str(item.get("componentModelEn") or "")
            if model and model.lower() == keyword.lower():
                return data
    return {"code": 200, "data": {"componentPageInfo": {"list": []}}}


def scraped_row(value: str, footprint: str, refs: str = "U1") -> dict:
    return {
        "cells": ["", refs, "", value, value, footprint, "", "使用:1"],
        "checked": False,
        "has_check": True,
        "key": f"row-{value}-{footprint}",
    }


class JlcPanelTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "jlc.db")
        self.page = None
        self.panel = None
        self.lookup = None

    def tearDown(self) -> None:
        if self.panel is not None:
            self.panel.deleteLater()
        self.store.conn.close()
        self.tmp.cleanup()

    # ---- 造数据 -------------------------------------------------------
    def _slot(self, pn: str, lcsc: str, spec: str = "0603", qty: int = 10):
        box = self.store.add_box(f"盒{lcsc or pn}", 2, 2, "", 1)
        self.store.set_slot(box, 0, 0, pn, qty, spec=spec)
        if lcsc:
            self.store.conn.execute(
                "INSERT OR REPLACE INTO parts (pn, lcsc) VALUES (?, ?)", (pn, lcsc)
            )
            self.store.conn.commit()
        return next(s for s in self.store.search("") if s.pn == pn)

    def _make_lookup(self, transport=None, counting=None):
        cache = Path(self.tmp.name) / "jlc_cache.json"
        if cache.exists():
            cache.unlink()
        self.lookup = JlcLookup(
            cache,
            transport=transport or (counting or fixture_transport),
            limiter=NoLimit(),
        )
        return self.lookup

    def _show(self, row: WeldRow, prime=()):
        for code in prime:
            self.lookup.get(code)
        self.panel = wp.WeldPanel(self.store, lookup=self.lookup)
        self.panel.resize(680, 700)
        token = wp.WeldPage._row_token(row)
        self.panel.set_data([(row, token)], {}, set())
        self.panel.grab()
        _app.processEvents()
        self.panel._show_row_tip(0, QPoint(10, 10))
        for _ in range(4):
            _app.processEvents()
        self.assertTrue(self.panel._tip_shown())
        return self.panel._tip.blocks[0]

    def _candidate_row(self, slot, value: str, footprint: str) -> WeldRow:
        return WeldRow(
            top_refs=["U1"],
            value=value,
            model=value,
            footprint=footprint,
            suggestions=[(slot, 0.83, "型号相似 0.83，封装一致")],
        )

    # ---- 夹具行数 -----------------------------------------------------
    def test_capacitor_compare_has_four_rows(self):
        slot = self._slot("100nF", "C1525", spec="0402")
        self._make_lookup()
        block = self._show(self._candidate_row(slot, "100nF", "0603"), prime=("C1525",))
        self.assertEqual([r.name for r in block.rows], ["容值", "精度", "耐压", "封装"])

    def test_resistor_compare_has_three_rows(self):
        slot = self._slot("10kΩ", "C25804", spec="0603")
        self._make_lookup()
        block = self._show(self._candidate_row(slot, "10kΩ", "0603"), prime=("C25804",))
        self.assertEqual([r.name for r in block.rows], ["阻值", "精度", "封装"])
        # 阻值相同（10k）→ 不标橙；封装相同 → 不标橙；精度本行没有 → 不标橙
        self.assertFalse(any(r.diff for r in block.rows))
        self.assertEqual(block.rows[1].need_text, "—")

    def test_ic_compare_lists_attributes_and_dashes(self):
        slot = self._slot("STM32F103C8T6", "C8734", spec="LQFP-48")
        self._make_lookup()
        block = self._show(
            self._candidate_row(slot, "STM32F103C8T6", "LQFP-48"), prime=("C8734",)
        )
        names = [r.name for r in block.rows]
        self.assertGreaterEqual(len(names), 3)
        self.assertIn("型号", names)
        self.assertIn("封装", names)
        # 立创属性也进来了（含中文翻译），缺失统一 —
        self.assertTrue(any(name not in ("型号", "品牌", "封装") for name in names))
        self.assertIn("—", [r.need_text for r in block.rows])
        self.assertTrue(all(r.need_text.strip() for r in block.rows))
        self.assertTrue(all(r.cand_text.strip() for r in block.rows))

    # ---- hover 不走网络 ----------------------------------------------
    def test_hover_never_calls_transport(self):
        calls = {"n": 0}

        def counting(keyword: str, timeout: float) -> dict:
            calls["n"] += 1
            return fixture_transport(keyword, timeout)

        slot = self._slot("100nF", "C1525")
        self._make_lookup(counting=counting)
        self.lookup.get("C1525")  # 预热/缓存命中
        calls["n"] = 0
        block = self._show(self._candidate_row(slot, "100nF", "0603"))
        self.assertEqual(calls["n"], 0)
        self.assertEqual(len(block.rows), 4)

    def test_uncached_slot_shows_local_rows_and_retry(self):
        slot = self._slot("100nF", "C99999")
        self._make_lookup()
        block = self._show(self._candidate_row(slot, "100nF", "0603"))
        # 没缓存：本行需求还在，参数列缺失；底部有重试入口
        self.assertEqual(block.rows[0].name, "位号")
        self.assertIsNotNone(block.hint_label)
        self.assertIn("点这里重试", block.hint_label.text())

    def test_retry_link_fetches_in_background(self):
        calls: list[str] = []

        def counting(keyword: str, timeout: float) -> dict:
            calls.append(keyword)
            return fixture_transport(keyword, timeout)

        slot = self._slot("100nF", "C1525")
        self._make_lookup(transport=counting)
        block = self._show(self._candidate_row(slot, "100nF", "0603"))
        self.assertIsNotNone(block.hint_label)
        self.assertIn("点这里重试", block.hint_label.text())
        # 点链接：后台 refresh=True 拉一次，主线程不等
        start = time.perf_counter()
        block.hint_label.linkActivated.emit("retry")
        self.assertLess(time.perf_counter() - start, 0.2)
        deadline = time.time() + 3
        while not calls and time.time() < deadline:
            _app.processEvents()
            time.sleep(0.01)
        self.assertEqual(calls, ["C1525"])
        # 等后台把缓存写盘、信号回主线程，别让 teardown 拆了临时目录
        while self.panel._jlc_pending and time.time() < deadline:
            _app.processEvents()
            time.sleep(0.01)
        self.assertEqual(self.panel._jlc_pending, 0)

    # ---- 后台预热 -----------------------------------------------------
    def test_warm_runs_in_background_and_ui_stays_responsive(self):
        def slow(keyword: str, timeout: float) -> dict:
            time.sleep(0.3)
            return fixture_transport(keyword, timeout)

        slot = self._slot("100nF", "C1525")
        row = self._candidate_row(slot, "100nF", "0603")
        self._make_lookup(transport=slow)
        self.panel = wp.WeldPanel(self.store, lookup=self.lookup)
        self.panel.resize(680, 700)
        token = wp.WeldPage._row_token(row)

        start = time.perf_counter()
        self.panel.set_data([(row, token)], {}, set())
        self.panel.start_jlc_warm([slot.lcsc])
        cost = time.perf_counter() - start
        self.assertLess(cost, 0.25, "打开板子时不能等网络")

        # 预热还在跑，事件循环照样转（UI 有响应）
        ticks = []
        QTimer.singleShot(0, lambda: ticks.append(1))
        _app.processEvents()
        self.assertEqual(ticks, [1])
        self.assertGreater(self.panel._jlc_pending, 0)

        # 等后台完成信号
        loop = QEventLoop()
        self.panel.jlcWarmed.connect(loop.quit)
        QTimer.singleShot(2000, loop.quit)
        loop.exec()
        self.assertEqual(self.panel._jlc_pending, 0)

        # 预热后再 hover：直接读缓存，表格是电容的 4 行
        self.panel._show_row_tip(0, QPoint(10, 10))
        for _ in range(4):
            _app.processEvents()
        block = self.panel._tip.blocks[0]
        self.assertEqual([r.name for r in block.rows], ["容值", "精度", "耐压", "封装"])

    def test_keyword_match_shows_note(self):
        slot = self._slot("STM32F103C8T6", "")
        self._make_lookup()
        self.lookup.get("STM32F103C8T6")
        self.assertIsNotNone(self.lookup.get("STM32F103C8T6"))
        block = self._show(
            self._candidate_row(slot, "STM32F103C8T6", "LQFP-48"),
            prime=(),
        )
        self.assertIsNotNone(block.note_label)
        self.assertIn("按型号匹配", block.note_label.text())


if __name__ == "__main__":
    unittest.main()
