try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from stockloc.ui.online_page import (
    POPUP_GUARD_JS,
    OnlinePage,
    _html_download,
    _is_login_url,
    _login_finished,
    _safe_download_path,
)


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


class LoginPopupUrlTests(unittest.TestCase):
    def test_login_pages(self) -> None:
        for url in (
            "https://pro.lceda.cn/login?from=editor",
            "https://pro.lceda.cn/login/",
            "https://pro.lceda.cn/register?from=editor",
            "https://passport.jlc.com/login?appId=JLC_EDA_PRO&redirectUrl=x&backCode=1",
            "https://passport.jlc.com/window/login?appId=JLC_EDA_PRO",
            "https://passport.jlc.com/register",
        ):
            with self.subTest(url=url):
                self.assertTrue(_is_login_url(url))

    def test_not_login_pages(self) -> None:
        for url in (
            "https://pro.lceda.cn/editor",
            "https://pro.lceda.cn/login-help",
            "https://passport.jlc.com/help",
            "https://item.szlcsc.com/123.html",
            "https://evil.example/login",
            "",
        ):
            with self.subTest(url=url):
                self.assertFalse(_is_login_url(url))

    def test_login_finished_when_back_on_lceda(self) -> None:
        start = "https://pro.lceda.cn/login?from=editor"
        for url in (
            "https://pro.lceda.cn/editor",
            "https://pro.lceda.cn/editor#id=abc",
            "https://pro.lceda.cn/account/user",
            "https://www.lceda.cn/",
        ):
            with self.subTest(url=url):
                self.assertTrue(_login_finished(start, url))

    def test_login_not_finished_on_auth_page(self) -> None:
        start = "https://pro.lceda.cn/login?from=editor"
        for url in (
            "https://pro.lceda.cn/login?from=editor",
            "https://passport.jlc.com/window/login",
            "https://passport.jlc.com/register",
            "https://item.szlcsc.com/123.html",
            "",
        ):
            with self.subTest(url=url):
                self.assertFalse(_login_finished(start, url))
        self.assertFalse(
            _login_finished("https://pro.lceda.cn/editor", "https://pro.lceda.cn/editor")
        )

    def test_popup_guard_closes_on_site_message(self) -> None:
        self.assertIn("JLC_CAS_CLOSE_WINDOW_LOGIN", POPUP_GUARD_JS)
        self.assertIn("window.close()", POPUP_GUARD_JS)


class PopupStateTests(unittest.TestCase):
    class _Page:
        _on_popup_nav = OnlinePage._on_popup_nav
        _on_webengine_popup_url = OnlinePage._on_webengine_popup_url

        def __init__(self):
            self.status = SimpleNamespace(setText=lambda _text: None)

        @staticmethod
        def _close_popup(popup):
            popup.closed = True

    def test_webview2_login_navigation_closes(self) -> None:
        page = self._Page()
        popup = SimpleNamespace(
            closed=False,
            start_url="https://pro.lceda.cn/login?from=editor",
            last_url="",
            login=True,
            login_done=False,
        )
        OnlinePage._on_popup_nav(page, popup, "https://pro.lceda.cn/editor", True)
        self.assertTrue(popup.closed)
        self.assertTrue(popup.login_done)

    def test_webview2_failed_navigation_keeps_popup(self) -> None:
        page = self._Page()
        popup = SimpleNamespace(
            closed=False,
            start_url="https://pro.lceda.cn/login?from=editor",
            last_url="",
            login=True,
            login_done=False,
        )
        OnlinePage._on_popup_nav(page, popup, "https://pro.lceda.cn/editor", False)
        self.assertFalse(popup.closed)
        self.assertFalse(popup.login_done)

    def test_blank_popup_becomes_login_when_it_opens_login_page(self) -> None:
        page = self._Page()
        dialog = SimpleNamespace(setWindowTitle=lambda _title: None)
        popup = SimpleNamespace(
            closed=False,
            start_url="about:blank",
            last_url="",
            login=False,
            login_done=False,
            dialog=dialog,
        )
        OnlinePage._on_popup_nav(page, popup, "https://pro.lceda.cn/login?from=editor", True)
        self.assertTrue(popup.login)
        self.assertFalse(popup.closed)
        OnlinePage._on_popup_nav(page, popup, "https://pro.lceda.cn/editor", True)
        self.assertTrue(popup.closed)
        self.assertTrue(popup.login_done)

    def test_webengine_login_url_then_editor_closes(self) -> None:
        page = self._Page()
        dialog = SimpleNamespace(
            title="",
            setWindowTitle=lambda title: setattr(dialog, "title", title),
        )
        popup = SimpleNamespace(
            closed=False,
            start_url="",
            last_url="",
            login=False,
            login_done=False,
            dialog=dialog,
        )
        OnlinePage._on_webengine_popup_url(page, popup, "https://pro.lceda.cn/login?from=editor")
        self.assertTrue(popup.login)
        self.assertEqual(dialog.title, "嘉立创登录")
        OnlinePage._on_webengine_popup_url(page, popup, "https://pro.lceda.cn/editor")
        self.assertTrue(popup.closed)
        self.assertTrue(popup.login_done)

    def test_webengine_non_login_popup_is_left_alone(self) -> None:
        page = self._Page()
        popup = SimpleNamespace(
            closed=False,
            start_url="",
            last_url="",
            login=False,
            login_done=False,
            dialog=SimpleNamespace(setWindowTitle=lambda _title: None),
        )
        OnlinePage._on_webengine_popup_url(page, popup, "https://pro.lceda.cn/editor")
        OnlinePage._on_webengine_popup_url(page, popup, "https://passport.jlc.com/login")
        self.assertFalse(popup.login)
        self.assertFalse(popup.closed)


if __name__ == "__main__":
    unittest.main()
