"""设置页：账号 / 存储库 / AI / 手机访问 / 打印 / 在线更新 几个分区。

只验证「页面自己算出来的东西」：账号状态、库标识规整、自动检查开关的读写、
以及退出登录的确认分支；真正的联网动作（同步、读远端库列表）不在这里跑。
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

from PySide6.QtWidgets import QApplication

from stockloc import update
from stockloc.ai_client import AISettings
from stockloc.dav import config as dav_config
from stockloc.dav.config import DAV_BASE, DavSettings, save_settings
from stockloc.store import Store
from stockloc.ui.settings_page import SettingsPage

_app = QApplication.instance() or QApplication([])


class SettingsPageBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.dir = Path(self.tmp.name)
        self.store = Store(self.dir / "stock.db")
        self.settings_file = self.dir / "dav-settings.ini"
        self._dav = mock.patch.object(
            dav_config,
            "_settings",
            lambda: self._qsettings(self.settings_file),
        )
        self._dav.start()
        self.update_file = self.dir / "update-settings.ini"
        self._update = mock.patch.object(
            update, "_settings", lambda: self._qsettings(self.update_file)
        )
        self._update.start()
        self._ai = mock.patch(
            "stockloc.ui.settings_page.load_ai_settings",
            return_value=AISettings(
                enabled=True,
                base_url="https://api.example.com/v1",
                model="vl-model",
                api_key="sk-test",
                thinking="low",
            ),
        )
        self._ai.start()
        self._mobile = mock.patch(
            "stockloc.ui.mobile_dialog.mobile_service",
            side_effect=RuntimeError("测试不启服务"),
        )
        self._mobile.start()

    def tearDown(self):
        self._ai.stop()
        self._mobile.stop()
        self._update.stop()
        self._dav.stop()
        self.store.conn.close()
        self.tmp.cleanup()

    def _qsettings(self, path: Path):
        from PySide6.QtCore import QSettings

        return QSettings(str(path), QSettings.IniFormat)

    def page(self, settings: DavSettings | None = None) -> SettingsPage:
        widget = SettingsPage(self.store)
        if settings is not None:
            widget.set_dav_settings(settings)
        self.addCleanup(widget.deleteLater)
        return widget


class AccountSectionTest(SettingsPageBase):
    def test_local_mode_shows_local_and_disables_logout(self):
        page = self.page(
            DavSettings(
                enabled=False,
                base_url=DAV_BASE,
                library="default",
                local_only=True,
            )
        )
        self.assertEqual(page.account_state.text(), "本机模式（未同步）")
        self.assertFalse(page.logout_btn.isEnabled())
        self.assertFalse(page.sync_btn.isEnabled())
        self.assertEqual(page.login_btn.text(), "登录并同步…")

    def test_logged_in_shows_server_account_and_library(self):
        settings = DavSettings(
            enabled=True,
            base_url=DAV_BASE,
            username="me@example.com",
            password="secret",
            library="home",
            remember=True,
        )
        page = self.page(settings)
        self.assertEqual(page.account_state.text(), "已登录")
        self.assertTrue(page.logout_btn.isEnabled())
        self.assertTrue(page.sync_btn.isEnabled())
        self.assertIn("切换账号", page.login_btn.text())
        self.assertIn("home", page.library_note.text())
        # 账号、密码状态、服务器都在详情里，不静默隐藏
        labels = [
            child.text()
            for child in page.account_detail.parentWidget().findChildren(type(page.account_state))
        ]
        self.assertTrue(any("me@example.com" == text for text in labels))
        self.assertTrue(any("系统凭据加密" in text for text in labels))


class LibrarySectionTest(SettingsPageBase):
    def settings(self, library: str = "home") -> DavSettings:
        return DavSettings(
            enabled=True,
            base_url=DAV_BASE,
            username="me@example.com",
            password="secret",
            library=library,
            remember=True,
        )

    def test_switching_library_saves_and_signals_account_change(self):
        save_settings(self.settings("home"))
        page = self.page(self.settings("home"))
        emitted: list = []
        page.accountChanged.connect(emitted.append)
        page.library_edit.setCurrentText("work")
        with mock.patch.object(page, "_confirm", return_value=True):
            page._apply_library()
        self.assertEqual(len(emitted), 1)
        self.assertEqual(emitted[0].library, "work")
        self.assertEqual(page.dav_settings.library, "work")
        self.assertEqual(dav_config.load_settings().library, "work")
        self.assertIn("work", page.library_note.text())
        # 账号、密码原样带过去，切库不等于退出登录
        self.assertEqual(page.dav_settings.username, "me@example.com")
        self.assertEqual(page.dav_settings.password, "secret")

    def test_switching_library_is_cancelled_without_confirmation(self):
        save_settings(self.settings("home"))
        page = self.page(self.settings("home"))
        emitted: list = []
        page.accountChanged.connect(emitted.append)
        page.library_edit.setCurrentText("work")
        with mock.patch.object(page, "_confirm", return_value=False):
            page._apply_library()
        self.assertEqual(emitted, [])
        self.assertEqual(dav_config.load_settings().library, "home")
        self.assertEqual(page.dav_settings.library, "home")

    def test_uppercase_library_is_normalized_before_applying(self):
        save_settings(self.settings("home"))
        page = self.page(self.settings("home"))
        page.library_edit.setCurrentText("Work")
        with mock.patch.object(page, "_confirm") as confirm:
            page._apply_library()
        confirm.assert_not_called()  # 先提示规整结果，再让用户点一次
        self.assertIn("work", page.library_note.text())
        self.assertEqual(page.dav_settings.library, "home")

    def test_same_library_does_not_write(self):
        save_settings(self.settings("home"))
        page = self.page(self.settings("home"))
        page.library_edit.setCurrentText("home")
        with mock.patch.object(page, "_confirm") as confirm:
            page._apply_library()
        confirm.assert_not_called()
        self.assertIn("没有变化", page.library_note.text())

    def test_local_mode_cannot_switch_library(self):
        page = self.page(DavSettings(enabled=False, local_only=True, library="default"))
        self.assertFalse(page.library_apply_btn.isEnabled())
        self.assertFalse(page.library_list_btn.isEnabled())
        self.assertIn("本机模式", page.library_note.text())

    def test_remote_library_list_populates_combo(self):
        page = self.page(self.settings("home"))
        page._on_libraries(["home", "work"])
        self.assertEqual(page.library_edit.count(), 2)
        self.assertEqual(page.library_edit.itemText(1), "work")
        self.assertEqual(page.library_edit.currentText(), "home")
        self.assertIn("home、work", page.library_note.text())

    def test_empty_remote_library_list_explains_new_library(self):
        page = self.page(self.settings("home"))
        page._on_libraries([])
        self.assertIn("还没有库目录", page.library_note.text())

    def test_remote_library_failure_is_a_hint_not_a_crash(self):
        page = self.page(self.settings("home"))
        page._on_libraries_failed("401 Unauthorized")
        self.assertIn("读不到远端库列表", page.library_note.text())
        self.assertIn("401", page.library_note.text())


class AiSectionTest(SettingsPageBase):
    def test_shows_configured_model_and_thinking(self):
        page = self.page()
        self.assertEqual(page.ai_state.text(), "已配置")
        self.assertEqual(page.ai_thinking.currentData(), "low")
        labels = [
            child.text()
            for child in page.ai_detail.parentWidget().findChildren(type(page.ai_state))
        ]
        self.assertTrue(any("vl-model" == text for text in labels))
        self.assertTrue(any("系统凭据加密" in text for text in labels))

    def test_changing_thinking_is_persisted(self):
        page = self.page()
        with mock.patch("stockloc.ui.settings_page.QSettings") as fake:
            page.ai_thinking.setCurrentIndex(page.ai_thinking.findData("high"))
            fake.return_value.setValue.assert_called_with("thinking", "high")


class UpdateSectionTest(SettingsPageBase):
    def test_auto_check_toggle_round_trips(self):
        page = self.page()
        self.assertTrue(page.auto_check.isChecked())
        page.auto_check.setChecked(False)
        self.assertFalse(update.auto_check_enabled())
        self.assertIn("关闭", page._update_hint)
        page.auto_check.setChecked(True)
        self.assertTrue(update.auto_check_enabled())

    def test_auto_check_checkbox_reflects_saved_value(self):
        update.save_auto_check(False)
        page = self.page()
        self.assertFalse(page.auto_check.isChecked())

    def test_update_card_shows_version_and_repo(self):
        page = self.page()
        self.assertIn(update.current_version(), page.update_state.text())
        labels = [
            child.text()
            for child in page.update_detail.parentWidget().findChildren(type(page.update_state))
        ]
        self.assertTrue(any(update.load_repo() in text for text in labels))


class LogoutTest(SettingsPageBase):
    def test_login_button_requests_login_without_touching_credentials(self):
        """「登录并同步…」走登录窗，不能顺手把已经存好的密码清掉。"""
        save_settings(
            DavSettings(
                enabled=True,
                base_url=DAV_BASE,
                username="me",
                password="secret",
                library="home",
                remember=True,
            )
        )
        page = self.page(dav_config.load_settings())
        requested: list[bool] = []
        relogin: list[bool] = []
        page.loginRequested.connect(lambda: requested.append(True))
        page.reloginRequested.connect(lambda: relogin.append(True))
        page._open_login()
        self.assertEqual(requested, [True])
        self.assertEqual(relogin, [])
        self.assertTrue(dav_config.load_settings().remember)

    def test_cancel_keeps_credentials(self):
        save_settings(
            DavSettings(
                enabled=True,
                base_url=DAV_BASE,
                username="me",
                password="secret",
                library="home",
                remember=True,
            )
        )
        page = self.page(dav_config.load_settings())
        with mock.patch.object(page, "_confirm", return_value=False):
            self.assertFalse(page.logout())
        self.assertTrue(dav_config.load_settings().remember)

    def test_confirm_only_returns_true_and_leaves_work_to_main_window(self):
        page = self.page()
        with mock.patch.object(page, "_confirm", return_value=True):
            self.assertTrue(page.logout())
        # 页面自己不清凭据：主窗口 _logout 才是唯一的清除点
        self.assertIsNotNone(dav_config.load_settings())


if __name__ == "__main__":
    unittest.main()
