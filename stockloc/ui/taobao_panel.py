"""淘宝询价面板：内嵌浏览器打开搜索页，读页面上的商品标题和价格。

为什么是内嵌而不是接口抓取：淘宝的搜索结果页要登录态、还有风控，直接请求
拿到的是一张登录页或验证页。这里复用程序自己的浏览器内核（Windows 默认
Edge / WebView2，其它平台 Qt WebEngine），用户在里面登录一次淘宝，之后
搜索结果页上的价格就是他自己看到的那个价格；读不到（没登录、改了版式、
风控页）就退回「手动填价」，不猜。

登录闸门：第一次用（或登录态过期）时先停在 ``login.taobao.com``，让用户扫码
或点「账号密码登录」自己输——账号密码只输入到淘宝的网页里，程序不读、不存，
只留下淘宝自己的登录 cookie（存在 ``data/webview2_taobao/``）。登录态由
:func:`stockloc.taobao_auto.parse_login_state` 判断，判不出来就当选「没登录」。

读价脚本只做一件事：把页面上「商品链接 + 附近文字 + ¥ 数字」成对收集起来，
交给 :func:`stockloc.buylist.taobao_offers` 再过滤。版面变了最多读不到，
不会把广告位价格当成成交价写进清单——写不写由用户在候选列表里点，
或者由 ``taobao_runner`` 按「值+封装都对得上」的规则自动挑。
"""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

try:
    from PySide6.QtWebEngineCore import QWebEngineSettings
    from PySide6.QtWebEngineWidgets import QWebEngineView
except ImportError:  # 只装了 PySide6-Essentials
    QWebEngineSettings = None
    QWebEngineView = None

try:
    if sys.platform == "win32":
        from qtwebview2 import QtWebView2Widget
    else:
        QtWebView2Widget = None
except Exception:  # 没装 qtwebview2 或 .NET 运行库加载失败
    QtWebView2Widget = None

from ..buylist import TaobaoOffer, taobao_offers, taobao_url
from ..taobao_auto import (
    LOGIN_URL,
    PAGE_JS,
    SWITCH_PASSWORD_JS,
    LoginState,
    parse_login_state,
    parse_probe,
)
from . import theme

NO_WEB_TEXT = (
    "没有可用的内嵌浏览器（qtwebview2 或 Qt WebEngine）。\n"
    "仍可用「浏览器打开」看价格，回到这里手动填。"
)

# 兼容旧名字：读价脚本在 taobao_auto 里（自动询价和面板共用同一份）
SCRAPE_JS = PAGE_JS


class PanelBrowser:
    """把面板包成自动询价状态机要的浏览器接口：``load`` / ``js`` / ``available``。"""

    def __init__(self, panel: "TaobaoPanel"):
        self.panel = panel

    @property
    def available(self) -> bool:
        return self.panel.has_browser

    def load(self, url: str) -> bool:
        return self.panel.load_url(url)

    def js(self, script: str, callback) -> None:
        self.panel.run_js(script, callback)


class TaobaoPanel(QWidget):
    """搜索 + 读价 + 候选列表；选中一条就 ``offerSelected``。"""

    offerSelected = Signal(object)
    statusText = Signal(str)
    loginStateChanged = Signal(object)  # LoginState

    def __init__(self, store, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self._web = None
        self._using_web2 = False
        self._offers: list[TaobaoOffer] = []
        self._keyword = ""
        self._user_dir = Path(store.path).parent / "webview2_taobao"
        self._login_state = LoginState()
        # 自动询价正在跑的时候，别让双击把浏览器导航到商品页（会打断读价）
        self.allow_page_open = True

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("淘宝搜索词，例如 10kΩ 0402 贴片电阻")
        self.search_edit.returnPressed.connect(self.search_current)

        self.search_btn = QPushButton("搜索")
        self.search_btn.setObjectName("accent")
        self.search_btn.setToolTip("用内嵌浏览器打开淘宝搜索结果（需要先登录淘宝）")
        self.search_btn.clicked.connect(self.search_current)

        self.read_btn = QPushButton("读这一页价格")
        self.read_btn.setToolTip(
            "从当前页面收集商品标题和价格，列在下面；读不到就手动填"
        )
        self.read_btn.clicked.connect(self.read_prices)

        self.pick_btn = QPushButton("填选中价")
        self.pick_btn.setToolTip(
            "把下面选中的那条商品价格填到待购买清单；双击商品是打开商品页"
        )
        self.pick_btn.setEnabled(False)
        self.pick_btn.clicked.connect(self._pick_selected)

        self.login_btn = QPushButton("登录淘宝")
        self.login_btn.setToolTip(
            "打开淘宝登录页；扫码或切到「账号密码登录」。"
            "账号密码只输入到淘宝页面里，程序不保存。"
        )
        self.login_btn.clicked.connect(lambda: self.open_login())

        self.browser_btn = QPushButton("浏览器打开")
        self.browser_btn.setToolTip("用系统默认浏览器打开同样的搜索页")
        self.browser_btn.clicked.connect(self.open_external)

        self.status = QLabel("粘贴/输入搜索词，点「搜索」在内嵌浏览器里打开淘宝。")
        self.status.setObjectName("hint")
        self.status.setWordWrap(True)

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(self.search_edit, 1)
        top.addWidget(self.search_btn)
        top.addWidget(self.read_btn)
        top.addWidget(self.pick_btn)
        top.addWidget(self.login_btn)
        top.addWidget(self.browser_btn)

        self.list = QListWidget()
        self.list.setAlternatingRowColors(True)
        self.list.setStyleSheet(
            f"QListWidget {{ background: {theme.SURFACE};"
            f" border: 1px solid {theme.BORDER};"
            f" border-radius: {theme.RADIUS_SM}px; }}"
            f"QListWidget::item {{ padding: 5px 8px; }}"
        )
        self.list.itemDoubleClicked.connect(self._open_offer_page)
        self.list.itemSelectionChanged.connect(self._selection_changed)
        self.list.setMaximumHeight(190)
        self.list.setMinimumHeight(96)
        self.list.setToolTip(
            "双击打开商品页（看实际价、运费）；选中后点「填选中价」写回清单"
        )
        self.list.hide()  # 读到价格才显示，空列表不占位置

        self.empty_hint = QLabel(
            "内嵌浏览器：点「登录淘宝」扫码或输账号密码，登录后点「搜索」打开结果页，"
            "再点「读这一页价格」。读到商品后，选中点「填选中价」，"
            "或双击商品打开商品页看数量价/运费。没有内嵌浏览器时点「浏览器打开」"
            "自己看价，回待购买列表双击「淘宝价」手填。"
        )
        self.empty_hint.setObjectName("hint")
        self.empty_hint.setWordWrap(True)
        self.empty_hint.setAlignment(Qt.AlignCenter)

        self.web_box = QVBoxLayout()
        self.web_box.setContentsMargins(0, 0, 0, 0)
        self.web_box.setSpacing(0)
        self.web_box.addWidget(self.empty_hint, 1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addLayout(top)
        # 顶部那一行不要跟着纵向拉伸：浏览器区还没显示时，
        # 否则状态文字会被推到页面中间去。
        layout.setAlignment(top, Qt.AlignTop)
        layout.addWidget(self.status)
        layout.addLayout(self.web_box, 1)
        layout.addWidget(self.list)

    # ---------------- 浏览器 ----------------
    @property
    def has_browser(self) -> bool:
        return QWebEngineView is not None or QtWebView2Widget is not None

    def _ensure_web(self) -> QWidget | None:
        if self._web is not None:
            return self._web
        if QtWebView2Widget is not None:
            web = self._make_web2()
            if web is not None:
                return web
        return self._make_webengine()

    def _make_web2(self) -> QWidget | None:
        try:
            self._user_dir.mkdir(parents=True, exist_ok=True)
            web = QtWebView2Widget(
                parent=self,
                user_data_folder=str(self._user_dir),
                handle_new_window=False,
                context_menus=True,
            )
        except Exception:
            return None
        web.bridge.initialization_done.connect(self._web2_init_done)
        self._web = web
        self._using_web2 = True
        self.empty_hint.hide()  # 有真浏览器了，就不用这行说明占位置
        self.web_box.addWidget(web, 1)
        return web

    def _web2_init_done(self, ok: bool, message: str) -> None:
        if ok:
            return
        failed, self._web = self._web, None
        self._using_web2 = False
        if failed is not None:
            self.web_box.removeWidget(failed)
        new = self._make_webengine()
        if new is None:
            self.status.setText(NO_WEB_TEXT)
        else:
            self.status.setText(
                f"Edge 内核（WebView2）不可用：{message}。已改用 Qt 内置内核。"
            )

    def _make_webengine(self) -> QWidget | None:
        if QWebEngineView is None or self._web is not None:
            if self._web is None:
                self.status.setText(NO_WEB_TEXT)
            return self._web
        view = QWebEngineView(self)
        settings = view.settings()
        if QWebEngineSettings is not None:
            for attr_name in ("JavascriptEnabled", "LocalContentCanAccessRemoteUrls"):
                attr = getattr(QWebEngineSettings.WebAttribute, attr_name, None)
                if attr is not None:
                    settings.setAttribute(attr, True)
        self._web = view
        self._using_web2 = False
        self.empty_hint.hide()
        self.web_box.addWidget(view, 1)
        return view

    def _run_js(self, script: str, callback) -> None:
        if self._web is None:
            callback(None)
            return
        if self._using_web2:
            def done(result) -> None:
                if isinstance(result, dict) and result.get("success"):
                    callback(result.get("result"))
                else:
                    callback(None)

            self._web.evaluate_js("return (" + script + "\n)", done)
        else:
            self._web.page().runJavaScript(script, callback)

    def load_url(self, url: str) -> bool:
        """在面板里打开一个地址；没有内嵌浏览器时返回 False。"""
        web = self._ensure_web()
        if web is None:
            self.status.setText(NO_WEB_TEXT)
            return False
        if self._using_web2:
            web.load_url(url)
        else:
            web.load(QUrl(url))
        return True

    def run_js(self, script: str, callback) -> None:
        """在内嵌页里跑一段脚本；没有浏览器时回调 None（不让流程卡住）。"""
        if self._web is None:
            self._ensure_web()
        self._run_js(script, callback)

    # ---------------- 登录 ----------------
    def check_login(self, callback) -> None:
        """探一次登录态，回调收到 :class:`stockloc.taobao_auto.LoginState`。"""
        from ..taobao_auto import LOGIN_JS

        def done(result) -> None:
            state = parse_login_state(result)
            self._login_state = state
            self.loginStateChanged.emit(state)
            callback(state)

        self.run_js(LOGIN_JS, done)

    def open_login(self, *, password: bool = False) -> None:
        """打开淘宝登录页；``password=True`` 时顺便切到账号密码页签。"""
        if not self.load_url(LOGIN_URL):
            return
        self.status.setText(
            "在页面里扫码登录，或点「账号密码登录」输入账号密码；登录态会记住。"
            "账号密码只输入到淘宝页面里，程序不保存。"
        )
        if password:
            for delay in (700, 1600, 2800, 4200):
                QTimer.singleShot(delay, self._switch_to_password)

    def _switch_to_password(self) -> None:
        def done(result) -> None:
            data = result
            if isinstance(data, str):
                try:
                    import json

                    data = json.loads(data)
                except ValueError:
                    data = None
            if isinstance(data, dict) and data.get("ok"):
                self.status.setText(
                    "已切到账号密码登录：在页面里输入账号密码即可（程序不保存密码）。"
                )

        self.run_js(SWITCH_PASSWORD_JS, done)

    @property
    def login_state(self) -> LoginState:
        return self._login_state

    # ---------------- 操作 ----------------
    def set_keyword(self, keyword: str) -> None:
        self._keyword = (keyword or "").strip()
        self.search_edit.setText(self._keyword)
        self.search_edit.setCursorPosition(0)

    def search_current(self) -> None:
        keyword = self.search_edit.text().strip()
        if not keyword:
            self.status.setText("先填一个搜索词（料号 + 封装最好）。")
            return
        self._keyword = keyword
        if not self.load_url(taobao_url(keyword)):
            self.status.setText(NO_WEB_TEXT)
            return
        self.status.setText(f"正在打开淘宝搜索：{keyword}（没登录就在页面里扫码/登录一次）")
        self.list.clear()
        self._offers = []
        self.statusText.emit(self.status.text())

    def open_external(self) -> None:
        keyword = self.search_edit.text().strip()
        if not keyword:
            self.status.setText("先填一个搜索词。")
            return
        QDesktopServices.openUrl(QUrl(taobao_url(keyword)))

    def read_prices(self) -> None:
        if self._web is None:
            # 没打开过内嵌页就没有页面可读：给一句人话，别让人以为程序坏了。
            self.status.setText("还没有打开淘宝页面。先点「搜索」，或在「浏览器打开」里看价格后手动填。")
            return
        self.status.setText("正在读当前页面的商品和价格…")
        self._run_js(PAGE_JS, self._prices_loaded)

    def _prices_loaded(self, result) -> None:
        probe = parse_probe(result)
        self._login_state = probe.state
        rows = probe.rows
        offers = taobao_offers(rows)
        self._set_offers(offers)
        if probe.state.verify:
            self.status.setText(
                "淘宝要安全验证：在页面里把滑块/验证码做完，再点「读这一页价格」。"
            )
            return
        if probe.state.checked and not probe.state.logged_in:
            self.status.setText(
                "还没登录淘宝：点「登录淘宝」扫码或输账号密码，登录后回到这一页再读。"
            )
            return
        if not offers:
            self.status.setText(
                "这一页没读到价格：可能需要登录淘宝、页面还在加载，或淘宝改了版式。"
                "可以在下方手动填，或点「浏览器打开」自己看。"
            )
            return
        self.status.setText(
            f"读到 {len(offers)} 条商品；选中后点「填选中价」写回清单，"
            "双击一条打开商品页看实际价和运费。"
        )
        self.statusText.emit(self.status.text())

    def _set_offers(self, offers: list[TaobaoOffer]) -> None:
        self._offers = list(offers)
        self.list.clear()
        for offer in self._offers:
            item = QListWidgetItem(offer.label)
            item.setData(Qt.UserRole, offer)
            item.setToolTip(offer.url or offer.title)
            self.list.addItem(item)
        self.list.setVisible(bool(self._offers))
        self.pick_btn.setEnabled(False)

    def _selection_changed(self) -> None:
        self.pick_btn.setEnabled(bool(self.list.selectedItems()))

    def _pick_selected(self) -> None:
        items = self.list.selectedItems()
        if not items:
            self.status.setText("先在下面选一条商品，再点「填选中价」。")
            return
        self._pick_item(items[0])

    def _pick_item(self, item: QListWidgetItem) -> None:
        offer = item.data(Qt.UserRole)
        if isinstance(offer, TaobaoOffer):
            self.offerSelected.emit(offer)

    def _open_offer_page(self, item: QListWidgetItem) -> None:
        """双击候选：在内嵌浏览器里打开商品页，自己看数量价和运费。"""
        offer = item.data(Qt.UserRole)
        if not isinstance(offer, TaobaoOffer) or not offer.url:
            self.status.setText("这条没有商品链接（可能是广告位），只能填它显示的价格。")
            return
        if not self.allow_page_open:
            self.status.setText("自动询价正在跑：先点「停止」，再双击打开商品页看价。")
            return
        if not self.load_url(offer.url):
            self.status.setText(
                "没有内嵌浏览器，打不开商品页：点「浏览器打开」用系统浏览器看，"
                "回来手动填价和运费。"
            )
            return
        self._keyword = self.search_edit.text().strip()
        self.status.setText(
            f"已打开商品页：{offer.title[:48]}　可以在页面里改成要买的数量看单价，"
            "再回来看运费。"
        )
        self.statusText.emit(self.status.text())

    @property
    def offers(self) -> list[TaobaoOffer]:
        return list(self._offers)


__all__ = ["PanelBrowser", "TaobaoPanel", "SCRAPE_JS", "NO_WEB_TEXT"]
