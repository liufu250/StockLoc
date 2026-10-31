"""焊接页「元件位置」列的列宽交接：宽度计划与注入脚本的关键约定。"""

import unittest

from stockloc.ui.weld_page import (
    COL_WIDTH_DEFAULT,
    COL_WIDTH_MAX,
    COL_WIDTH_MIN,
    INJECT_JS,
    clamp_col_width,
    col_width_plan,
)

# 立创 PBC1 离线 HTML 原生的 8 列宽度（<col width> 实际值）
NATIVE = [110, 135, 155, 105, 120, 120, 125, 90]


class ClampColWidthTest(unittest.TestCase):
    def test_default_for_junk(self):
        self.assertEqual(clamp_col_width(None), COL_WIDTH_DEFAULT)
        self.assertEqual(clamp_col_width(""), COL_WIDTH_DEFAULT)
        self.assertEqual(clamp_col_width("abc"), COL_WIDTH_DEFAULT)

    def test_keeps_reasonable_value(self):
        self.assertEqual(clamp_col_width(300), 300)
        self.assertEqual(clamp_col_width("300"), 300)
        self.assertEqual(clamp_col_width(300.6), 301)

    def test_clamps_to_range(self):
        self.assertEqual(clamp_col_width(50), COL_WIDTH_MIN)
        self.assertEqual(clamp_col_width(5000), COL_WIDTH_MAX)


class ColWidthPlanTest(unittest.TestCase):
    def test_one_more_column_than_native(self):
        plan = col_width_plan(NATIVE, 260)
        self.assertEqual(len(plan), len(NATIVE) + 1)

    def test_our_column_follows_hidden_weld_column(self):
        plan = col_width_plan(NATIVE, 260)
        self.assertEqual(plan[0], 0)      # 被藏起来的原生「已焊接」列
        self.assertEqual(plan[1], 260)    # 「元件位置」
        self.assertEqual(plan[2:], NATIVE[1:])

    def test_wide_weld_column_comes_first(self):
        # 另一种导出：勾选列不在第 0 位
        native = [100, 200, 300]
        plan = col_width_plan(native, 260, weld_index=1)
        self.assertEqual(plan, [100, 0, 260, 300])

    def test_every_width_is_explicit_px_int(self):
        plan = col_width_plan(NATIVE, "300")
        self.assertTrue(all(isinstance(w, int) for w in plan))
        self.assertEqual(plan[1], 300)

    def test_sum_is_table_width(self):
        # 固定布局下表格宽度就是列宽之和：表头和表体用同一份计划才不会错位
        plan = col_width_plan(NATIVE, 260)
        self.assertEqual(sum(plan), 260 + sum(NATIVE[1:]))
        self.assertEqual(sum(plan), 1110)

    def test_empty_native_still_returns_our_column(self):
        self.assertEqual(col_width_plan([], 260), [260])


class InjectScriptContractTest(unittest.TestCase):
    """注入脚本里几个不能丢的东西（改了这里就得同时改 Python 侧）。"""

    def test_placeholders_present(self):
        self.assertIn("__ENTRIES__", INJECT_JS)
        self.assertIn("__COLW__", INJECT_JS)

    def test_column_takeover_and_fallback_kept(self):
        self.assertIn("col.stockloc-col", INJECT_JS)     # 自己写 <col>
        self.assertIn("MutationObserver", INJECT_JS)     # 立创改了就抢回来
        self.assertIn("stockloc-inline", INJECT_JS)      # 抢不过时降级
        self.assertIn('return doc.__stocklocInline ? "inline" : true;', INJECT_JS)


class HoverTooltipContractTest(unittest.TestCase):
    """悬停提示只能有一个：挂了缩略图的元素不许再挂原生 title。"""

    def test_thumb_items_have_no_native_title(self):
        # 挂了缩略图的条目不许再挂原生 title；候选条目只剩「降级路径」那一处
        # （那条路径没有缩略图），所以计数必须是 1。
        self.assertEqual(INJECT_JS.count("sugLink.title"), 1)
        self.assertNotIn('cell.title = "没有匹配到本机库位；下面是相近库存', INJECT_JS)
        self.assertNotIn('td.title = ""', INJECT_JS)

    def test_tooltip_lifecycle_hooks_present(self):
        self.assertIn("function clearTitle(", INJECT_JS)       # 连祖先 title 一起删
        self.assertIn("function thumbHideInside(", INJECT_JS)  # 格子重画前先收起
        self.assertIn("function captionText(", INJECT_JS)      # 说明里的长 URL 截断
        self.assertIn('view.addEventListener("scroll", hide, true)', INJECT_JS)

    def test_no_undefined_thumb_helper(self):
        # thumbFor 从来没定义过，匹配行会整段抛 ReferenceError
        self.assertNotIn("thumbFor(", INJECT_JS)


if __name__ == "__main__":
    unittest.main()
