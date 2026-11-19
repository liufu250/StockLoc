"""淘宝自动询价的定时器状态机：先确认登录（没有就等扫码/账号密码），
再一行一行打开搜索结果页读价，结果通过信号交给页面写回。

为什么不用线程 + 阻塞等待：读价发生在内嵌浏览器的 JS 回调里，天然是异步的；
用 ``QTimer.singleShot`` 串起来，界面不会卡，用户随时能停、能接管登录。

状态机（:attr:`TaobaoAutoRunner.stage`）::

    idle → login（等登录）/ verify（等滑块）→ search（逐行）→ done

* ``login``：导航到 ``login.taobao.com``，每 1.5 秒探一次登录态；
  用户扫码或点「账号密码登录」自己输完，登录态一变就自动往下走。
* ``verify``：淘宝弹了滑块/验证码，不绕，停下来等用户处理；通过后先晾几秒再重开当前行。
  一轮里连着要 3 次验证就停下——那说明这个网络/时段被风控盯上了，再点只会一直弹。
* ``search``：每行打开一次 ``s.taobao.com/search?q=…``，轮询读价脚本；
  读到商品就交给 :func:`stockloc.taobao_auto.pick_offer` 只挑对得上的那条。
  同一个搜索词只问一次（同值同封装的重复行直接用上一次的结果），
  行与行之间歇 8~15 秒，每 6 行再停 45~90 秒：查得越密，验证码越勤。

``page`` 只需要三个成员：``load(url) -> bool``、``js(script, callback)``、
``available``（可选）。真实实现是 ``taobao_panel.PanelBrowser``，测试里换成
假的页面，所以整套流程能无头跑。
"""

from __future__ import annotations

import json
import random
from typing import Callable, Iterable, Protocol

from PySide6.QtCore import QObject, QTimer, Signal

from ..buylist import BuyItem, TaobaoOffer, taobao_offers
from ..taobao_auto import (
    LOGIN_JS,
    LOGIN_URL,
    PAGE_JS,
    TAOBAO_HOME,
    LoginState,
    OfferPick,
    parse_login_state,
    parse_probe,
    pick_offer,
    taobao_query,
    taobao_url,
)

NO_BROWSER_TEXT = (
    "没有可用的内嵌浏览器（qtwebview2 或 Qt WebEngine），淘宝自动询价用不了。\n"
    "装好内核后重开程序；也可以照旧「浏览器打开」自己看价，回到表格手填。"
)

# 每打开一页先轻轻滚一下：真人翻页总要看几眼，不像纯脚本那样只请求不碰页面。
HUMAN_JS = """(() => {
  const step = 120 + Math.floor(Math.random() * 380);
  window.scrollBy(0, step);
  return true;
})()"""


def _span(value: tuple[int, int]) -> tuple[int, int]:
    """把 (下限, 上限) 理成非负且不反序的毫秒区间。"""
    low, high = max(0, int(value[0])), max(0, int(value[1]))
    return (low, high) if low <= high else (high, low)


class BrowserPage(Protocol):
    """自动询价需要的浏览器能力（真实现见 ``PanelBrowser``）。"""

    available: bool

    def load(self, url: str) -> bool: ...

    def js(self, script: str, callback: Callable[[object], None]) -> None: ...


class _NullPage:
    """窗口关掉后的占位页面：什么都不做，省得碰到已销毁的控件。"""

    available = False

    def load(self, url: str) -> bool:
        return False

    def js(self, script: str, callback: Callable[[object], None]) -> None:
        callback(None)


class TaobaoAutoRunner(QObject):
    """按清单逐行问淘宝价；只读页面，不写清单（写回由页面做）。"""

    statusText = Signal(str)
    progress = Signal(int, int, str)  # 已完成 / 总数 / 当前料号
    loginRequired = Signal(object)  # LoginState：还没登录，需要扫码/账号密码
    loginReady = Signal(object)  # LoginState：登录好了（带昵称）
    verifyRequired = Signal(object)  # LoginState：要过滑块/验证码
    gaveUp = Signal(str)  # 验证码太频繁，先停下（给用户看的建议）
    offerReady = Signal(object, object)  # BuyItem, TaobaoOffer
    itemFailed = Signal(object, str)  # BuyItem, 原因
    finished = Signal(int, int)  # 成功行数 / 失败行数

    STAGE_IDLE = "idle"
    STAGE_LOGIN = "login"
    STAGE_VERIFY = "verify"
    STAGE_SEARCH = "search"
    STAGE_WAIT = "wait"
    STAGE_DONE = "done"

    def __init__(
        self,
        page: BrowserPage,
        parent: QObject | None = None,
        *,
        settle_ms: int = 900,
        home_settle_ms: int = 900,
        retry_ms: int = 900,
        max_tries: int = 8,
        login_poll_ms: int = 1500,
        max_gate_polls: int = 0,
        delay_range: tuple[int, int] = (8000, 15000),
        cooldown_every: int = 6,
        cooldown_range: tuple[int, int] = (45000, 90000),
        post_verify_range: tuple[int, int] = (12000, 25000),
        max_verifies: int = 3,
        max_login_page_checks: int = 6,
    ) -> None:
        super().__init__(parent)
        self.page = page
        self.settle_ms = int(settle_ms)
        self.home_settle_ms = int(home_settle_ms)
        self.retry_ms = int(retry_ms)
        self.max_tries = max(1, int(max_tries))
        self.login_poll_ms = max(1, int(login_poll_ms))
        self.max_gate_polls = max(0, int(max_gate_polls))
        self.delay_range = _span(delay_range)
        self.cooldown_every = max(0, int(cooldown_every))
        self.cooldown_range = _span(cooldown_range)
        self.post_verify_range = _span(post_verify_range)
        self.max_verifies = max(0, int(max_verifies))
        self.max_login_page_checks = max(1, int(max_login_page_checks))

        self.stage = self.STAGE_IDLE
        self._items: list[BuyItem] = []
        self._queue: list[BuyItem] = []
        self._current: BuyItem | None = None
        self._total = 0
        self._done = 0
        self._ok = 0
        self._fail = 0
        self._failed: list[BuyItem] = []
        self._tries = 0
        self._gate_polls = 0
        self._login_page_checks = 0
        self._login_page_loaded = False
        self._resume = "begin"  # 登录/验证通过后从哪儿接着走：begin / item
        self._finish_emitted = False
        self._last_login = LoginState()
        # 同一个搜索词只问一次：清单里同值同封装的重复行越来越多，省一次请求就少一次验证码
        self._cache: dict[str, tuple[TaobaoOffer | None, str]] = {}
        # 选购策略：price = 每行最便宜；shop = 优先跟前面选过的店铺同一家（少快递）
        self.strategy = "price"
        self._shops: set[str] = set()
        self._since_rest = 0
        self._verifies = 0
        self._gate_was_verify = False

    # ------------------------------------------------------------ 只读状态
    @property
    def is_running(self) -> bool:
        return self.stage not in (self.STAGE_IDLE, self.STAGE_DONE)

    @property
    def ok_count(self) -> int:
        return self._ok

    @property
    def failed_count(self) -> int:
        return self._fail

    @property
    def failed_items(self) -> list[BuyItem]:
        return list(self._failed)

    @property
    def login_state(self) -> LoginState:
        return self._last_login

    # ------------------------------------------------------------ 开始 / 停
    def start(
        self,
        items: Iterable[BuyItem] | None = None,
        *,
        skip_login: bool = False,
    ) -> None:
        """开始一批（``items`` 为 None 时沿用上一次的清单）。"""
        if items is not None:
            self._items = [item for item in items]
        if not self._items:
            self.statusText.emit("没有要询价的行。")
            self._finish()
            return
        self._queue = list(self._items)
        self._total = len(self._queue)
        self._done = 0
        self._ok = 0
        self._fail = 0
        self._failed = []
        self._current = None
        self._tries = 0
        self._gate_polls = 0
        self._login_page_checks = 0
        self._login_page_loaded = False
        self._resume = "begin"
        self._finish_emitted = False
        self._cache = {}
        self._shops = set()
        self._since_rest = 0
        self._verifies = 0
        self._gate_was_verify = False
        self.stage = self.STAGE_LOGIN
        if skip_login:
            self._begin()
            return
        if not getattr(self.page, "available", True):
            self.statusText.emit(NO_BROWSER_TEXT)
            self._finish()
            return
        self.statusText.emit("先看一眼淘宝的登录状态…")
        if not self._load(TAOBAO_HOME):
            self._finish()
            return
        self._later(self.home_settle_ms, self._check_login)

    def stop(self, reason: str = "") -> None:
        """停下（已经写的价保留；再点开始会重新跑整批）。"""
        if self.stage in (self.STAGE_IDLE, self.STAGE_DONE):
            return
        self.stage = self.STAGE_IDLE
        self._queue.clear()
        self._current = None
        suffix = f"（{reason}）" if reason else ""
        self.statusText.emit(f"已停止自动询价{suffix}：成功 {self._ok} 行，失败 {self._fail} 行。")
        self._emit_finished()

    def retry_failed(self) -> None:
        """只重跑上一轮失败的行。"""
        failed = self.failed_items
        if not failed:
            self.statusText.emit("上一轮没有失败的行。")
            return
        self.start(failed)

    def set_page(self, page: BrowserPage) -> None:
        """换一个浏览器适配层（同一个状态机可以先后服务不同窗口）。"""
        self.page = page

    def set_strategy(self, strategy: str) -> None:
        """选购策略：``price`` 每行最便宜；``shop`` 优先同一家店（少快递）。"""
        self.strategy = "shop" if strategy == "shop" else "price"

    def detach(self) -> None:
        """窗口关掉时调用：停下，并保证挂起的定时器到点只看到 idle。"""
        self.stop()
        self.page = _NullPage()
        self.stage = self.STAGE_IDLE

    # ------------------------------------------------------------ 登录闸门
    def _check_login(self) -> None:
        if not self.is_running:
            return
        self._js(LOGIN_JS, self._on_login_checked)

    def _on_login_checked(self, result) -> None:
        if not self.is_running:
            return
        state = parse_login_state(result)
        self._last_login = state
        if not state.url or state.url.startswith("about:"):
            # 页面还没真正打开（内核刚起 / 白页），别急着判「没登录」
            self._login_page_checks += 1
            if self._login_page_checks <= self.max_login_page_checks:
                self._later(self.retry_ms, self._check_login)
                return
        if state.verify:
            self._enter_gate(state, verify=True)
            return
        if state.logged_in:
            self.loginReady.emit(state)
            self._resume_after_gate()
            return
        self._enter_gate(state, verify=False)

    def _enter_gate(self, state: LoginState, *, verify: bool) -> None:
        self.stage = self.STAGE_VERIFY if verify else self.STAGE_LOGIN
        self._gate_polls = 0
        if verify:
            self._gate_was_verify = True
            self._verifies += 1
            if self.max_verifies and self._verifies >= self.max_verifies:
                # 连着要验证说明这个网络/时段已经被盯上了：再点下去只会一直弹，
                # 停下来让用户歇一会儿、少查几行，比死循环强。
                advice = (
                    f"淘宝连着要了 {self._verifies} 次验证，先停一下："
                    "过 10 分钟再点「重试失败的」；也可以把节奏调成「稳妥」、"
                    "少勾几行分开查，或手动填价。"
                )
                self.gaveUp.emit(advice)
                self.stop(f"连续 {self._verifies} 次验证")
                return
            self.verifyRequired.emit(state)
            count = f"（这轮第 {self._verifies} 次）" if self._verifies > 1 else ""
            self.statusText.emit(
                f"淘宝要验证{count}：在窗口里把滑块/验证码做完，程序会自动接着询价。"
            )
        else:
            self._gate_was_verify = False
            self.loginRequired.emit(state)
            self.statusText.emit(
                "还没登录淘宝：扫码，或点「账号密码登录」输账号密码；"
                "登录成功后自动开始询价。"
            )
            if not self._login_page_loaded:
                self._login_page_loaded = True
                if not self._load(LOGIN_URL):
                    self.stop("打不开淘宝登录页")
                    return
        self._poll_gate()

    def _poll_gate(self) -> None:
        if not self.is_running:
            return
        if self.max_gate_polls and self._gate_polls >= self.max_gate_polls:
            self.stop("等登录超时")
            return
        self._gate_polls += 1
        self._later(self.login_poll_ms, lambda: self._js(LOGIN_JS, self._on_gate_poll))

    def _on_gate_poll(self, result) -> None:
        if not self.is_running:
            return
        state = parse_login_state(result)
        self._last_login = state
        if state.verify:
            if self.stage != self.STAGE_VERIFY:
                self._enter_gate(state, verify=True)
            else:
                self._poll_gate()
            return
        if not state.logged_in:
            if self.stage == self.STAGE_VERIFY:
                # 验证页没了但也没登录：退回登录页重新来
                self._enter_gate(state, verify=False)
            else:
                self._poll_gate()
            return
        self.loginReady.emit(state)
        self._gate_polls = 0
        self._resume_after_gate()

    def _resume_after_gate(self) -> None:
        if self._gate_was_verify:
            self._gate_was_verify = False
            low, high = self.post_verify_range
            wait = random.randint(low, high) if high > 0 else 0
            if wait:
                # 刚过验证就马上重查同一页，淘宝很容易再弹一次；先晾几秒
                self.statusText.emit(
                    f"验证通过，先等 {max(1, wait // 1000)} 秒再继续"
                    "（马上重查容易再跳验证码）…"
                )
                self._later(wait, self._resume_now)
                return
        self._resume_now()

    def _resume_now(self) -> None:
        if not self.is_running:
            return
        if self._resume == "item" and self._current is not None:
            self.stage = self.STAGE_SEARCH
            self.statusText.emit("登录/验证已通过，接着查这一行…")
            self._load_current()
            return
        self.statusText.emit("登录完成，开始自动询价…")
        self._begin()

    def check_now(self) -> None:
        """用户点了「重新检测」：在登录/验证闸门里立刻再探一次登录态。"""
        if not self.is_running:
            self.start(self._items)
            return
        if self.stage not in (self.STAGE_LOGIN, self.STAGE_VERIFY):
            self.statusText.emit("现在没在等登录，不用重新检测。")
            return
        self._gate_polls = 0
        self._js(LOGIN_JS, self._on_gate_poll)

    def switch_to_password(self) -> None:
        """让浏览器停在登录页，并尽量切到「账号密码登录」页签。"""
        if not self.is_running:
            self.start(self._items)
            return
        in_gate = self.stage in (self.STAGE_LOGIN, self.STAGE_VERIFY)
        self.stage = self.STAGE_LOGIN
        self._login_page_loaded = True
        if not self._load(LOGIN_URL):
            self.stop("打不开淘宝登录页")
            return
        if not in_gate:
            # 询价跑到一半用户自己去登录：得重新开始探登录态，登录好再重开这一行
            self._resume = "item" if self._current is not None else "begin"
            self._gate_polls = 0
            self._poll_gate()
        for delay in (700, 1600, 2800):
            self._later(delay, self._run_switch_password)

    def _run_switch_password(self) -> None:
        if not self.is_running:
            return
        from ..taobao_auto import SWITCH_PASSWORD_JS

        def done(result) -> None:
            data = result
            if isinstance(data, str):
                try:
                    data = json.loads(data)
                except ValueError:
                    data = None
            if isinstance(data, dict) and data.get("ok"):
                self.statusText.emit(
                    "已切到账号密码登录：在页面里输入账号密码即可（程序不保存密码）。"
                )

        self._js(SWITCH_PASSWORD_JS, done)

    # ------------------------------------------------------------ 逐行询价
    def _begin(self) -> None:
        self.stage = self.STAGE_SEARCH
        self._next_item()

    def _next_item(self) -> None:
        if not self.is_running:
            return
        if not self._queue:
            self._finish()
            return
        self.stage = self.STAGE_SEARCH
        self._current = self._queue.pop(0)
        self._tries = 0
        self.progress.emit(self._done, self._total, self._current.pn)
        cached = self._cache.get(taobao_query(self._current))
        if cached is not None:
            self._use_cached(self._current, cached)
            return
        self._load_current()

    def _use_cached(self, item: BuyItem, cached: tuple[TaobaoOffer | None, str]) -> None:
        """同一搜索词前面已经问过了：直接用旧结果，不再打开一次页面。"""
        offer, reason = cached
        if offer is None:
            self.statusText.emit(f"{item.display}：同款前面查过，结果一样；不再重复请求。")
            self._fail_item(reason, remember=False)
            return
        self._ok += 1
        self._remember_shop(offer)
        self.offerReady.emit(item, offer)
        self.statusText.emit(f"{item.display}：同款前面查过，直接用上一条的价。")
        self._done += 1
        if self.is_running:
            self._later(0, self._next_item)

    def _load_current(self) -> None:
        item = self._current
        if item is None:
            return
        keyword = taobao_query(item)
        self.statusText.emit(
            f"正在查淘宝价 {self._done + 1}/{self._total}：{item.display}（{keyword}）"
        )
        if not self._load(taobao_url(keyword)):
            self._fail_item("打不开淘宝搜索页")
            return
        self._js(HUMAN_JS, lambda _result: None)
        self._later(self.settle_ms, self._probe)

    def _probe(self) -> None:
        if not self.is_running or self.stage != self.STAGE_SEARCH:
            return
        self._js(PAGE_JS, self._on_probe)

    def _on_probe(self, result) -> None:
        if not self.is_running or self.stage != self.STAGE_SEARCH:
            return
        item = self._current
        if item is None:
            return
        probe = parse_probe(result)
        self._last_login = probe.state
        if probe.state.verify:
            self._resume = "item"
            self._enter_gate(probe.state, verify=True)
            return
        if probe.state.checked and not probe.state.logged_in:
            self._resume = "item"
            self._enter_gate(probe.state, verify=False)
            return
        if probe.rows:
            offers = taobao_offers(probe.rows)
            pick = pick_offer(
                item,
                offers,
                strategy=self.strategy,
                used_shops=self._shops,
            )
            if pick.ok:
                self._cache[taobao_query(item)] = (pick.offer, "")
                self._ok += 1
                self._remember_shop(pick.offer)
                self.offerReady.emit(item, pick.offer)
                self.statusText.emit(self._offer_text(item, pick))
                if pick.note:
                    self.statusText.emit(pick.note)
                self._done += 1
                self._after_item()
            else:
                self._fail_item(pick.reason)
            return
        if probe.empty_result:
            self._fail_item("淘宝没搜到这颗料（换个搜索词，或手动填价）")
            return
        self._tries += 1
        if self._tries >= self.max_tries:
            self._fail_item("页面没读出商品（没加载完 / 改版 / 需要验证）")
            return
        self._later(self.retry_ms, self._probe)

    @staticmethod
    def _offer_text(item: BuyItem, pick: OfferPick) -> str:
        offer = pick.offer
        if offer is None:  # pragma: no cover —— 调用处已经判过
            return pick.label(item)
        pack = f"，{offer.pack} 个/份" if offer.pack > 1 else ""
        shop = f"，店铺：{offer.shop}" if offer.shop else ""
        return f"{pick.label(item)}{pack}{shop}：{offer.title[:60]}"

    def _remember_shop(self, offer: TaobaoOffer | None) -> None:
        """记下已经选过的店铺；「少快递」下一行会优先再选它。"""
        if offer is not None and offer.shop:
            self._shops.add(offer.shop)

    def _fail_item(self, reason: str, *, remember: bool = True) -> None:
        item = self._current
        if item is None:
            return
        if remember:
            self._cache[taobao_query(item)] = (None, reason)
        self._fail += 1
        self._failed.append(item)
        self.itemFailed.emit(item, reason)
        self.statusText.emit(f"{item.display}：{reason}")
        self._done += 1
        self._after_item()

    def _after_item(self) -> None:
        # 信号槽里用户可能已经点了「停止」：那就别再排下一行
        if not self.is_running:
            return
        self.stage = self.STAGE_WAIT
        self._since_rest += 1
        if self.cooldown_every and self._since_rest >= self.cooldown_every and self._queue:
            # 连着查太密是验证码的主要诱因：查几行就歇半分钟到一分半
            self._since_rest = 0
            low, high = self.cooldown_range
            wait = random.randint(low, high) if high > 0 else 0
            self.statusText.emit(
                f"已经查了 {self.cooldown_every} 行，先歇 {max(1, wait // 1000)} 秒"
                "再继续（慢一点不容易跳验证码）…"
            )
            self._later(wait, self._next_item)
            return
        low, high = self.delay_range
        delay = random.randint(low, high) if high > 0 else 0
        self._later(delay, self._next_item)

    def _finish(self) -> None:
        if self._finish_emitted:
            return
        self.stage = self.STAGE_DONE
        self.statusText.emit(
            f"自动询价结束：成功 {self._ok} 行，失败 {self._fail} 行。"
            + ("失败的行可以点「重试失败的」再跑一遍。" if self._fail else "")
        )
        self._emit_finished()

    def _emit_finished(self) -> None:
        if self._finish_emitted:
            return
        self._finish_emitted = True
        self.finished.emit(self._ok, self._fail)

    # ------------------------------------------------------------ 小工具
    def _load(self, url: str) -> bool:
        try:
            result = self.page.load(url)
        except Exception as exc:  # noqa: BLE001 —— 浏览器已关掉/内核崩了
            self.statusText.emit(f"打不开淘宝页面：{exc}")
            return False
        return result is not False

    def _js(self, script: str, callback) -> None:
        try:
            self.page.js(script, callback)
        except Exception as exc:  # noqa: BLE001
            self.statusText.emit(f"淘宝页面读不了：{exc}")
            self.stop("浏览器不可用")

    def _later(self, ms: int, callback) -> None:
        QTimer.singleShot(max(0, int(ms)), callback)


__all__ = ["BrowserPage", "NO_BROWSER_TEXT", "TaobaoAutoRunner"]
