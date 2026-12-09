"""立创商城人民币阶梯价采集：搜索页拿商品 ID → 商品页读阶梯价 / 起订量。

为什么走内嵌浏览器：立创中文站（szlcsc.com）的价格只出现在页面里，接口有 WAF，
``requests`` 拿回来的是验证页（实测），只有让浏览器真正渲染一次，才能读到
用户自己在页面上看到的那组阶梯价。

两段式（每颗料）：

1. ``https://so.szlcsc.com/global.html?k=<C编号>``：找卡片文本里带这个编号的
   商品链接 → 取出商品 ID（如 ``26547``）；
2. ``https://item.szlcsc.com/<ID>.html``：读结构化的「起订量 / ￥单价」行，
   再读起订量、整盘、现货，拼成 :class:`stockloc.lcsc_cny.LcscQuote`。

第 2 步读不到阶梯时，退回第 1 步卡片文本里的阶梯（页面结构变了也还有一手）。
失败（没渲染完、WAF 页、改版）一律返回 ``error``，不猜价格。

只读、不写库存库；结果缓存在 ``data/lcsc_cny_cache.json``（默认 3 天内不重扫）。
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, QUrl, Signal

try:
    from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineSettings
    from PySide6.QtWebEngineWidgets import QWebEngineView
except ImportError:  # 只装了 PySide6-Essentials
    QWebEnginePage = None
    QWebEngineSettings = None
    QWebEngineView = None

try:  # Windows 上装了 qtwebview2 就用 Edge 内核（和焊接页一致）
    if sys.platform == "win32":
        from qtwebview2 import QtWebView2Widget
    else:
        QtWebView2Widget = None
except Exception:
    QtWebView2Widget = None

from ..lcsc_cny import (
    LcscQuote,
    card_quotes,
    normalize_code,
    parse_item_detail,
    parse_ladder_lines,
    parse_ladder_rows,
)

SEARCH_URL = "https://so.szlcsc.com/global.html?k={code}"
ITEM_URL = "https://item.szlcsc.com/{pid}.html"
CACHE_NAME = "lcsc_cny_cache.json"

NO_WEB_TEXT = (
    "没有可用的内嵌浏览器（Qt WebEngine），读不到立创商城的实际价。\n"
    "装 PySide6-Addons（含 Qt WebEngine）后重试；也可以按下单页的「总价」"
    "手工填这一行的淘宝价。"
)

# 第 1 步：在搜索页里找「卡片进商品页 + 卡片文本带这个编号」，只取商品 ID。
PID_JS = r"""
(() => {
  const code = %s;
  for (const a of document.querySelectorAll("a[href]")) {
    const href = a.getAttribute("href") || "";
    if (!/item\.szlcsc\.com\/\d+\.html/.test(href)) continue;
    let card = a;
    for (let i = 0; i < 5 && card; i += 1) card = card.parentElement || card;
    const text = (card ? card.textContent : "") || "";
    if (text.indexOf(code) < 0) continue;
    const m = href.match(/item\.szlcsc\.com\/(\d+)\.html/);
    if (m) return JSON.stringify({ pid: m[1], text: text.slice(-400) });
  }
  return "null";
})()
"""

# 第 2 步：商品页上「100+ / ￥0.0133」是相邻的两个 span，逐行读出来；
# 同一行里后面还可能有原价、折合整盘价，只取第一个价格（折扣价在前）。
ITEM_JS = r"""
(() => {
  const rows = [];
  for (const el of document.querySelectorAll("span")) {
    if (el.children.length) continue;
    if (!/^\d+\+$/.test((el.textContent || "").trim())) continue;
    let row = el.parentElement;
    for (let i = 0; i < 3 && row; i += 1) {
      if (row.querySelectorAll("span").length >= 2) break;
      row = row.parentElement;
    }
    if (!row) continue;
    const parts = Array.from(row.querySelectorAll("span"))
      .map((s) => (s.textContent || "").trim()).filter(Boolean);
    rows.push({ start: (el.textContent || "").trim().replace("+", ""), parts: parts });
  }
  const t = document.body ? document.body.innerText : "";
  return JSON.stringify({ rows: rows.slice(0, 12), text: t.slice(0, 3000) });
})()
"""

_MAX_TRIES = 8
_RETRY_MS = 800
_SETTLE_MS = 900
# 搜索页一页 30 条；比价只看「按销量」前两页（60 条），够覆盖常见的便宜料，
# 再多也不会更便宜——越往后是几乎没人买的型号。
CARD_PAGE_SIZE = 30
CARD_PAGES = 2

# 点一下「销量」把结果按销量排序（默认是「综合排序」，里面混着贵的料）。
SORT_JS = r"""
(() => {
  for (const el of document.querySelectorAll("div")) {
    if ((el.textContent || "").trim() !== "销量") continue;
    if (!/cursor-pointer/.test((el.className || "").toString())) continue;
    el.click();
    return "1";
  }
  return "0";
})()
"""


def page_js(page: int) -> str:
    """点搜索结果的分页按钮（``page`` 从 1 开始）。"""
    return rf"""
(() => {{
  const want = "{int(page)}";
  for (const a of document.querySelectorAll("a")) {{
    if ((a.textContent || "").trim() !== want) continue;
    if (!/size-\[32px\]/.test((a.className || "").toString())) continue;
    a.click();
    return "1";
  }}
  for (const li of document.querySelectorAll("li")) {{
    if ((li.textContent || "").trim() !== want) continue;
    (li.querySelector("a") || li).click();
    return "1";
  }}
  return "0";
}})()
"""

# 搜索页：整页卡片一次读出来（编号 / 商品 ID / 型号 / 品牌 / 封装 / 类目 / 特征 /
# 价格梯度）。价格梯度就是商城真价，读到它就不必再一颗颗开商品页。
CARDS_JS = r"""
(() => {
  const cards = [];
  const seen = new Set();
  for (const a of document.querySelectorAll("a[href]")) {
    const href = a.getAttribute("href") || "";
    const m = href.match(/item\.szlcsc\.com\/(\d+)\.html/);
    if (!m || seen.has(m[1])) continue;
    let card = a, best = null;
    for (let i = 0; i < 14 && card; i += 1) {
      const t = card.textContent || "";
      if (/C\d{4,}/.test(t)) {
        const labels = Array.from(card.querySelectorAll("label"))
          .filter((l) => /^\d+\+$/.test((l.textContent || "").trim()));
        if (labels.length) { best = card; break; }
        if (!best) best = card;
      }
      card = card.parentElement || null;
    }
    if (!best) continue;
    seen.add(m[1]);
    const tiers = [];
    for (const lab of best.querySelectorAll("label")) {
      const start = (lab.textContent || "").trim();
      if (!/^\d+\+$/.test(start)) continue;
      let price = null;
      for (const cell of Array.from((lab.parentElement || lab).children)) {
        const mm = (cell.textContent || "").trim().match(/^[￥¥](\d+(?:\.\d+)?)$/);
        if (mm) { price = parseFloat(mm[1]); break; }
      }
      if (price) tiers.push([parseInt(start.replace("+", ""), 10), price]);
    }
    const text = (best.textContent || "").replace(/\s+/g, " ").trim();
    const code = (text.match(/编号C\d{4,}/) || [""])[0].replace("编号", "");
    if (!code || !tiers.length) continue;
    cards.push({ pid: m[1], code: code, tiers: tiers, text: text.slice(0, 1200) });
  }
  return JSON.stringify({ cards: cards.slice(0, 40) });
})()
"""


class LcscFetcher(QObject):
    """按 C 编号逐个取立创商城价。

    用法（页面里）::

        fetcher = LcscFetcher(self, cache_path=store.base_dir / CACHE_NAME)
        fetcher.quoteReady.connect(self._on_quote)
        fetcher.start(["C25804", "C8734"])

    ``quoteReady`` 每条返回 :class:`stockloc.lcsc_cny.LcscQuote`（失败时
    ``error`` 非空、``tiers`` 为空）；``finished`` 表示整批走完（或用户点了停）。
    """

    quoteReady = Signal(object)
    finished = Signal()
    statusText = Signal(str)
    progress = Signal(int, int, str)  # 已完成 / 总数 / 当前料号
    # 整页搜索结果：{"query": 关键词, "cards": [{code,pid,tiers,text}, …]}
    cardsReady = Signal(object)

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        web=None,
        cache_path: str | Path | None = None,
        use_cache: bool = True,
    ) -> None:
        super().__init__(parent)
        self._view = web
        self._owns_view = False
        self._codes: list[str] = []
        self._queue: list[str] = []
        self._current = ""
        self._stage = "idle"  # idle / search / item / cards
        self._queries: list[str] = []
        self._qdone = 0
        self._cards: list[dict] = []
        self._page = 1
        self._pages = 0
        self._sorted = True
        self._pid = ""
        self._card_text = ""
        self._detail: dict = {}
        self._tries = 0
        self._cache_path = Path(cache_path) if cache_path else None
        self._cache: dict[str, dict] = {}
        self._use_cache = use_cache
        self._stopped = False
        self._done = 0
        self._total = 0
        self._load_cache()

    # ---------------- 缓存 ----------------
    def _load_cache(self) -> None:
        if self._cache_path is None:
            return
        try:
            data = json.loads(self._cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self._cache = {}
            return
        self._cache = data if isinstance(data, dict) else {}

    def _store_cache(self, quote: LcscQuote) -> None:
        if self._cache_path is None or not quote.ok:
            return
        self._cache[quote.code] = quote.to_dict()
        try:
            self._cache_path.parent.mkdir(parents=True, exist_ok=True)
            text = json.dumps(self._cache, ensure_ascii=False, indent=2) + "\n"
            tmp = self._cache_path.with_name(self._cache_path.name + ".tmp")
            tmp.write_text(text, encoding="utf-8", newline="\n")
            tmp.replace(self._cache_path)
        except OSError:
            pass

    @property
    def is_running(self) -> bool:
        """正在跑（编号查找/读价任意一段）。页面用它在按钮上做「停下」。"""
        return not self._stopped and self._stage != "idle"

    def cached(self, code: str, ttl_days: float = 3) -> LcscQuote | None:
        """``ttl_days`` 内的缓存价：页面打开时先显示它，不必每次重扫。"""
        key = normalize_code(code)
        entry = self._cache.get(key)
        if not isinstance(entry, dict):
            return None
        stamp = str(entry.get("fetched_at") or "")
        try:
            when = datetime.strptime(stamp, "%Y-%m-%d %H:%M")
        except ValueError:
            return None
        if datetime.now() - when > timedelta(days=ttl_days):
            return None
        return LcscQuote.from_dict(entry)

    # ---------------- 浏览器 ----------------
    def _ensure_view(self):
        if self._view is not None:
            return self._view
        if QWebEngineView is not None:
            view = QWebEngineView()
            settings = view.settings()
            if QWebEngineSettings is not None:
                for attr_name in ("JavascriptEnabled", "JavascriptCanOpenWindows"):
                    attr = getattr(QWebEngineSettings.WebAttribute, attr_name, None)
                    if attr is not None:
                        settings.setAttribute(attr, True)
            view.loadFinished.connect(self._on_load_finished)
            self._view = view
            self._owns_view = True
            return view
        if QtWebView2Widget is not None:
            view = self._make_web2()
            if view is not None:
                self._view = view
                self._owns_view = True
                return view
        return None

    def _make_web2(self):
        try:
            base = Path(self._cache_path).parent if self._cache_path else Path.cwd()
            user_dir = base / "webview2_lcsc"
            user_dir.mkdir(parents=True, exist_ok=True)
            view = QtWebView2Widget(
                user_data_folder=str(user_dir),
                handle_new_window=False,
                context_menus=False,
                lazyload=False,
            )
            view.bridge.domContentLoaded.connect(
                lambda: QTimer.singleShot(_SETTLE_MS, self._poll)
            )
            view.bridge.initialization_done.connect(self._web2_init)
        except Exception:
            return None
        self._using_web2 = True
        return view

    def _web2_init(self, ok: bool, message: str) -> None:
        if not ok:
            self.statusText.emit(f"Edge 内核（WebView2）暂不可用：{message}")

    def _on_load_finished(self, ok: bool) -> None:
        if self._stopped or self._stage == "idle":
            return
        if not ok:
            self._fail("立创页面加载失败（检查网络后重试）")
            return
        QTimer.singleShot(_SETTLE_MS, self._poll)

    def _load(self, url: str) -> None:
        view = self._ensure_view()
        if view is None:
            self.statusText.emit(NO_WEB_TEXT)
            self._fail(NO_WEB_TEXT)
            return
        self._tries = 0
        if getattr(self, "_using_web2", False):
            view.load_url(url)
        else:
            view.load(QUrl(url))

    def _run_js(self, script: str, callback) -> None:
        if self._view is None:
            callback(None)
            return
        if getattr(self, "_using_web2", False):
            def done(result) -> None:
                if isinstance(result, dict) and result.get("success"):
                    callback(result.get("result"))
                else:
                    callback(None)

            self._view.evaluate_js("return (" + script + "\n)", done)
        else:
            self._view.page().runJavaScript(script, callback)

    # ---------------- 流程 ----------------
    def start(self, codes: list[str]) -> None:
        """开始取一批；缓存够新的直接回填，不重扫。"""
        todo: list[str] = []
        seen: set[str] = set()
        for raw in codes:
            code = normalize_code(raw)
            if not code or code in seen:
                continue
            seen.add(code)
            cached = self.cached(code) if self._use_cache else None
            if cached is not None:
                self.quoteReady.emit(cached)
                continue
            todo.append(code)
        self._queue = todo
        self._codes = list(todo)
        self._done = 0
        self._total = len(todo)
        self._stopped = False
        if not todo:
            self.finished.emit()
            return
        self._next()

    def search(self, queries: list[str], *, raw: bool = False) -> None:
        """搜一批关键词，把**整页卡片**连同价格梯度交回去（``cardsReady``）。

        这是比价的主路径：一页卡片就有整页候选的商城真价，不用再一颗颗开商品页
        （几十颗要几十秒）。``raw`` 只给测试/调试用：直接把关键词当 URL 片段。
        """
        batch = [str(q or "").strip() for q in queries or []]
        batch = [q for q in batch if q]
        self._queries = batch
        self._qdone = 0
        self._stopped = False
        self._stage = "cards" if batch else "idle"
        if not batch:
            self.finished.emit()
            return
        self._search_next()
        return

    def _poll_cards(self) -> None:
        """（内部）等页面渲染完再读卡片；由 ``_load`` 之后的定时器驱动。"""
        if self._stopped or self._stage != "cards":
            return
        if not self._sorted and self._page == 1:
            self._sort_and_page()
            return
        self._read_page()

    def stop(self) -> None:
        self._stopped = True
        self._codes = []
        self._queue = []
        self._queries = []
        self._stage = "idle"
        self.finished.emit()

    def close(self) -> None:
        self._stopped = True
        self._codes = []
        self._queue = []
        self._queries = []
        self._stage = "idle"
        if self._owns_view and self._view is not None:
            try:
                self._view.deleteLater()
            except Exception:
                pass
        self._view = None

    def _search_next(self) -> None:
        if self._stopped:
            return
        if self._qdone >= len(self._queries):
            self._stage = "idle"
            self.finished.emit()
            return
        query = self._queries[self._qdone]
        self._current = query
        self._cards = []
        self._page = 1
        self._pages = 0
        self._sorted = False
        self.statusText.emit(f"正在搜立创：{query}")
        self.progress.emit(self._qdone, len(self._queries), query)
        self._tries = 0
        self._load(SEARCH_URL.format(code=query.replace(" ", "%20")))

    def _sort_and_page(self) -> None:
        """先把结果切到「销量」排序，再读当前页卡片。"""
        self._run_js(SORT_JS, self._after_sort)

    def _after_sort(self, result) -> None:
        if self._stopped or self._stage != "cards":
            return
        self._sorted = str(result or "").strip() not in ("", "0", "None", "null")
        QTimer.singleShot(_SETTLE_MS, self._read_page)

    def _read_page(self) -> None:
        if self._stopped or self._stage != "cards":
            return
        self._run_js(CARDS_JS, self._on_cards)

    def _on_cards(self, result) -> None:
        if self._stopped or self._stage != "cards":
            return
        data = None
        if isinstance(result, str) and result:
            try:
                data = json.loads(result)
            except ValueError:
                data = None
        cards = (data or {}).get("cards") if isinstance(data, dict) else None
        if not cards:
            if self._pages:
                self._finish_query()  # 第一页有了、这页空着：按已读到的收尾
                return
            self._retry_or_fail("立创搜索页还没有结果（页面没打开、改版或被限流）")
            return
        # 卡片上的价就是商城真价：顺手写进缓存，后面「查立创价」不用再开商品页
        for quote in card_quotes(cards, fetched_at=self._now()):
            self._store_cache(quote)
        self._collect_cards(cards)
        self._pages += 1
        self._tries = 0  # 这一页读到了，下一页重新给满重试次数
        if self._pages >= CARD_PAGES:
            self._finish_query()
            return
        self._page += 1
        self._click_page(retries=3)

    def _click_page(self, retries: int = 3) -> None:
        """点分页按钮；按钮还没渲染出来时重试几次，别把第二页丢了。"""
        if self._stopped or self._stage != "cards":
            return

        def after(result) -> None:
            if self._stopped or self._stage != "cards":
                return
            if str(result or "").strip() in ("1", "2", "li2"):
                QTimer.singleShot(_SETTLE_MS, self._read_page)
                return
            if retries > 0:
                QTimer.singleShot(_RETRY_MS, lambda: self._click_page(retries - 1))
                return
            # 实在点不动：按已读到的这一页收尾
            self.statusText.emit(f"立创第 {self._page} 页点不开，按已读到的收尾")
            self._finish_query()

        self._run_js(page_js(self._page), after)

    def _collect_cards(self, cards) -> None:
        """把这一页的卡片按编号并进 ``self._cards``（同一编号只留第一条）。"""
        seen = {str(card.get("code") or "").upper() for card in self._cards}
        for card in cards:
            code = str(card.get("code") or "").upper()
            if not code or code in seen:
                continue
            seen.add(code)
            self._cards.append(card)

    def _finish_query(self) -> None:
        """一个关键词的（前两页）卡片都读完了：一起交回去，再搜下一个词。"""
        cards = list(self._cards)
        self._cards = []
        if cards:
            self.cardsReady.emit(
                {"query": self._current, "cards": cards, "sorted": self._sorted}
            )
        self._qdone += 1
        self._search_next()

    def _next(self) -> None:
        if self._stopped:
            return
        if not self._codes:
            self._stage = "idle"
            self.finished.emit()
            return
        self._current = self._codes.pop(0)
        self._stage = "search"
        self._pid = ""
        self._card_text = ""
        self._detail = {}
        self.statusText.emit(f"正在读立创商城价：{self._current}")
        self.progress.emit(self._done, self._total, self._current)
        self._load(SEARCH_URL.format(code=self._current))

    def _poll(self) -> None:
        if self._stopped or self._stage not in ("search", "item", "cards"):
            return
        if self._stage == "search":
            self._run_js(PID_JS % json.dumps(self._current), self._on_pid)
        elif self._stage == "cards":
            self._poll_cards()
        else:
            self._run_js(ITEM_JS, self._on_item)

    def _retry_or_fail(self, reason: str) -> None:
        self._tries += 1
        if self._tries <= _MAX_TRIES:
            if self._stage == "cards":
                QTimer.singleShot(_RETRY_MS, self._poll_cards)
            else:
                QTimer.singleShot(_RETRY_MS, self._poll)
            return
        if self._stage == "cards":
            # 一页没搜到不算失败：跳过这个关键词，继续下一个
            self.statusText.emit(f"{reason}：{self._current}")
            self._qdone += 1
            self._search_next()
            return
        self._fail(reason)

    def _fail(self, reason: str) -> None:
        quote = LcscQuote(code=self._current, fetched_at=self._now(), error=reason)
        self.quoteReady.emit(quote)
        self._stage = "idle"
        self._done += 1
        self._next()

    def _on_pid(self, result) -> None:
        if self._stopped or self._stage != "search":
            return
        data = None
        if isinstance(result, str) and result and result != "null":
            try:
                data = json.loads(result)
            except ValueError:
                data = None
        if not data or not data.get("pid"):
            self._retry_or_fail(
                "立创搜索页没找到这颗料（没登录 / 页面没打开 / 改版）"
            )
            return
        self._pid = str(data["pid"])
        self._card_text = str(data.get("text") or "")
        self._stage = "item"
        self._load(ITEM_URL.format(pid=self._pid))

    def _on_item(self, result) -> None:
        if self._stopped or self._stage != "item":
            return
        data = None
        if isinstance(result, str) and result:
            try:
                data = json.loads(result)
            except ValueError:
                data = None
        if not data or not data.get("rows"):
            self._retry_or_fail("立创商品页的价格还没渲染出来")
            return
        self._detail = {
            "rows": data.get("rows") or [],
            "text": str(data.get("text") or ""),
        }
        self._finish_quote()

    def _finish_quote(self) -> None:
        tiers = parse_ladder_rows(self._detail.get("rows") or [])
        source = "item"
        if not tiers:
            # 商品页结构变了时退回搜索卡片的分行文字（那里也有同样一档价格）
            tiers = parse_ladder_lines(self._card_text)
            source = "card"
        if not tiers:
            self._fail("立创页面里没有读到阶梯价（页面可能改版）")
            return
        detail = parse_item_detail(self._detail.get("text", ""))
        moq = int(detail.get("moq") or 0) or int(tiers[0][0])
        quote = LcscQuote(
            code=self._current,
            tiers=tiers,
            moq=moq,
            reel=int(detail.get("reel") or 0),
            stock=int(detail.get("stock") or 0),
            url=ITEM_URL.format(pid=self._pid) if self._pid else "",
            model="",
            fetched_at=self._now(),
            error="",
            source=source,
        )
        self._store_cache(quote)
        self.quoteReady.emit(quote)
        self._stage = "idle"
        self._done += 1
        self._next()

    @staticmethod
    def _now() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M")


__all__ = [
    "CACHE_NAME",
    "CARD_PAGE_SIZE",
    "CARD_PAGES",
    "CARDS_JS",
    "ITEM_JS",
    "LcscFetcher",
    "NO_WEB_TEXT",
    "PID_JS",
    "SORT_JS",
    "page_js",
    "parse_ladder_rows",
]
