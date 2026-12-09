"""3D 里点一颗元件：同一面的同类一起点亮，左侧（搜索行 / 手贴卡 / 机贴卡）跟着选中。"""

from __future__ import annotations

try:  # 无头 + 禁弹窗
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import json
import tempfile
import unittest
from pathlib import Path

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from stockloc.store import Store
from stockloc.ui.weld_page import WeldPage
from stockloc.weld import WeldRow, rows_from_scraped, same_type_refs, split_faces

_app = QApplication.instance() or QApplication([])

HEADERS = [
    "已焊接", "顶层位号", "底层位号", "参数",
    "元件型号", "元件封装", "立创编号", "用量",
]


def scraped(
    value: str,
    footprint: str,
    refs: str,
    qty: int,
    bottom_refs: str = "",
) -> dict:
    return {
        "cells": [
            "", refs, bottom_refs, value, value, footprint, "", f"使用:{qty}"
        ],
        "checked": False,
        "has_check": True,
        "key": f"{value}-{refs}{bottom_refs}",
    }


ROWS = [
    # 一行里正反面都有（乐享板上的 1kΩ 就是这样）：点顶面那颗只亮顶面
    scraped("1kΩ", "R0402", "R7", 5, bottom_refs="R62, R60, R61, R63"),
    # 同值同封装被立创拆成两行，一顶一底：各算各的一面
    scraped("100nF", "C0402", "C2, C11", 2),
    scraped("100nF", "C0402", "", 1, bottom_refs="C30"),
    # 顶面一行三颗，同值同封装另外还有被拆出去的一行
    scraped("10kΩ", "R0603", "R1, R5, R6", 3),
    scraped("10K", "0603", "R9", 1),
    # 封装不同就不是同一类
    scraped("1kΩ", "R0603", "R8", 1),
    # 直插件：同一位号正反面都是它自己
    scraped("9P", "HDR-2.54", "J1", 1, bottom_refs="J1"),
]


def side_payloads(scripts) -> list[dict]:
    """只挑分层高亮那一路的脚本（别的注入脚本也可能同时跑）。"""
    out: list[dict] = []
    for script in scripts:
        tail = script[script.rfind("})(") + 3:] if "})(" in script else ""
        if tail.startswith('{"top"'):
            out.append(json.loads(tail[: tail.rfind(")")]))
    return out


class SameTypeRefsTest(unittest.TestCase):
    """纯逻辑：哪些位号算同一类（同值 + 同封装）。"""

    def _row(self, *refs, value="10kΩ", footprint="R0603", bottom=()):
        return WeldRow(
            top_refs=list(refs),
            bottom_refs=list(bottom),
            value=value,
            footprint=footprint,
        )

    def test_merges_same_value_and_package(self) -> None:
        rows = [
            self._row("R1", "R2"),
            self._row("R4", value="10K", footprint="0603"),
            self._row("R9", value="1kΩ"),
            self._row("C5", value="10nF", footprint="C0603"),
            self._row("R7", value="10kΩ", footprint="R0805"),
        ]
        top, bottom = same_type_refs(rows, rows[0])
        self.assertEqual(top, ["R1", "R2", "R4"])
        self.assertEqual(bottom, [])

    def test_both_layers_kept_apart(self) -> None:
        rows = [
            self._row("C2", "C11", value="100nF", footprint="C0603"),
            self._row(value="0.1uF", footprint="C0603", bottom=("C20",)),
        ]
        top, bottom = same_type_refs(rows, rows[0])
        self.assertEqual(top, ["C2", "C11"])
        self.assertEqual(bottom, ["C20"])

    def test_different_package_not_merged(self) -> None:
        rows = [self._row("R1"), self._row("R4", footprint="R0805")]
        top, _bottom = same_type_refs(rows, rows[0])
        self.assertEqual(top, ["R1"])

    def test_refs_without_value_or_model_not_merged(self) -> None:
        rows = [
            self._row("J1", value="", footprint=""),
            self._row("J2", value="", footprint=""),
        ]
        top, _bottom = same_type_refs(rows, rows[0])
        self.assertEqual(top, ["J1"])


class GroupPickTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "group.db")
        self.page = WeldPage(self.store)
        self.page._last_path = ""
        self.page._loaded_once = True
        self.page.resize(1100, 760)
        self.page.show()
        self.page._rows = split_faces(
            rows_from_scraped([{"headers": HEADERS, "rows": ROWS}])
        )
        self.page._index_loaded = False
        self.page._match_rows()
        self.page._ensure_board()
        self.page._refresh_panel()
        self.panel = self.page.panel
        self.calls: list[str] = []
        self.page._web = object()
        self.page._run_js = lambda script, callback=None: self.calls.append(script)
        self.panel.set_mode("search")
        QTest.qWait(160)
        self.calls.clear()

    def tearDown(self) -> None:
        self.calls.clear()
        self.page.close()
        self.page.deleteLater()
        _app.processEvents()
        self.store.conn.close()
        self.tmp.cleanup()

    # ---- 小工具 ----
    def _row(self, ref: str) -> WeldRow:
        return next(row for row in self.page._rows if ref in row.refs)

    def _token(self, ref: str) -> str:
        return WeldPage._row_token(self._row(ref))

    def _pick(self, ref: str, tick: float = 1.0) -> None:
        self.page.on_board_ref(ref, tick)
        QTest.qWait(220)

    def _last_payload(self) -> dict:
        return side_payloads(self.calls)[-1]

    # ---- 3D 点一颗 → 同一面的同类点亮 ----
    def test_search_pick_lights_same_type_on_that_face(self) -> None:
        self._pick("R5")
        payload = self._last_payload()
        # 同值同封装被拆成两行（R9 也是 10kΩ/0603）：顶面的一起亮
        self.assertEqual(payload["top"], ["R1", "R5", "R6", "R9"])
        self.assertEqual(payload["bottom"], [])
        self.assertEqual(self.page._side_focus_token, self._token("R5"))
        # 左侧照旧选中同一位号所在的 BOM 行
        self.assertEqual(self.panel._selected_token(), self._token("R5"))

    def test_top_pick_does_not_light_bottom_same_value(self) -> None:
        """点顶面那颗：底面同值同封装的（C30 那行）不跟着染颜色。"""
        self._pick("C2")
        payload = self._last_payload()
        self.assertEqual(payload["top"], ["C2", "C11"])
        self.assertEqual(payload["bottom"], [])

    def test_bottom_pick_does_not_light_top_same_value(self) -> None:
        self._pick("C30")
        payload = self._last_payload()
        self.assertEqual(payload["top"], [])
        self.assertEqual(payload["bottom"], ["C30"])

    def test_cross_face_row_lights_only_the_clicked_face(self) -> None:
        """1kΩ 那一行 R7 在顶面、其余 4 颗在底面：拆成两面后各亮各的。"""
        self._pick("R7")
        self.assertEqual(
            self._last_payload(),
            {"top": ["R7"], "bottom": [], "side": ""},
        )
        self.calls.clear()
        self._pick("R62", 2)
        self.assertEqual(
            self._last_payload(),
            {"top": [], "bottom": ["R62", "R60", "R61", "R63"], "side": ""},
        )

    def test_other_package_is_not_same_type(self) -> None:
        self._pick("R8")  # 1kΩ 但是 0603，R7 那行是 0402
        self.assertEqual(
            self._last_payload(),
            {"top": ["R8"], "bottom": [], "side": ""},
        )

    def test_through_hole_ref_lights_both_sides(self) -> None:
        self._pick("J1")
        payload = self._last_payload()
        # 直插件同一位号正反面都是它自己，两面一起亮才对
        self.assertEqual(payload["top"], ["J1"])
        self.assertEqual(payload["bottom"], ["J1"])

    def test_pick_of_hidden_row_clears_filters_and_still_lights_group(self) -> None:
        self.panel.search.setText("10k")
        QTest.qWait(40)
        self.calls.clear()
        self._pick("C2")
        self.assertEqual(self.panel.search.text(), "")
        self.assertEqual(self._last_payload()["top"], ["C2", "C11"])

    # ---- 手贴 / 机贴：卡片跟着 3D 走 ----
    def test_recommend_pick_jumps_card_and_lights_group(self) -> None:
        self.panel.set_mode("recommend")
        QTest.qWait(160)
        self.calls.clear()
        self.assertNotEqual(self.panel.recommend_token(), self._token("R8"))
        self._pick("R8")
        self.assertEqual(self.panel.recommend_token(), self._token("R8"))
        self.assertEqual(self._last_payload()["top"], ["R8"])
        # 3D → 面板这一路不往回点立创那一行（会把刚点亮的分层配色冲掉）
        self.assertEqual(self.page._last_focus_js, "")
        self.assertFalse(self.page._syncFromBoard)

    def test_recommend_pick_of_other_layer_switches_category(self) -> None:
        self.panel.set_mode("recommend")
        QTest.qWait(160)
        self.calls.clear()
        self._pick("C30")
        self.assertEqual(self.panel._category, "bottom")
        self.assertEqual(self.panel.recommend_token(), self._token("C30"))
        # 底面点中的只亮底面这一面
        self.assertEqual(
            self._last_payload(),
            {"top": [], "bottom": ["C30"], "side": ""},
        )

    def test_machine_pick_jumps_card(self) -> None:
        self.page._machine = {"refs": ["R1", "R5", "R6", "R9", "R8"], "file": "cpl.csv"}
        self.page._refresh_panel()
        self.panel.set_mode("machine")
        QTest.qWait(160)
        self.calls.clear()
        target = "R8" if self.panel.recommend_token() != self._token("R8") else "R1"
        self._pick(target, 2)
        self.assertEqual(self.panel.recommend_token(), self._token(target))
        self.assertIn(target, self._last_payload()["top"])

    def test_welded_group_pick_shows_card_readonly(self) -> None:
        token = self._token("R1")
        self.page._welded.add(token)
        self.page._refresh_panel()
        self.panel.set_mode("recommend")
        QTest.qWait(160)
        self.calls.clear()
        self.assertNotEqual(self.panel.recommend_token(), token)
        self._pick("R5")
        self.assertEqual(self.panel.recommend_token(), token)
        self.assertTrue(self.panel._recommend_viewing_welded)

    # ---- 点空白：搜索页收回配色，手贴页常亮 ----
    def test_search_blank_click_clears_group_light(self) -> None:
        self._pick("R5")
        self.assertTrue(self.page._side_focus_token)
        self.calls.clear()
        self._pick("", 2)
        self.assertEqual(self.page._side_focus_token, "")
        self.assertEqual(
            side_payloads(self.calls)[-1],
            {"top": [], "bottom": [], "side": ""},
        )

    def test_recommend_blank_click_keeps_group_light(self) -> None:
        self.panel.set_mode("recommend")
        QTest.qWait(160)
        self.calls.clear()
        self._pick("R8")
        self.calls.clear()
        self._pick("", 2)
        # 手贴 / 机贴的当前组常亮：点空白不该收掉分色
        self.assertEqual(side_payloads(self.calls), [])
        self.assertEqual(self.page._side_focus_token, self._token("R8"))

    # ---- 轮询兜底那一路也要跟着走 ----
    def test_polling_pick_jumps_card_too(self) -> None:
        self.panel.set_mode("recommend")
        QTest.qWait(160)
        self.calls.clear()
        self.page._last_pick_ref = ""
        self.page._picked_t = 0
        self.page._consume_pick({"ref": "R8", "t": 5})
        QTest.qWait(60)
        self.assertEqual(self.panel.recommend_token(), self._token("R8"))
        self.assertEqual(self._last_payload()["top"], ["R8"])

    # ---- 悬停 / 点选之后要把这一组补回来 ----
    def test_group_light_remembers_its_payload(self) -> None:
        self._pick("C2")
        script = next(s for s in self.calls if "__stocklocSidePayload" in s)
        self.assertIn("window.__stocklocSidePayload = payload", script)
        self.assertIn("window.__stocklocSideApply = apply", script)

    def test_group_light_restores_after_hover(self) -> None:
        """立创悬停 / 移开都会自己调 setModelChecked：我们那组颜色要补回来。"""
        self._pick("C30")
        script = next(s for s in self.calls if "__stocklocSidePayload" in s)
        self.assertIn('"/engine/model/hover"', script)
        self.assertIn('"/engine/model/hoverCancel"', script)
        # 补的时候用的还是刚才那份 payload（底面那组），不是空的
        self.assertIn("apply({ top: top, bottom: bottom", script)
        self.assertIn("__stocklocSideWatch", script)

    def test_clearing_forgets_the_payload(self) -> None:
        """点空白清掉以后，悬停不该把旧颜色又画回来。"""
        self._pick("C2")
        self.calls.clear()
        self._pick("", 2)
        clear_script = next(s for s in self.calls if "__stocklocSidePayload" in s)
        self.assertIn('"top": [], "bottom": [], "side": ""', clear_script)


if __name__ == "__main__":
    unittest.main()

