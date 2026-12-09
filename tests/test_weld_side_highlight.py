"""3D 分层高亮：顶层染蓝、底层染橙，ID 必须是立创引擎认识的 T-/B- 前缀。

这些断言不碰 3D 画面（README 规定 3D 视觉检查要人工看），只验证注入的 JS：
- 位号 → UniqueID 的拼法（T-default-1 / B-default-1，和 loadComponent 一致）
- 顶层、底层用两种不同颜色，同层只有一个颜色
- 清空 / 换分类时把旧 ID 关掉，不会残留
"""

from __future__ import annotations

try:  # 无头 + 禁弹窗
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from PySide6.QtWidgets import QApplication

from stockloc.store import Store
from stockloc.ui.weld_page import SIDE_PREVIEW_FN, WeldPage, side_preview_js
from stockloc.weld import WeldRow

_app = QApplication.instance() or QApplication([])

ROOT = Path(__file__).resolve().parent.parent
EXPORT = ROOT / "data" / "exports" / "乐享100V2.html"
FIXTURE = ROOT / ".tmp_test" / "side_preview"
CHECKER = ROOT / "tools" / "_check_side_preview.js"


def build_fixture() -> Path:
    """把导出 HTML 里的 window.files 抽出来，连同 JS 函数体一起写进 FIXTURE。

    node 里没有 window.files，只能先把真实数据落盘，再让 node 读到。
    """
    import io
    import sys

    sys.path.insert(0, str(ROOT / "tools"))
    from _dump_side_preview_fixture import load_files  # noqa: WPS433

    with io.open(EXPORT, "r", encoding="utf-8", errors="replace") as f:
        files = load_files(f.read())
    data = json.loads(json.loads(files["bom_merge"])["data"])
    group = data["designator_info"][0]
    top = [x["des"] for x in (group.get("top") or [])]
    bottom = [x["des"] for x in (group.get("bottom") or [])]
    FIXTURE.mkdir(parents=True, exist_ok=True)
    (FIXTURE / "files.json").write_text(json.dumps(files), encoding="utf-8")
    (FIXTURE / "refs.json").write_text(
        json.dumps({"top": top, "bottom": bottom}), encoding="utf-8"
    )
    (FIXTURE / "preview.js").write_text(SIDE_PREVIEW_FN, encoding="utf-8")
    return FIXTURE


def payload_of(js: str) -> object:
    """从 side_preview_js 生成的脚本里取出 __PAYLOAD__ 段。"""
    marker = "})("
    index = js.rfind(marker)
    tail = js[index + len(marker) :]
    end = tail.rfind(")")
    return json.loads(tail[:end])


class SidePreviewScriptTest(unittest.TestCase):
    def test_top_and_bottom_get_different_colors(self) -> None:
        js = side_preview_js(["U8", "C41"], ["C17", "R1"])
        self.assertEqual(
            payload_of(js),
            {"top": ["U8", "C41"], "bottom": ["C17", "R1"], "side": ""},
        )
        # 旧版拼的 top-/bottom- 前缀在引擎里根本不存在
        self.assertNotIn('"top-"', js)
        self.assertNotIn('"bottom-"', js)
        self.assertIn('"T-"', js)
        self.assertIn('"B-"', js)
        self.assertIn("setModelChecked", js)
        self.assertIn("__stocklocSideIds", js)

    def test_side_flips_camera(self) -> None:
        """点顶面/底面时顺带把 3D 转到那一面（和立创自己的切换同一路）。"""
        top_js = side_preview_js(["R1"], [], "top")
        self.assertEqual(payload_of(top_js)["side"], "top")
        self.assertIn("/engine/camera/setDirect", top_js)
        bottom_js = side_preview_js([], ["R10"], "bottom")
        self.assertEqual(payload_of(bottom_js)["side"], "bottom")
        # 正反面都有的一组不替用户转视角
        self.assertEqual(payload_of(side_preview_js(["J1"], ["J2"]))["side"], "")

    def test_flat_refs_payload_still_supported(self) -> None:
        # 老写法：只给一串位号时，脚本照样能跑（两层都查）
        js = side_preview_js(["R1"])
        self.assertEqual(
            payload_of(js), {"top": ["R1"], "bottom": [], "side": ""}
        )
        self.assertIn("typeof payload.length", js)

    @unittest.skipUnless(EXPORT.is_file(), "没有导出 HTML，跳过真实 ID 校验")
    def test_real_export_ids_and_colors(self) -> None:
        """跑真实导出的 window.files：ID 必须是 T-/B- 前缀，两层颜色不同。"""
        self.assertTrue(CHECKER.is_file())
        fixture = build_fixture()
        try:
            done = subprocess.run(
                ["node", str(CHECKER), str(fixture)],
                cwd=str(ROOT),
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=180,
            )
        except FileNotFoundError:
            self.skipTest("没有 node，跳过真实 ID 校验")
        self.assertEqual(
            done.returncode, 0, (done.stdout or "") + (done.stderr or "")
        )
        self.assertIn("ALL OK", done.stdout or "")


class SidePreviewPageTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "side.db")
        box = self.store.add_box("盒", 1, 2, "", 1)
        self.store.set_slot(box, 0, 0, "100nF", 5, spec="0603")
        self.page = WeldPage(self.store)
        self.page.resize(1200, 780)
        self.page._rows = [
            WeldRow(top_refs=["R1"], value="13K", footprint="0603"),
            WeldRow(bottom_refs=["R10"], value="4K7", footprint="0603"),
            WeldRow(top_refs=["J1"], bottom_refs=["J2"], value="排针",
                    footprint="HDR-2.54-4P"),
        ]
        self.page._index_loaded = False
        self.page._match_rows()
        self.page._refresh_panel()
        self.calls: list[str] = []
        self.page._run_js = lambda js, cb=None: self.calls.append(js)

    def tearDown(self) -> None:
        self.page.close()
        self.page.deleteLater()
        _app.processEvents()
        self.store.conn.close()
        self.tmp.cleanup()

    def test_hover_side_sends_only_that_layer(self) -> None:
        self.page._preview_side_3d({"top": ("R1",), "bottom": ()})
        self.assertEqual(len(self.calls), 1)
        payload = payload_of(self.calls[-1])
        self.assertEqual(payload, {"top": ["R1"], "bottom": [], "side": ""})

        self.calls.clear()
        self.page._preview_side_3d({"top": (), "bottom": ("R10",)})
        payload = payload_of(self.calls[-1])
        self.assertEqual(payload, {"top": [], "bottom": ["R10"], "side": ""})

    def test_both_sides_go_in_one_script(self) -> None:
        # 一组正反面都有：两次查询一起注入，3D 里蓝橙分开
        self.calls.clear()
        self.page._preview_side_3d({"top": ("J1",), "bottom": ("J2",)})
        self.assertEqual(len(self.calls), 1)
        payload = payload_of(self.calls[-1])
        self.assertEqual(payload, {"top": ["J1"], "bottom": ["J2"], "side": ""})

    def test_empty_payload_clears(self) -> None:
        self.calls.clear()
        self.page._preview_side_3d({"top": (), "bottom": ()})
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(
            payload_of(self.calls[-1]),
            {"top": [], "bottom": [], "side": ""},
        )

    def test_mixed_group_colors_both_layers(self) -> None:
        """点一组正反面都有的：顶层、底层各给各的颜色，一次注入。"""
        self.calls.clear()
        self.page._web = object()
        token = WeldPage._row_token(
            next(r for r in self.page._rows if r.top_refs == ["J1"])
        )
        self.page._focus_group_side(token)
        self.assertEqual(len(self.calls), 1)
        payload = payload_of(self.calls[-1])
        self.assertEqual(payload, {"top": ["J1"], "bottom": ["J2"], "side": ""})

    def test_single_layer_group_adds_no_extra_script(self) -> None:
        """单面组：立创自己的青色够用，不多跑一次 JS。"""
        self.calls.clear()
        self.page._web = object()
        token = WeldPage._row_token(
            next(r for r in self.page._rows if r.top_refs == ["R1"])
        )
        self.page._focus_group_side(token)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.page._side_focus_token, "")

    def test_side_highlight_cleared_when_switching_to_flat_group(self) -> None:
        """先点正反面都有的组，再点单面组：旧的分色要收回。"""
        self.calls.clear()
        self.page._web = object()
        mixed = WeldPage._row_token(
            next(r for r in self.page._rows if r.top_refs == ["J1"])
        )
        single = WeldPage._row_token(
            next(r for r in self.page._rows if r.top_refs == ["R1"])
        )
        self.page._focus_group_side(mixed)
        self.calls.clear()
        self.page._focus_group_side(single)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(
            payload_of(self.calls[-1]),
            {"top": [], "bottom": [], "side": ""},
        )
        self.assertEqual(self.page._side_focus_token, "")

    def test_flat_tuple_still_works(self) -> None:
        # 老调用方（工具脚本）传一串位号
        self.calls.clear()
        self.page._preview_side_3d(("R1", "R10"))
        self.assertEqual(len(self.calls), 1)


class LayerIndexTest(unittest.TestCase):
    """INDEX_JS 抽出来的逻辑：按 designator_info 拼真实 UniqueID。"""

    def test_ids_follow_load_component_rule(self) -> None:
        js = side_preview_js([], [])
        # 引擎 modelIndex 的键是 [层名, set 名, 序号]，序号从 1 开始；
        # 实机（WebView2）认 top-/bottom-，历史版本认 T-/B-，两套都要发
        self.assertIn('layer + "-" + setName + "-" + index', js)
        self.assertIn('(layer === "top" ? "T-" : "B-")', js)
        self.assertIn('"top"', js)
        self.assertIn('"bottom"', js)

    def test_top_and_bottom_ids_are_both_sent(self) -> None:
        """每个位号都同时有 top-/T- 两套 ID：引擎是哪种拼法都能亮。"""
        js = side_preview_js(["U8"], [])
        self.assertIn('addIds(index.top', js)
        self.assertIn('addIds(index.bottom', js)
        # 层不再靠 ID 首字母判断，按注入时的层统计
        self.assertNotIn('charAt(0) === "T"', js)
        self.assertIn('nextColor[uid].layer === "top"', js)


if __name__ == "__main__":
    unittest.main()
