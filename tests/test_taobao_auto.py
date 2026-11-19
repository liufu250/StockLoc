"""淘宝自动询价：登录判定 / 读价脚本形状 / 匹配规则 / 状态机流程。

全部离线：不联网，也不开真的浏览器内核——状态机拿一个假页面当输入，
用 ``QApplication.processEvents()`` 推定时器，所以整套流程能无头跑。
"""

from __future__ import annotations

try:  # 无头 + 禁弹窗（tests/support.py）
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import json
import time
import unittest

from PySide6.QtWidgets import QApplication

from stockloc.buylist import (
    BuyItem,
    TaobaoOffer,
    is_stale,
    now_text,
    taobao_offers,
    taobao_query,
    taobao_url,
)
from stockloc.taobao_auto import (
    LOGIN_JS,
    LOGIN_URL,
    PAGE_JS,
    SWITCH_PASSWORD_JS,
    TAOBAO_HOME,
    LoginState,
    parse_login_state,
    parse_probe,
    pick_offer,
    plan_items,
    score_offer,
)
from stockloc.ui.taobao_runner import TaobaoAutoRunner

_app = QApplication.instance() or QApplication([])


def make_item(**kwargs) -> BuyItem:
    base = dict(
        pn="10K-0603",
        base="10K",
        name="贴片电阻",
        package="0603",
        need=10,
        stock=2,
        gap=8,
        qty=8,
    )
    base.update(kwargs)
    return BuyItem(**base)


def row(title: str, price: float, *, item_id: int = 1, high: float | None = None) -> dict:
    return {
        "href": f"https://item.taobao.com/item.htm?id={item_id}",
        "title": title,
        "price": price,
        "priceHigh": high,
        "sales": "100人付款",
    }


class FakePage:
    """假的浏览器适配层：按脚本身份回放预先准备的页面状态。"""

    def __init__(
        self,
        *,
        available: bool = True,
        login: list[dict] | None = None,
        probes: list[dict] | None = None,
    ):
        self.available = available
        self.urls: list[str] = []
        self.probe_calls = 0
        self.login_calls = 0
        self._login = list(login or [{"loggedIn": True, "nick": "老王", "href": TAOBAO_HOME}])
        self._probes = list(probes or [])
        self.fail_load = False

    @staticmethod
    def _next(items: list[dict]) -> dict:
        if not items:
            return {}
        return items.pop(0) if len(items) > 1 else items[0]

    def load(self, url: str) -> bool:
        self.urls.append(url)
        return not self.fail_load

    def js(self, script: str, callback) -> None:
        if script == LOGIN_JS:
            self.login_calls += 1
            callback(json.dumps(self._next(self._login)))
            return
        if script == PAGE_JS:
            self.probe_calls += 1
            callback(json.dumps(self._next(self._probes)))
            return
        if script == SWITCH_PASSWORD_JS:
            callback(json.dumps({"ok": True, "how": "#J_Quick2Static"}))
            return
        callback(None)


def pump(until, timeout_ms: int = 4000) -> bool:
    """转事件循环直到条件成立（或超时）。"""
    deadline = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < deadline:
        _app.processEvents()
        if until():
            return True
        time.sleep(0.002)
    _app.processEvents()
    return bool(until())


def make_runner(page: FakePage, **kwargs) -> TaobaoAutoRunner:
    params = dict(
        settle_ms=1,
        home_settle_ms=1,
        retry_ms=1,
        login_poll_ms=1,
        delay_range=(1, 1),
        cooldown_every=0,
        cooldown_range=(1, 1),
        post_verify_range=(1, 1),
        max_tries=2,
    )
    params.update(kwargs)
    return TaobaoAutoRunner(page, **params)


class ScriptShapeTest(unittest.TestCase):
    def test_login_script_is_an_expression(self) -> None:
        self.assertTrue(LOGIN_JS.strip().startswith("(() =>"))
        self.assertTrue(LOGIN_JS.strip().endswith(")()"))
        for needle in ("location.href", "tracknick", "loggedIn", "verify"):
            self.assertIn(needle, LOGIN_JS)

    def test_page_script_is_an_expression(self) -> None:
        self.assertTrue(PAGE_JS.strip().startswith("(() =>"))
        self.assertTrue(PAGE_JS.strip().endswith(")()"))
        for needle in (r"item\.taobao\.com", r"detail\.tmall\.com", "¥", "out.push"):
            self.assertIn(needle, PAGE_JS)

    def test_password_script_looks_for_known_hooks_then_text(self) -> None:
        self.assertIn("J_Quick2Static", SWITCH_PASSWORD_JS)
        self.assertIn("密码登录", SWITCH_PASSWORD_JS)


class LoginStateTest(unittest.TestCase):
    def test_logged_in_with_nick(self) -> None:
        state = parse_login_state(
            json.dumps({"href": TAOBAO_HOME, "nick": "老王", "loggedIn": True})
        )
        self.assertTrue(state.logged_in)
        self.assertTrue(state.checked)
        self.assertEqual(state.nick, "老王")
        self.assertIn("老王", state.label)

    def test_login_page_is_not_logged_in(self) -> None:
        state = parse_login_state(
            json.dumps(
                {
                    "href": LOGIN_URL,
                    "loginHost": True,
                    "wall": True,
                    "loggedIn": False,
                }
            )
        )
        self.assertFalse(state.logged_in)
        self.assertTrue(state.checked)
        self.assertIn("没登录", state.label)

    def test_verify_page_has_its_own_label(self) -> None:
        state = parse_login_state(json.dumps({"href": "https://x", "verify": True}))
        self.assertTrue(state.verify)
        self.assertIn("验证", state.label)

    def test_garbage_counts_as_unread(self) -> None:
        state = parse_login_state(None)
        self.assertFalse(state.checked)
        self.assertFalse(state.logged_in)
        self.assertIn("还没读到", state.label)

    def test_webview2_wrapper_is_unwrapped(self) -> None:
        payload = json.dumps({"loggedIn": True, "nick": "n", "href": TAOBAO_HOME})
        state = parse_login_state({"success": True, "result": payload})
        self.assertTrue(state.logged_in)

    def test_default_state_is_not_logged_in(self) -> None:
        self.assertFalse(LoginState().logged_in)


class ProbeParseTest(unittest.TestCase):
    def test_rows_and_state_together(self) -> None:
        probe = parse_probe(
            json.dumps(
                {
                    "loggedIn": True,
                    "nick": "n",
                    "href": "https://s.taobao.com/search?q=10k",
                    "ready": "complete",
                    "rows": [row("10K 0603 电阻", 0.85)],
                    "text": "10K 0603 电阻",
                }
            )
        )
        self.assertEqual(len(probe.rows), 1)
        self.assertTrue(probe.state.logged_in)
        self.assertTrue(probe.loaded)
        self.assertFalse(probe.empty_result)

    def test_empty_search_is_detected(self) -> None:
        probe = parse_probe(
            json.dumps(
                {
                    "loggedIn": True,
                    "href": "https://s.taobao.com/search?q=x",
                    "ready": "complete",
                    "rows": [],
                    "text": "没有找到相关的宝贝",
                }
            )
        )
        self.assertTrue(probe.empty_result)

    def test_legacy_array_still_parses(self) -> None:
        probe = parse_probe([{"href": "u", "title": "10K", "price": 1}])
        self.assertEqual(len(probe.rows), 1)
        self.assertFalse(probe.state.checked)

    def test_unreadable_returns_empty(self) -> None:
        probe = parse_probe(None)
        self.assertEqual(probe.rows, [])
        self.assertFalse(probe.state.checked)


class MatchingTest(unittest.TestCase):
    def test_same_value_and_package_matches(self) -> None:
        pick = pick_offer(
            make_item(),
            taobao_offers([row("10K 0603 贴片电阻 1% 100只/包", 1.2, item_id=1)]),
        )
        self.assertTrue(pick.ok)
        self.assertEqual(pick.offer.price, 1.2)
        self.assertEqual(pick.offer.pack, 100)  # 标题写明「100只/包」才算
        self.assertEqual(pick.note, "")

    def test_wrong_package_is_rejected_with_reason(self) -> None:
        pick = pick_offer(make_item(), taobao_offers([row("10K 0805 电阻", 0.5)]))
        self.assertFalse(pick.ok)
        self.assertIn("封装对不上", pick.reason)
        self.assertIn("0603", pick.reason)

    def test_wrong_value_is_rejected(self) -> None:
        pick = pick_offer(make_item(), taobao_offers([row("100K 0603 电阻", 0.5)]))
        self.assertFalse(pick.ok)
        self.assertIn("没有这个值", pick.reason)
        self.assertIn("10K", pick.reason)

    def test_capacitor_aliases_match(self) -> None:
        item = make_item(pn="100NF-0603", base="100nF", name="贴片电容")
        offer = taobao_offers([row("0.1uF 0603 贴片电容 50V", 0.02)])[0]
        score, reason = score_offer(item, offer)
        self.assertGreater(score, 0, reason)

    def test_different_capacitance_is_rejected(self) -> None:
        item = make_item(pn="100NF-0603", base="100nF", name="贴片电容")
        offer = taobao_offers([row("10nF 0603 贴片电容", 0.02)])[0]
        self.assertEqual(score_offer(item, offer)[0], 0)

    def test_bare_count_is_not_a_pack(self) -> None:
        pick = pick_offer(make_item(), taobao_offers([row("10K 0603 电阻 100只", 0.8)]))
        self.assertTrue(pick.ok)
        self.assertEqual(pick.offer.pack, 1)
        self.assertIn("100", pick.note)  # 提示用户自己确认整包数

    def test_eia_code_only_when_title_says_resistor(self) -> None:
        item = make_item()
        resistor = taobao_offers([row("贴片电阻 103 0603 1%", 0.6)])[0]
        self.assertGreater(score_offer(item, resistor)[0], 0)
        capacitor = taobao_offers([row("贴片电容 103 0603", 0.6)])[0]
        self.assertEqual(score_offer(item, capacitor)[0], 0)

    def test_cheapest_wins_among_equal_scores(self) -> None:
        offers = taobao_offers(
            [
                row("10K 0603 电阻", 1.5, item_id=1),
                row("10K 0603 电阻 1%", 0.9, item_id=2),
            ]
        )
        pick = pick_offer(make_item(), offers)
        self.assertEqual(pick.offer.price, 0.9)

    def test_pack_and_count_are_not_confused(self) -> None:
        # 100Ω 的「100」不能被「100只」骗到：先去掉数量词再对值
        item = make_item(pn="100R-0603", base="100", name="贴片电阻")
        pick = pick_offer(item, taobao_offers([row("0603 电阻 100只", 0.5)]))
        self.assertFalse(pick.ok)

    def test_plan_skips_fresh_prices_and_keeps_stale(self) -> None:
        fresh = make_item(pn="A", taobao_price=1.0, taobao_at=now_text())
        stale = make_item(pn="B", taobao_price=1.0, taobao_at="2020-01-01 08:00")
        missing = make_item(pn="C")
        self.assertTrue(is_stale(stale.taobao_at))
        planned = plan_items([fresh, stale, missing])
        self.assertEqual([item.pn for item in planned], ["B", "C"])


class RunnerTest(unittest.TestCase):
    def test_batch_writes_matching_price_and_reports_failures(self) -> None:
        page = FakePage(
            probes=[
                {
                    "loggedIn": True,
                    "href": "https://s.taobao.com/search?q=10k",
                    "ready": "complete",
                    "rows": [
                        row("10K 0603 电阻 1% 100只/包", 1.2, item_id=1).copy(),
                        row("10K 0805 电阻", 0.5, item_id=2),
                    ],
                    "text": "",
                },
                {
                    "loggedIn": True,
                    "href": "https://s.taobao.com/search?q=100nf",
                    "ready": "complete",
                    "rows": [],
                    "text": "没有找到相关的宝贝",
                },
            ]
        )
        runner = make_runner(page)
        offers: list[tuple[BuyItem, TaobaoOffer]] = []
        failed: list[tuple[BuyItem, str]] = []
        finished: list[tuple[int, int]] = []
        runner.offerReady.connect(lambda item, offer: offers.append((item, offer)))
        runner.itemFailed.connect(lambda item, reason: failed.append((item, reason)))
        runner.finished.connect(lambda ok, bad: finished.append((ok, bad)))

        items = [
            make_item(),
            make_item(pn="100NF-0603", base="100nF", name="贴片电容"),
        ]
        runner.start(items)
        self.assertTrue(pump(lambda: bool(finished)))

        self.assertEqual(len(offers), 1)
        self.assertEqual(offers[0][0].pn, "10K-0603")
        self.assertEqual(offers[0][1].price, 1.2)
        self.assertEqual(offers[0][1].pack, 100)
        self.assertEqual(len(failed), 1)
        self.assertIn("没搜到", failed[0][1])
        self.assertEqual(finished[0], (1, 1))
        # 登录检查先走淘宝首页，然后才逐行打开搜索结果页
        self.assertEqual(page.urls[0], TAOBAO_HOME)
        self.assertEqual(page.urls[1], taobao_url(taobao_query(items[0])))
        self.assertEqual(page.urls[2], taobao_url(taobao_query(items[1])))

    def test_login_gate_waits_for_user_before_searching(self) -> None:
        page = FakePage(
            login=[
                {"loggedIn": False, "href": LOGIN_URL, "loginHost": True, "wall": True},
                {"loggedIn": False, "href": LOGIN_URL, "loginHost": True, "wall": True},
                {"loggedIn": True, "nick": "老王", "href": TAOBAO_HOME},
            ],
            probes=[
                {
                    "loggedIn": True,
                    "nick": "老王",
                    "href": "https://s.taobao.com/search?q=10k",
                    "ready": "complete",
                    "rows": [row("10K 0603 电阻", 0.85)],
                    "text": "",
                }
            ],
        )
        runner = make_runner(page)
        required: list[LoginState] = []
        ready: list[LoginState] = []
        finished: list[tuple[int, int]] = []
        runner.loginRequired.connect(required.append)
        runner.loginReady.connect(ready.append)
        runner.finished.connect(lambda ok, bad: finished.append((ok, bad)))

        runner.start([make_item()])
        self.assertTrue(pump(lambda: bool(required), timeout_ms=1000))
        # 登录闸门期间不能去搜商品
        self.assertNotIn(taobao_url(taobao_query(make_item())), page.urls)
        self.assertIn(LOGIN_URL, page.urls)
        self.assertTrue(pump(lambda: bool(finished)))
        self.assertTrue(ready)
        self.assertEqual(len(required), 1)
        self.assertEqual(finished[0], (1, 0))

    def test_verify_page_pauses_then_resumes(self) -> None:
        page = FakePage(
            probes=[
                {
                    "loggedIn": True,
                    "nick": "老王",
                    "href": "https://s.taobao.com/search?q=10k",
                    "verify": True,
                    "ready": "complete",
                    "rows": [],
                    "text": "请完成验证",
                },
                {
                    "loggedIn": True,
                    "nick": "老王",
                    "href": "https://s.taobao.com/search?q=10k",
                    "ready": "complete",
                    "rows": [row("10K 0603 电阻", 0.85)],
                    "text": "",
                },
            ]
        )
        runner = make_runner(page)
        verify: list[LoginState] = []
        offers: list[TaobaoOffer] = []
        messages: list[str] = []
        runner.verifyRequired.connect(verify.append)
        runner.offerReady.connect(lambda item, offer: offers.append(offer))
        runner.statusText.connect(messages.append)

        runner.start([make_item()])
        self.assertTrue(pump(lambda: bool(offers)))
        self.assertEqual(len(verify), 1)
        self.assertEqual(offers[0].price, 0.85)
        # 过完验证先晾一下再重查，免得马上又弹
        self.assertTrue(any("验证通过" in text for text in messages))

    def test_empty_result_fails_without_retrying(self) -> None:
        page = FakePage(
            probes=[
                {
                    "loggedIn": True,
                    "href": "https://s.taobao.com/search?q=x",
                    "ready": "complete",
                    "rows": [],
                    "text": "没有找到相关的宝贝",
                }
            ]
        )
        runner = make_runner(page, max_tries=8)
        failed: list[str] = []
        finished: list[tuple[int, int]] = []
        runner.itemFailed.connect(lambda item, reason: failed.append(reason))
        runner.finished.connect(lambda ok, bad: finished.append((ok, bad)))

        runner.start([make_item()])
        self.assertTrue(pump(lambda: bool(finished)))
        self.assertEqual(page.probe_calls, 1)
        self.assertIn("没搜到", failed[0])

    def test_unrendered_page_retries_then_gives_up(self) -> None:
        loading = {
            "loggedIn": True,
            "href": "https://s.taobao.com/search?q=x",
            "ready": "loading",
            "rows": [],
            "text": "",
        }
        page = FakePage(probes=[loading])
        runner = make_runner(page, max_tries=3)
        failed: list[str] = []
        finished: list[tuple[int, int]] = []
        runner.itemFailed.connect(lambda item, reason: failed.append(reason))
        runner.finished.connect(lambda ok, bad: finished.append((ok, bad)))

        runner.start([make_item()])
        self.assertTrue(pump(lambda: bool(finished)))
        self.assertEqual(page.probe_calls, 3)
        self.assertIn("没读出商品", failed[0])

    def test_no_browser_stops_with_clear_message(self) -> None:
        page = FakePage(available=False)
        runner = make_runner(page)
        messages: list[str] = []
        finished: list[tuple[int, int]] = []
        runner.statusText.connect(messages.append)
        runner.finished.connect(lambda ok, bad: finished.append((ok, bad)))

        runner.start([make_item()])
        self.assertTrue(pump(lambda: bool(finished)))
        self.assertTrue(any("内嵌浏览器" in text for text in messages))
        self.assertEqual(page.urls, [])

    def test_stop_from_offer_slot_does_not_start_next_item(self) -> None:
        pages = FakePage(
            probes=[
                {
                    "loggedIn": True,
                    "href": "https://s.taobao.com/search?q=10k",
                    "ready": "complete",
                    "rows": [row("10K 0603 电阻", 0.85)],
                    "text": "",
                }
            ]
        )
        runner = make_runner(pages)
        finished: list[tuple[int, int]] = []
        runner.offerReady.connect(lambda item, offer: runner.stop("测试"))
        runner.finished.connect(lambda ok, bad: finished.append((ok, bad)))

        runner.start([make_item(), make_item(pn="10K-0805", package="0805")])
        self.assertTrue(pump(lambda: bool(finished)))
        self.assertEqual(finished[0], (1, 0))
        self.assertEqual(pages.probe_calls, 1)

    def test_retry_failed_reruns_only_failed_rows(self) -> None:
        page = FakePage(
            probes=[
                {
                    "loggedIn": True,
                    "href": "https://s.taobao.com/search?q=10k",
                    "ready": "complete",
                    "rows": [],
                    "text": "没有找到相关的宝贝",
                }
            ]
        )
        runner = make_runner(page)
        finished: list[tuple[int, int]] = []
        runner.finished.connect(lambda ok, bad: finished.append((ok, bad)))

        runner.start([make_item(pn="A"), make_item(pn="B")])
        self.assertTrue(pump(lambda: bool(finished)))
        self.assertEqual(finished[0], (0, 2))
        self.assertEqual(len(runner.failed_items), 2)

        # 第二次页面读到价了，只重跑失败的两行
        page._probes = [
            {
                "loggedIn": True,
                "href": "https://s.taobao.com/search?q=x",
                "ready": "complete",
                "rows": [row("10K 0603 电阻", 0.5)],
                "text": "",
            }
        ]
        runner.retry_failed()
        self.assertTrue(pump(lambda: finished[-1] == (2, 0)))
        self.assertEqual(finished[-1], (2, 0))

    def test_same_keyword_is_only_searched_once(self) -> None:
        # 清单里同值同封装的重复行很常见：同一个搜索词只请求一次，少一次就少一次验证码
        page = FakePage(
            probes=[
                {
                    "loggedIn": True,
                    "href": "https://s.taobao.com/search?q=10k",
                    "ready": "complete",
                    "rows": [row("10K 0603 电阻", 0.85)],
                    "text": "",
                }
            ]
        )
        runner = make_runner(page)
        offers: list[tuple[BuyItem, TaobaoOffer]] = []
        finished: list[tuple[int, int]] = []
        runner.offerReady.connect(lambda item, offer: offers.append((item, offer)))
        runner.finished.connect(lambda ok, bad: finished.append((ok, bad)))

        first, second = make_item(pn="A"), make_item(pn="B")
        runner.start([first, second])
        self.assertTrue(pump(lambda: bool(finished)))
        self.assertEqual([item.pn for item, _ in offers], ["A", "B"])
        self.assertEqual(page.probe_calls, 1)
        self.assertEqual(page.urls.count(taobao_url(taobao_query(first))), 1)
        self.assertEqual(finished[0], (2, 0))

    def test_third_verify_stops_with_advice(self) -> None:
        verify_page = {
            "loggedIn": True,
            "href": "https://s.taobao.com/search?q=10k",
            "verify": True,
            "ready": "complete",
            "rows": [],
            "text": "请完成验证",
        }
        ok_page = {
            "loggedIn": True,
            "href": "https://s.taobao.com/search?q=10k",
            "ready": "complete",
            "rows": [row("10K 0603 电阻", 0.85)],
            "text": "",
        }
        page = FakePage(probes=[verify_page, ok_page, verify_page, verify_page])
        runner = make_runner(page, max_verifies=3)
        advice: list[str] = []
        verify: list[LoginState] = []
        finished: list[tuple[int, int]] = []
        runner.gaveUp.connect(advice.append)
        runner.verifyRequired.connect(verify.append)
        runner.finished.connect(lambda ok, bad: finished.append((ok, bad)))

        runner.start([make_item(pn="A"), make_item(pn="B", base="100K")])
        self.assertTrue(pump(lambda: bool(finished)))
        self.assertEqual(finished[0], (1, 0))
        self.assertEqual(len(verify), 2)  # 第三次直接停，不再让用户白做
        self.assertEqual(len(advice), 1)
        self.assertIn("3 次", advice[0])
        self.assertIn("重试失败的", advice[0])
        self.assertEqual(runner.stage, TaobaoAutoRunner.STAGE_IDLE)

    def test_cooldown_rests_between_items(self) -> None:
        page = FakePage(
            probes=[
                {
                    "loggedIn": True,
                    "href": "https://s.taobao.com/search?q=x",
                    "ready": "complete",
                    "rows": [
                        row("10K 0603 电阻", 1.0, item_id=1),
                        row("100K 0603 电阻", 0.5, item_id=2),
                    ],
                    "text": "",
                }
            ]
        )
        runner = make_runner(page, cooldown_every=1, cooldown_range=(1, 1))
        messages: list[str] = []
        finished: list[tuple[int, int]] = []
        runner.statusText.connect(messages.append)
        runner.finished.connect(lambda ok, bad: finished.append((ok, bad)))

        runner.start([make_item(pn="A"), make_item(pn="B", base="100K")])
        self.assertTrue(pump(lambda: bool(finished)))
        self.assertEqual(finished[0], (2, 0))
        self.assertTrue(any("先歇" in text for text in messages))

    def test_switch_to_password_navigates_to_login(self) -> None:
        page = FakePage(
            login=[
                {"loggedIn": False, "href": LOGIN_URL, "loginHost": True},
                {"loggedIn": False, "href": LOGIN_URL, "loginHost": True},
            ]
        )
        runner = make_runner(page)
        runner.start([make_item()])
        pump(lambda: False, timeout_ms=50)
        runner.switch_to_password()
        self.assertTrue(
            pump(lambda: page.urls.count(LOGIN_URL) >= 2, timeout_ms=1000)
        )
        runner.stop("清理")


if __name__ == "__main__":
    unittest.main()
