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
        self._stage = "idle"  # idle / search / item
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

    def stop(self) -> None:
        self._stopped = True
        self._codes = []
        self._queue = []
        self._stage = "idle"
        self.finished.emit()

    def close(self) -> None:
        self._stopped = True
        self._codes = []
        self._queue = []
        self._stage = "idle"
        if self._owns_view and self._view is not None:
            try:
                self._view.deleteLater()
            except Exception:
                pass
        self._view = None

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
        if self._stopped or self._stage not in ("search", "item"):
            return
        if self._stage == "search":
            self._run_js(PID_JS % json.dumps(self._current), self._on_pid)
        else:
            self._run_js(ITEM_JS, self._on_item)

    def _retry_or_fail(self, reason: str) -> None:
        self._tries += 1
        if self._tries <= _MAX_TRIES:
            QTimer.singleShot(_RETRY_MS, self._poll)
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
    "ITEM_JS",
    "LcscFetcher",
    "NO_WEB_TEXT",
    "PID_JS",
    "parse_ladder_rows",
]
