"""顶栏导航分组：库存 / 待入库·购买 / 焊接 三组悬停下拉。

顶栏胶囊从「十个页面平铺」收成三组 + 备料 + 设置：分组本身不对应页面，
鼠标停上去弹下拉、点下面那一项切页。这里只测结构、切页和状态同步（离屏，
不真弹窗给用户看），下拉的视觉在 ``tools/_check_nav_groups.py`` 里出图。
"""

from __future__ import annotations

try:  # 无头 + 禁弹窗（tests/support.py）
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QEvent, QPointF
from PySide6.QtGui import QEnterEvent
from PySide6.QtWidgets import QApplication

from stockloc import control
from stockloc.main_window import WELD_TAB

_app = QApplication.instance() or QApplication([])

# 需求里的分类：分组标题 → 组内页面
EXPECTED_GROUPS = {
    "库存": ["库存查询", "库位图", "变动记录"],
    "待入库 / 购买": ["待入库", "待购买", "购买订单入库"],
    "焊接": ["立创在线", "焊接"],
}


def titles(group) -> list[str]:
    return [item.title_text for item in group.card.items]


def checked_titles(group) -> list[str]:
    return [item.title_text for item in group.card.items if item.is_checked()]


class NavGroupsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        from stockloc.store import Store

        self.store = Store(Path(self.tmp.name) / "nav.db")

    def _window(self):
        from stockloc.main_window import MainWindow

        with mock.patch.object(control, "weld_enabled", return_value=True):
            win = MainWindow(self.store)

        def cleanup() -> None:
            for group in win.nav_groups:
                group.hide_menu()
            win.close()

        self.addCleanup(cleanup)
        return win

    # ---------------- 结构 ----------------
    def test_groups_hold_the_requested_pages(self) -> None:
        win = self._window()
        got = {group.text().removesuffix(" ▾"): titles(group) for group in win.nav_groups}
        self.assertEqual(got, EXPECTED_GROUPS)
        # 组内页面顺序：下拉里从上到下就是这些（库存在最前，购买订单入库在最后）
        self.assertEqual(
            [group.text() for group in win.nav_groups],
            ["库存 ▾", "待入库 / 购买 ▾", "焊接 ▾"],
        )

    def test_restart_button_sits_left_of_tour(self) -> None:
        """顶栏右侧「重启」在「教程」左边，位置固定好找。"""
        win = self._window()
        self.assertEqual(win.restart_btn.text(), "重启")
        self.assertEqual(win.tour_btn.text(), "教程")
        right = win._titlebar.right_widgets
        self.assertLess(right.index(win.restart_btn), right.index(win.tour_btn))

    def test_bom_and_settings_stay_on_the_bar(self) -> None:
        win = self._window()
        self.assertEqual(
            [button.text() for button in win.nav_buttons.values()],
            ["首页", "备料", "设置"],
        )
        # 页签本身：首页 + 十个功能页，导航收成六颗胶囊
        self.assertEqual(win.tabs.count(), 11)
        self.assertEqual(
            win.tabs.tabText(win.tabs.indexOf(win.stock_in)), "购买订单入库"
        )
        self.assertEqual(win.tabs.tabText(win.tabs.indexOf(win.bom)), "备料")

    def test_bar_order_puts_home_first(self) -> None:
        """顶栏从左到右：首页 / 库存 ▾ / 备料 / 待入库·购买 ▾ / 焊接 ▾ / 设置。"""
        win = self._window()
        layout = win._titlebar.nav_layout
        left_to_right = []
        for index in range(layout.count()):
            widget = layout.itemAt(index).widget()
            if widget is not None:
                left_to_right.append(widget.text().removesuffix(" ▾"))
        self.assertEqual(
            left_to_right,
            ["首页", "库存", "备料", "待入库 / 购买", "焊接", "设置"],
        )

    def test_dropdown_is_a_big_card_with_hints(self) -> None:
        """下拉是「白卡 + 两行字」：一行放得下页面名和说明，行高也够点。"""
        win = self._window()
        for group in win.nav_groups:
            group.card.adjustSize()
            self.assertGreaterEqual(group.card.width(), 290)  # 原来那个小菜单只有 154
            self.assertGreaterEqual(group.card.height(), 40 * len(group.card.items))
            for item in group.card.items:
                self.assertTrue(item.hint.text(), f"{item.title_text} 缺说明")
                self.assertGreaterEqual(item.sizeHint().height(), 40)

    # ---------------- 切页 ----------------
    def test_menu_item_switches_page_and_marks_current(self) -> None:
        win = self._window()
        stock = win.nav_groups[0]
        items = stock.card.items

        items[1].clicked.emit()  # 库位图
        self.assertIs(win.tabs.currentWidget(), win.map)
        self.assertTrue(stock.isChecked())
        self.assertEqual(checked_titles(stock), ["库位图"])
        self.assertFalse(stock.card.isVisible())  # 点完就收起

        items[2].clicked.emit()  # 变动记录
        self.assertIs(win.tabs.currentWidget(), win.stock_log)
        self.assertEqual(checked_titles(stock), ["变动记录"])

        # 换到不属于这一组的页面：分组不再高亮，单页胶囊接管
        win.tabs.setCurrentWidget(win.bom)
        self.assertEqual([g.text() for g in win.nav_groups if g.isChecked()], [])
        self.assertTrue(win.nav_buttons[win.bom].isChecked())
        self.assertEqual(checked_titles(stock), [])

    def test_only_one_nav_capsule_is_highlighted(self) -> None:
        win = self._window()
        for page in (win.inventory, win.bom, win.stock_in, win.settings_page, win.online):
            win.tabs.setCurrentWidget(page)
            checked = [g.text() for g in win.nav_groups if g.isChecked()]
            checked += [b.text() for b in win.nav_buttons.values() if b.isChecked()]
            self.assertEqual(
                len(checked),
                1,
                f"{win.tabs.tabText(win.tabs.indexOf(page))} → {checked}",
            )

    # ---------------- 悬停 ----------------
    def test_hover_opens_menu_leaving_closes_it(self) -> None:
        win = self._window()
        group = win.nav_groups[1]
        enter = QEnterEvent(QPointF(6, 6), QPointF(6, 6), QPointF(60, 60))
        # 离屏窗口永远不是「前台窗口」，悬停弹窗这一步单独放开（真实场景见 _may_open）
        with mock.patch.object(type(group), "_may_open", return_value=True):
            group.enterEvent(enter)
        self.assertTrue(group._open_timer.isActive())  # 悬停计时到点才弹，扫过不闪

        group.popup_menu()
        self.assertTrue(group.card.isVisible())
        group.leaveEvent(QEvent(QEvent.Type.Leave))
        self.assertFalse(group._open_timer.isActive())
        self.assertTrue(group._close_timer.isActive())
        group.hide_menu()
        self.assertFalse(group.card.isVisible())

    def test_reopen_is_held_back_right_after_closing(self) -> None:
        """刚收起就把悬停延时往后推：窗口重新激活补发的 enter 不能又把它弹开。"""
        win = self._window()
        group = win.nav_groups[0]
        group.popup_menu()
        group.hide_menu()  # 收起 → 记下时刻
        self.assertGreaterEqual(group._reopen_wait(), group.OPEN_DELAY + 250)
        group._closed_at = 0.0  # 隔久了就按正常延时
        self.assertEqual(group._reopen_wait(), group.OPEN_DELAY)

    def test_hover_does_not_pop_in_background(self) -> None:
        """窗口在后台时鼠标扫过不能弹：下拉是独立弹窗，会把别的程序顶掉。"""
        win = self._window()
        group = win.nav_groups[0]
        self.assertFalse(win.isActiveWindow())  # 离屏/后台窗口
        group.enterEvent(QEnterEvent(QPointF(6, 6), QPointF(6, 6), QPointF(60, 60)))
        self.assertFalse(group._open_timer.isActive())

    def test_opening_one_group_closes_the_other(self) -> None:
        win = self._window()
        first, second = win.nav_groups[0], win.nav_groups[1]
        first.popup_menu()
        self.assertTrue(first.card.isVisible())
        second.popup_menu()
        self.assertFalse(first.card.isVisible())
        self.assertTrue(second.card.isVisible())
        second.hide_menu()

    # ---------------- 焊接开关 ----------------
    def test_weld_off_greys_the_menu_item_and_puts_it_back(self) -> None:
        win = self._window()
        item = win.nav_items[win.weld]
        self.assertTrue(item.isEnabled())

        with mock.patch.object(control, "weld_enabled", return_value=False), mock.patch.object(
            control, "weld_message", return_value="本周维护，焊接辅助暂停。"
        ):
            win._apply_control()
        self.assertEqual(win.tabs.indexOf(win.weld), -1)
        self.assertFalse(item.isEnabled())
        self.assertIn("焊接", item.toolTip())
        self.assertIs(item.title.property("dim"), True)  # 整行变灰
        # 「立创在线」还在组里，照常能用
        self.assertTrue(win.nav_items[win.online].isEnabled())

        with mock.patch.object(control, "weld_enabled", return_value=True):
            win._apply_control()
        self.assertEqual(win.tabs.indexOf(win.weld), WELD_TAB)
        self.assertTrue(item.isEnabled())
        self.assertIs(item.title.property("dim"), False)


if __name__ == "__main__":
    unittest.main()
