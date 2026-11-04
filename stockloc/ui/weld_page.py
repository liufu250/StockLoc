"""焊接页：左边是嘉立创焊接辅助 HTML，右边是本机的焊接面板（Qt 原生表格）。

不再往立创页面里插任何节点：每 2 秒只读抓取 BOM 文本，库位、勾选、候选和
缩略图全部画在 Qt 侧栏里。面板里的勾选是唯一的扣库存入口，并单向驱动立创
原生的「已焊接」勾选框（让它自己的划线 / 过滤 / 3D 跟随）。
"""

from __future__ import annotations

import html as _html
import http.server
import json
import re
import sys
import threading
import time
from datetime import datetime
from functools import cmp_to_key, partial
from pathlib import Path
from urllib.parse import quote

from PySide6.QtCore import (
    QEvent,
    QFile,
    QIODevice,
    QModelIndex,
    QObject,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSettings,
    Qt,
    QTimer,
    QUrl,
    QVariantAnimation,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QIcon,
    QImage,
    QKeySequence,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..box_thumb import render_box_thumb
from ..jlc import JlcLookup, JlcPart, compare_rows
from ..store import Slot as StockSlot
from ..store import Store, fmt_qty
from ..weld import (
    InventoryIndex,
    WeldRow,
    compare_recommended,
    norm_token,
    parse_passive_text,
    passive_from_pn,
    pkg_key,
    plain,
    recommend_sorted,
    refs_summary,
    rows_from_pcbdata,
    rows_from_scraped,
    search_hit,
    spec_line,
    tolerance_text,
    value_column,
    voltage_text,
)
from ..weld_state import WeldState, board_key, state_path

try:
    from PySide6.QtWebChannel import QWebChannel
    from PySide6.QtWebEngineCore import QWebEngineSettings
    from PySide6.QtWebEngineWidgets import QWebEngineView
except ImportError:  # 只装了 Essentials 时仍能打开页面，只是不嵌网页
    QWebChannel = None
    QWebEngineSettings = None
    QWebEngineView = None

try:  # Windows 默认用 Edge 内核（WebView2）内嵌渲染，3D 走 GPU；没有就退到 Qt WebEngine
    if sys.platform == "win32":
        from qtwebview2 import QtWebView2Widget
    else:
        QtWebView2Widget = None
except Exception:  # 没装 qtwebview2 或 .NET 运行库加载失败
    QtWebView2Widget = None


# 行文本：表格被 display:none 隐藏后 innerText 不可靠，改成按文本节点拼回文字。
# 直接 textContent 会把相邻的「…C69」「15个器件」「详情」粘成「C6915个器件详情」，
# 位号就拆不开了；这里给每段文本补一个空格，效果等同可见时的 innerText。
_TEXT_HELPERS = r"""
  function clean(s) { return (s || "").replace(/\s+/g, " ").trim(); }
  function textOf(node) {
    var parts = [];
    (function walk(el) {
      for (var n = el.firstChild; n; n = n.nextSibling) {
        if (n.nodeType === 3) {
          if (n.nodeValue && n.nodeValue.trim()) parts.push(n.nodeValue);
        } else if (n.nodeType === 1) {
          var tag = n.tagName;
          if (tag === "SCRIPT" || tag === "STYLE" || tag === "NOSCRIPT") continue;
          if (n.hidden || (n.style && n.style.display === "none")) continue;
          if (n.getAttribute && n.getAttribute("aria-hidden") === "true") continue;
          walk(n);
        }
      }
    })(node);
    return clean(parts.join(" "));
  }
  function keyOf(tr) {
    var cells = [];
    for (var i = 0; i < tr.children.length; i++) {
      cells.push(textOf(tr.children[i]));
    }
    return cells.join("\u0001");
  }
"""

# 只读抓取：读取 BOM 表头和每行文本，不创建 / 修改任何节点。
SCRAPE_JS = (
    "(function () {"
    + _TEXT_HELPERS
    + r"""
  function frameWindows() {
    var list = [window];
    var nodes = document.querySelectorAll("iframe");
    for (var i = 0; i < nodes.length; i++) {
      try { if (nodes[i].contentWindow) list.push(nodes[i].contentWindow); } catch (e) {}
    }
    return list;
  }
  function pcbFrom(w) {
    try {
      var d = w.pcbdata;
      if (!d || !d.bom) return null;
      var layers = (d.footprints || []).map(function (f) { return (f && f.layer) || ""; });
      return {
        bom: d.bom,
        footprints: layers.map(function (l) { return { layer: l }; })
      };
    } catch (e) { return null; }
  }
  function rowOf(tr) {
    var cells = [];
    for (var i = 0; i < tr.children.length; i++) {
      cells.push(textOf(tr.children[i]));
    }
    if (!cells.length) return null;
    var cb = tr.querySelector("input[type=checkbox]");
    return {
      key: cells.join("\u0001"),
      cells: cells,
      checked: !!(cb && cb.checked),
      has_check: !!cb
    };
  }
  function nativeTableFrom(doc) {
    var body = doc.getElementById("founded");
    if (!body) return null;
    var head = doc.getElementById("resizeTable");
    var headers = [];
    if (head) {
      headers = Array.prototype.map.call(
        head.querySelectorAll("thead th"), function (c) { return textOf(c); }
      );
    }
    if (!headers.length) return null;
    var rows = [];
    var trs = body.querySelectorAll("tr");
    for (var i = 0; i < trs.length && rows.length < 800; i++) {
      var row = rowOf(trs[i]);
      if (row) rows.push(row);
    }
    return { headers: headers, rows: rows };
  }
  function tableFrom(doc) {
    var tables = doc.querySelectorAll("table");
    var best = null, bestScore = -1;
    for (var i = 0; i < tables.length; i++) {
      var t = tables[i];
      var text = t.textContent || "";
      var score = 0;
      if (/位号|designator|reference/i.test(text)) score += 4;
      if (/封装|footprint|package/i.test(text)) score += 2;
      if (t.querySelector("input[type=checkbox]")) score += 2;
      if (t.querySelectorAll("tr").length > 2) score += 1;
      if (score > bestScore) { bestScore = score; best = t; }
    }
    if (!best) return null;
    var headerRow = best.querySelector("thead tr") || best.querySelector("tr");
    var headers = headerRow
      ? Array.prototype.map.call(headerRow.children, function (c) { return textOf(c); })
      : [];
    var body = best.querySelectorAll("tbody tr");
    var rows = body.length
      ? Array.prototype.slice.call(body)
      : Array.prototype.slice.call(best.querySelectorAll("tr"), 1);
    var out = [];
    for (var j = 0; j < rows.length && out.length < 800; j++) {
      var row = rowOf(rows[j]);
      if (row) out.push(row);
    }
    return { headers: headers, rows: out };
  }
  // ---- 3D 点选 → 读页面自己的选中行（不改 DOM、不拦页面点击） ----
  function pickRow(tr) {
    var style = tr.getAttribute("style") || "";
    var cls = tr.className || "";
    var selected = /e6f7ff|rgb\(\s*230\s*,\s*247\s*,\s*255\s*\)/i.test(style)
      || /(^|\s)(selected|active)(\s|$)/.test(cls)
      || tr.getAttribute("aria-selected") === "true";
    if (!selected) return "";
    var cells = tr.children;
    for (var c = 1; c < cells.length && c < 3; c++) {
      var p = cells[c].querySelector("p");
      if (!p) continue;
      var spans = p.querySelectorAll("span");
      for (var s = 0; s < spans.length; s++) {
        var text = (spans[s].textContent || "").trim();
        if (/^[A-Za-z]{1,4}\d{1,4}[A-Za-z]?$/.test(text)) return text;
      }
    }
    return "";
  }
  function readPick(doc) {
    var body = doc.getElementById("founded");
    if (!body) return;
    var trs = body.querySelectorAll("tbody tr");
    for (var i = 0; i < trs.length; i++) {
      var ref = pickRow(trs[i]);
      if (ref) {
        window.__weldPicked = { ref: ref, t: Date.now() };
        return;
      }
    }
    // 点空白：明确回传空 ref，电脑端据此收起二级展开/把推荐高亮拉回来
    window.__weldPicked = { ref: "", t: Date.now() };
  }
  function ensurePick(w) {
    try {
      var doc = w.document;
      var canvas = doc.getElementById("smt-engine-canvas")
        || doc.getElementById("physical")
        || doc.querySelector("#te canvas");
      if (!canvas || canvas.__weldPickBound) return;
      canvas.__weldPickBound = true;
      canvas.addEventListener("click", function () {
        // 等页面自己更新选中态（50ms）再读位号
        setTimeout(function () { readPick(doc); }, 50);
      }, true);
    } catch (e) {}
  }
  var windows = frameWindows();
  var pcbdata = null;
  for (var i = 0; i < windows.length; i++) {
    pcbdata = pcbFrom(windows[i]);
    if (pcbdata) break;
  }
  for (var i = 0; i < windows.length; i++) ensurePick(windows[i]);
  var tables = [];
  for (var i = 0; i < windows.length; i++) {
    try {
      var table = nativeTableFrom(windows[i].document) || tableFrom(windows[i].document);
      if (table) tables.push(table);
    } catch (e) {}
  }
  return JSON.stringify({
    pcbdata: pcbdata,
    tables: tables,
    picked: window.__weldPicked || null
  });
})()
"""
)

# 面板 → 页面：滚到那一行；立创本来没选中就点一下它的位号格，选中态交给它自己。
PANEL_FOCUS_JS = (
    "(function (key) {"
    + _TEXT_HELPERS
    + r"""
  var docs = [document];
  var nodes = document.querySelectorAll("iframe");
  for (var i = 0; i < nodes.length; i++) {
    try { if (nodes[i].contentDocument) docs.push(nodes[i].contentDocument); } catch (e) {}
  }
  for (var d = 0; d < docs.length; d++) {
    var body = docs[d].getElementById("founded");
    if (!body) continue;
    var trs = body.querySelectorAll("tr");
    for (var r = 0; r < trs.length; r++) {
      var tr = trs[r];
      if (keyOf(tr) !== key) continue;
      tr.scrollIntoView({ block: "center", inline: "nearest" });
      // 立创自己的行选中态：已经选中就不再点，避免把原生勾选框碰掉
      var active = tr.getAttribute("aria-selected") === "true" ||
        /(^|\s)(selected|active|highlight)(\s|$)/i.test(tr.className || "");
      if (!active) {
        var cell = tr.children[1] || tr.querySelector("td");
        if (cell) cell.click();
      }
      return true;
    }
  }
  return false;
})(__KEY__)
"""
)

# 页面 → 面板：用户点立创某一行时把行 key 回传，面板高亮同一行。只挂事件，不改 DOM。
ROW_FOCUS_JS = (
    "(function () {"
    + _TEXT_HELPERS
    + r"""
  function install(doc) {
    var body = doc.getElementById("founded");
    if (!body || body.__stocklocRowFocus) return;
    body.__stocklocRowFocus = true;
    body.addEventListener("click", function (event) {
      var target = event.target;
      var tr = target && target.closest ? target.closest("tr") : null;
      if (!tr || !body.contains(tr)) return;
      var api = null;
      try { api = window.stockloc || (window.top && window.top.stockloc); } catch (e) {}
      if (api && api.rowFocus) api.rowFocus(keyOf(tr));
    }, true);
  }
  install(document);
  var nodes = document.querySelectorAll("iframe");
  for (var i = 0; i < nodes.length; i++) {
    try { if (nodes[i].contentDocument) install(nodes[i].contentDocument); } catch (e) {}
  }
  return true;
})()
"""
)

# 我们 → 原生：按行 key 找立创原生的「已焊接」勾选框，只点一次，等它重渲染完再补下一个。
WELDED_JS = (
    "(function (payload) {"
    + _TEXT_HELPERS
    + r"""
  var wanted = {};
  for (var i = 0; i < payload.keys.length; i++) {
    if (payload.keys[i]) wanted[payload.keys[i]] = true;
  }
  var want = !!payload.checked;
  var docs = [document];
  var nodes = document.querySelectorAll("iframe");
  for (var i = 0; i < nodes.length; i++) {
    try { if (nodes[i].contentDocument) docs.push(nodes[i].contentDocument); } catch (e) {}
  }
  for (var d = 0; d < docs.length; d++) {
    var body = docs[d].getElementById("founded");
    if (!body) continue;
    var trs = body.querySelectorAll("tr");
    for (var r = 0; r < trs.length; r++) {
      var tr = trs[r];
      var key = keyOf(tr);
      if (!wanted[key]) continue;
      var cb = tr.querySelector("input[type=checkbox]");
      if (!cb || !!cb.checked === want) continue;
      // React 受控勾选框点一次就同步重渲染，一次只点一个，由 Python 隔一拍再点下一个
      cb.click();
      return key;
    }
  }
  return "";
})(__PAYLOAD__)
"""
)

CHANNEL_JS = r"""
(function () {
  if (window.stockloc) return true;
  if (typeof QWebChannel === "undefined" || !window.qt || !qt.webChannelTransport) {
    return false;
  }
  new QWebChannel(qt.webChannelTransport, function (channel) {
    window.stockloc = channel.objects.stockloc;
  });
  return true;
})()
"""

CHANNEL_JS2 = r"""
(function () {
  if (window.stockloc) return true;
  if (!window.qtwebview2 || !window.qtwebview2.api) {
    return false;
  }
  window.stockloc = {
    rowFocus: function (key) {
      window.qtwebview2.api.rowFocus(key);
    }
  };
  return true;
})()
"""

AUTO_3D_JS = r"""
(function () {
  var canvas = document.getElementById("smt-engine-canvas");
  if (canvas && /canvas-mode-3D/.test(canvas.className || "")) return "3d";
  var all = Array.prototype.slice.call(
    document.querySelectorAll('[class*="nav-bar-item"]')
  );
  for (var i = 0; i < all.length; i++) {
    if ((all[i].textContent || "").trim() === "3D") {
      all[i].click();
      return "clicked";
    }
  }
  return "";
})()
"""

# 只留 3D：全部靠我们自己的一个 <style id="stockloc-hide">，不删、不改立创的任何节点。
# 表格只是 display:none 留在 DOM 里，抓取改用 textContent（见 _TEXT_HELPERS）。
HIDE_CSS = (
    "html,body{margin:0!important;padding:0!important;width:100%!important;"
    "height:100%!important;overflow:hidden!important;background:#1b2226!important;}"
    "body *{box-shadow:none!important;}"
    "#smt-ui-container{position:fixed!important;inset:0!important;"
    "width:100vw!important;height:100vh!important;margin:0!important;padding:0!important;"
    "border:0!important;border-radius:0!important;overflow:hidden!important;"
    "background:transparent!important;}"
    "#smt-ui-container>.container_nNYA-{position:absolute!important;inset:0!important;"
    "width:100%!important;height:100%!important;margin:0!important;padding:0!important;"
    "border:0!important;background:transparent!important;display:block!important;}"
    # 顶部蓝色工具栏、返回编辑器那排、左右侧栏（含 BOM 表）、右侧属性栏
    "#smt-ui-container .matchingTools-header_hhS4f,"
    "#smt-ui-container .smt-preview-header-wrap_DzW77,"
    "#smt-ui-container .layout-toggler-box_WWpOg,"
    "#smt-ui-container .layout-toggler-control_MPJjp,"
    "#smt-ui-container .tab_right_qiNq3{display:none!important;}"
    "#smt-ui-container .content_-9EvQ{position:absolute!important;inset:0!important;"
    "width:100%!important;height:100%!important;margin:0!important;padding:0!important;"
    "border:0!important;overflow:hidden!important;display:block!important;"
    "background:transparent!important;}"
    # 3D 容器占满整个 web view，并压到立创的模态遮罩上面
    "#te{position:fixed!important;inset:0!important;width:100vw!important;"
    "height:100vh!important;margin:0!important;padding:0!important;border:0!important;"
    "overflow:hidden!important;background:#1b2226!important;z-index:2147483000!important;}"
    "#te .smt-preview-wrapper_pH8Ip,#te .smt-preview-container_lCawk,"
    "#te .smt-preview-content_N-uis{position:absolute!important;inset:0!important;"
    "width:100%!important;height:100%!important;margin:0!important;padding:0!important;"
    "border:0!important;border-radius:0!important;overflow:hidden!important;"
    "background:#1b2226!important;}"
    # 3D 容器里不允许再出现任何边框 / 圆角 / 阴影
    "#te,#te *{border:0!important;border-radius:0!important;box-shadow:none!important;}"
    "#smt-engine-canvas{display:block!important;border:0!important;"
    "border-radius:0!important;background:transparent!important;}"
    "::-webkit-scrollbar{display:none!important;width:0!important;height:0!important;}"
)

# 降级：3D 画布没能占满时，露出立创原生的 3D/简图工具条（32px），其余仍然隐藏。
HIDE_DEGRADED_EXTRA = (
    "#smt-ui-container .smt-preview-header-wrap_DzW77{display:flex!important;}"
    "#te{top:32px!important;height:calc(100vh - 32px)!important;}"
)

# 每次页面重渲染后调用：只做「style 存在吗？不存在就追加；内容变了才更新」。
HIDE_JS = r"""
(function (css) {
  var changed = false;
  var style = document.getElementById("stockloc-hide");
  if (!style) {
    style = document.createElement("style");
    style.id = "stockloc-hide";
    document.head.appendChild(style);
    changed = true;
  }
  if (style.textContent !== css) {
    style.textContent = css;
    changed = true;
  }
  return changed;
})(__CSS__)
"""

RESIZE_JS = r"""
(function () {
  window.dispatchEvent(new Event("resize"));
  return true;
})()
"""

# 3D / 简图：点立创原生按钮（按钮被隐藏，但 click 仍然有效）
TOGGLE_VIEW_JS = r"""
(function () {
  var canvas = document.getElementById("smt-engine-canvas");
  var is3d = !!(canvas && /canvas-mode-3D/.test(canvas.className || ""));
  var want = is3d ? "简图" : "3D";
  var items = document.querySelectorAll('[class*="nav-bar-item"]');
  for (var i = 0; i < items.length; i++) {
    if ((items[i].textContent || "").trim() === want) {
      items[i].click();
      return is3d ? "简图" : "3D";
    }
  }
  return "";
})()
"""

# 占满自检：画布要覆盖 web view 的绝大部分，否则降级保留原生控件。
FIT_JS = r"""
(function () {
  var canvas = document.getElementById("smt-engine-canvas");
  if (!canvas) return { ok: false, reason: "no-canvas" };
  var b = canvas.getBoundingClientRect();
  var vw = window.innerWidth || 0;
  var vh = window.innerHeight || 0;
  var ok = b.width >= vw * 0.9 && b.height >= vh * 0.6
    && b.width > 100 && b.height > 100;
  return {
    ok: ok,
    width: Math.round(b.width),
    height: Math.round(b.height),
    vw: vw,
    vh: vh,
    mode3d: /canvas-mode-3D/.test(canvas.className || ""),
    reason: ok ? "" : "small-canvas"
  };
})()
"""


def hide_js(degraded: bool = False) -> str:
    """拼出「只留 3D」的注入脚本；CSS 用 json 转义，避免引号问题。"""
    css = HIDE_CSS + (HIDE_DEGRADED_EXTRA if degraded else "")
    return HIDE_JS.replace("__CSS__", json.dumps(css))


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, _format, *_args):
        return  # 静态文件服务不需要日志


NEXT_CONFIRM_TEXT = (
    "将清空本板所有勾选记录；已扣减的库存保留（视为已用掉）。"
    "如需退回库存，请先取消勾选，或在「变动记录」页撤销"
)

EMPTY_TEXT = (
    "在「立创在线」页里用嘉立创网页编辑器扫码登录、打开 PCB，"
    "再打开它的焊接辅助工具，点「导出 → 离线 Html」；"
    "程序会自动接收下载的 HTML，在焊接页左侧清单里列出每行的库位，右侧只显示 3D 图。\n\n"
    "也可以手动导出离线 HTML，再点「打开 HTML…」。"
)

NO_WEB_TEXT = (
    (
        "没有可用的内嵌浏览器（Qt WebEngine），无法打开焊接页。\n\n"
        "请安装完整版 PySide6：pip install PySide6-Addons\n"
        "安装后重新打开程序。"
    )
    if sys.platform == "darwin"
    else (
        "没有可用的内嵌浏览器（qtwebview2 或 Qt WebEngine），无法打开焊接页。\n\n"
        "请安装 qtwebview2：pip install qtwebview2\n"
        "或安装完整版 PySide6：pip install PySide6-Addons\n"
        "安装后重新打开程序。"
    )
)

HAVE_WEBVIEW = QWebEngineView is not None or QtWebView2Widget is not None

# 左侧清单宽度：窗口的 56%（窗口窄于 1024 时 50%），最小 520、最大 1100；
# 拖动分隔条时改，比例存在 QSettings("stockloc","weld")/panel_ratio
PANEL_WIDTH_DEFAULT = 760
PANEL_WIDTH_MIN = 520
PANEL_WIDTH_MAX = 1100
PANEL_RATIO = 0.56
PANEL_RATIO_NARROW = 0.50
WINDOW_MIN = (1024, 640)

STATUS_STYLES = {
    # 状态 → (字色, 浅底色)
    "已焊": ("#197a45", "#e7f7ee"),
    "冲突": ("#c0392b", "#fdecea"),
    "未匹配": ("#7a8497", "#eef1f6"),
    "待焊": ("#2f6fed", "#eaf1ff"),
}
STATUS_TIPS = {
    "已焊": "这一行已焊：勾选的库位已经扣过用量",
    "冲突": "多个库位都有这颗料，勾一个确认从哪盒扣；勾选前不扣库存",
    "未匹配": "没有匹配到本机库位：只有「已焊」标记，不扣库存",
    "待焊": "已匹配到库位，勾选库位即扣库存",
}

CANDIDATE_STYLE = ("#b26a00", "#fff3e0")
ROW_HEIGHT = 34
LINE_H = 16
SLOT_COL_MIN = 200
SLOT_COL_MAX = 340
TIP_WIDTH = 560
SMALL_THUMB = (120, 68)  # 已匹配库位标题行右侧的小盒子图；候选完全不配图
COMPARE_FIELD_W = 76
COMPARE_VALUE_W = 190
COMPARE_ROW_H = 22
COMPARE_FONT_PT = 12
THUMB_SCALE_MODE = Qt.TransformationMode.FastTransformation
REF_COL = 0    # 位号列：悬停看整行对比
NAME_COL = 1   # 参数 · 型号列：悬停看整行对比
FOOT_COL = 2   # 封装
QTY_COL = 3    # 用量
SLOT_COL = 4   # 库位列：悬停看库位图
STATUS_COL = 5  # 状态


def clamp_panel_width(value) -> int:
    """面板宽度夹到可用范围；读不出数字时回默认值。"""
    try:
        width = int(round(float(value)))
    except (TypeError, ValueError):
        return PANEL_WIDTH_DEFAULT
    return max(PANEL_WIDTH_MIN, min(PANEL_WIDTH_MAX, width))


def _status_style(text: str) -> tuple[str, str]:
    """状态文案 → (字色, 底色)；候选 N 单独给橙色。"""
    if text.startswith("候选"):
        return CANDIDATE_STYLE
    return STATUS_STYLES.get(text, STATUS_STYLES["未匹配"])


def _slot_caption(row: WeldRow, slot: StockSlot) -> str:
    """悬停浮层里的库位详情（含盒子缩略图底下的说明）。"""
    qty = f" ×{fmt_qty(slot.qty)}" if slot.qty is not None else " 数量未知"
    lines = [f"{slot.box} {slot.label} · {slot.pn}{qty}"]
    if slot.name:
        lines.append("名称：" + slot.name)
    spec = slot.spec or row.footprint
    if spec:
        lines.append("封装：" + spec)
    if slot.voltage:
        lines.append("耐压：" + slot.voltage)
    if slot.lcsc:
        lines.append("立创编号：" + slot.lcsc)
    if slot.note:
        lines.append("备注：" + slot.note)
    value = plain(row.value)
    model = plain(row.model)
    if value:
        lines.append("参数：" + value)
    if model and model != value:
        lines.append("型号：" + model)
    lines.append(f"位号：{', '.join(row.refs) if row.refs else '—'}　用量：{row.usage}")
    lines.append("勾选＝已焊并从这一格扣用量；双击跳到库位图")
    return "\n".join(lines)


def _want_voltage(row: WeldRow) -> bool:
    """这一行是不是需要耐压的电容（值里有 uF/nF/pF 单位，或封装是 C 开头）。"""
    text = (plain(row.value) + " " + plain(row.model)).lower()
    if re.search(r"\d(?:\.\d+)?\s*(?:uf|nf|pf)\b", text):
        return True
    return bool(re.match(r"^\s*C\d", row.footprint, re.IGNORECASE))


def _diff_marks(row: WeldRow, slot: StockSlot) -> set[str]:
    """和本行需求对不上的字段：封装不同 / 值不同 / 耐压缺失（橙色标出）。"""
    marks: set[str] = set()
    row_pkg = pkg_key(row.footprint)
    slot_pkg = pkg_key(slot.spec)
    if row_pkg and slot_pkg and row_pkg != slot_pkg:
        marks.add("spec")
    want = norm_token(plain(row.value))
    model = norm_token(plain(row.model))
    have = norm_token(plain(slot.pn))
    if have:
        same = want and (want == have or want in have or have in want)
        if not same and model and (model == have or model in have or have in model):
            same = True
        if not same:
            marks.add("value")
    if _want_voltage(row) and not slot.voltage:
        marks.add("voltage")
    return marks


def _reason_html(why: str, matched: bool) -> str:
    if why:
        warn = "不同" in why or "未登记" in why or "缺失" in why
        color = "#c26a00" if warn else "#7a8497"
        return f'理由：<span style="color:{color};">{_html.escape(why)}</span>'
    if matched:
        return "理由：<span style='color:#197a45;'>本行匹配库位</span>"
    return "理由：—"


def _cell_text(value: str) -> str:
    """对比表里没有值的统一显示 —，不留空。"""
    text = (plain(value) or "").strip()
    if text in ("", "-", "--", "—", "–", "－"):
        return "—"
    return text


def _field_diff(left: str, right: str) -> bool:
    """两边都有实值且不一样才算不一致；缺数据不标橙（耐压缺失另判）。"""
    if not left.strip() or not right.strip():
        return False
    return norm_token(left) != norm_token(right)


def _row_diff(name: str, need: str, cand: str) -> bool:
    """嘉立创对比行：两边都有值且不同才标橙；耐压缺失单独算问题。"""
    if need == "—" or cand == "—":
        return name == "耐压" and need != "—"
    return norm_token(need) != norm_token(cand)


def _block_fields(
    row: WeldRow, slot: StockSlot
) -> list[tuple[str, str, str, bool]]:
    """对比表 10 行：字段 / 本行需求 / 候选 / 是否整行标橙。"""
    marks = _diff_marks(row, slot)
    model = plain(row.model) or plain(row.value)
    return [
        ("位号", ", ".join(row.refs) or "—", "—", False),
        ("用量", f"{row.usage} 个", "—", False),
        ("型号", _cell_text(model), _cell_text(slot.pn), "value" in marks),
        (
            "参数",
            _cell_text(row.value),
            _cell_text(slot.name),
            _field_diff(plain(row.value), plain(slot.name)),
        ),
        ("封装", _cell_text(row.footprint), _cell_text(slot.spec), "spec" in marks),
        ("耐压", "—", _cell_text(slot.voltage), "voltage" in marks),
        ("容差", "—", "—", False),
        ("介质", "—", "—", False),
        ("立创编号", "—", _cell_text(slot.lcsc), False),
        ("备注", "—", _cell_text(slot.note), False),
    ]


def _row_status(row: WeldRow, token: str, welded: set[str]) -> str:
    if token in welded:
        return "已焊"
    if not row.slots:
        return f"候选 {len(row.suggestions)}" if row.suggestions else "未匹配"
    if len(row.slots) > 1:
        return "冲突"
    return "待焊"


def _search_icon(color: str = "#9aa3b2") -> QIcon:
    """放大镜图标：直接画，不依赖外部图片资源。"""
    pix = QPixmap(16, 16)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(color), 1.6))
    painter.drawEllipse(QPointF(6.6, 6.6), 4.1, 4.1)
    painter.drawLine(QPointF(9.7, 9.7), QPointF(13.4, 13.4))
    painter.end()
    return QIcon(pix)


class _LinkLabel(QLabel):
    """候选库位：可点击的文字，点击即确认改用这个库位。"""

    clicked = Signal()

    def __init__(self, text: str, parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet("color:#b26a00;background:transparent;")

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class _PickLabel(QLabel):
    """库位文字：点文字也能勾选/取消，不用精确点 14px 的小方框。"""

    clicked = Signal()

    def __init__(self, text: str, parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setWordWrap(True)
        self.setStyleSheet("color:#3d4657;background:transparent;")
        self._hover = False

    def enterEvent(self, event) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:
        if self._hover:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#eef4ff"))
            painter.drawRoundedRect(self.rect(), 4, 4)
            painter.end()
        super().paintEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class _RowCell(QWidget):
    """表格里的格子容器：自己画行底色（悬停 / 选中 / 斑马纹），
    这样勾选框和候选链接压在上面也不会把整行高亮盖掉。"""

    def __init__(self, panel: "WeldPanel", row_index: int):
        super().__init__()
        self.panel = panel
        self.row_index = row_index
        self.setAutoFillBackground(False)
        self.setMouseTracking(True)

    def paintEvent(self, event) -> None:
        panel = self.panel
        if panel is None:
            return
        painter = QPainter(self)
        bg = panel._row_bg(self.row_index)
        if bg is not None:
            painter.fillRect(self.rect(), bg)
        if panel._flash_row == self.row_index:
            # 3D 反向联动：600ms 的强调底色（#2f6fed 12%）
            painter.fillRect(self.rect(), QColor(47, 111, 237, 31))
        painter.end()
        super().paintEvent(event)


class _WeldTable(QTableWidget):
    """滚轮按行高 3 倍滚动；滚动前由面板的 eventFilter 收起浮层。"""

    def wheelEvent(self, event) -> None:
        steps = event.angleDelta().y() / 120.0
        bar = self.verticalScrollBar()
        if steps and bar.maximum() > bar.minimum():
            bar.setValue(bar.value() - int(round(steps * ROW_HEIGHT * 3)))
            event.accept()
            return
        super().wheelEvent(event)


class _WeldDelegate(QStyledItemDelegate):
    """表格自绘：整行底色、悬停、选中左侧 3px 竖条、状态胶囊。"""

    def __init__(self, panel: "WeldPanel"):
        super().__init__(panel)
        self.panel = panel

    def paint(self, painter, option, index) -> None:
        row, col = index.row(), index.column()
        rect = option.rect
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        if selected:
            painter.fillRect(rect, QColor("#e8f0ff"))
        elif row == self.panel._hover_row:
            painter.fillRect(rect, QColor("#f5f8fd"))
        elif row % 2:
            painter.fillRect(rect, QColor("#fbfcfe"))
        if selected and col == REF_COL:
            painter.fillRect(
                QRect(rect.left(), rect.top(), 3, rect.height()), QColor("#2f6fed")
            )
        if col == STATUS_COL:
            if getattr(self.panel, "_status_icon_only", False):
                text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
                fg, _bg = _status_style(text)
                painter.save()
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(fg))
                painter.drawEllipse(
                    QRectF(rect.center().x() - 4, rect.center().y() - 4, 8, 8)
                )
                painter.restore()
                return
            self._paint_pill(painter, rect, option, index)
            return
        if col in (REF_COL, NAME_COL, FOOT_COL, QTY_COL):
            text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
            metrics = option.fontMetrics
            text = metrics.elidedText(
                text, Qt.TextElideMode.ElideRight, max(10, rect.width() - 16)
            )
            color = {
                REF_COL: "#1b2331",
                NAME_COL: "#55607a",
                FOOT_COL: "#7a8497",
                QTY_COL: "#7a8497",
            }[col]
            painter.setPen(QColor(color))
            painter.drawText(
                rect.adjusted(8, 0, -8, 0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                text,
            )

    @staticmethod
    def _paint_pill(painter, rect: QRect, option, index) -> None:
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        if not text:
            return
        fg, bg = _status_style(text)
        font = QFont(option.font)
        font.setPointSizeF(max(8.0, font.pointSizeF() - 0.5))
        metrics = QFontMetrics(font)
        width = min(rect.width() - 8, metrics.horizontalAdvance(text) + 18)
        height = 20
        x = rect.left() + (rect.width() - width) // 2
        y = rect.top() + (rect.height() - height) // 2
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(bg))
        painter.drawRoundedRect(QRectF(x, y, width, height), 8, 8)
        painter.setFont(font)
        painter.setPen(QColor(fg))
        painter.drawText(QRect(x, y, width, height), Qt.AlignmentFlag.AlignCenter, text)
        painter.restore()


class _CompareRow:
    """对比表的一行：字段 / 本行需求 / 候选；两边对不上时整行标橙。"""

    def __init__(
        self,
        font: QFont,
        name: str,
        need: str,
        cand: str,
        diff: bool,
        bg: str,
    ):
        self.name = name
        self.need_text = need
        self.cand_text = cand
        self.diff = bool(diff)
        self.widget = QWidget()
        self.widget.setObjectName("weldCompareRow")
        self.widget.setAutoFillBackground(True)
        self.widget.setProperty("diff", self.diff)
        palette = self.widget.palette()
        palette.setColor(QPalette.ColorRole.Window, QColor(bg))
        self.widget.setPalette(palette)
        self.widget.setFixedHeight(COMPARE_ROW_H)
        line = QHBoxLayout(self.widget)
        line.setContentsMargins(2, 0, 2, 0)
        line.setSpacing(0)
        self.name_label = QLabel(name)
        self.name_label.setFont(font)
        self.name_label.setFixedWidth(COMPARE_FIELD_W - 2)
        self.need_label = QLabel(self._elide(need, font))
        self.need_label.setFont(font)
        self.need_label.setFixedWidth(COMPARE_VALUE_W)
        self.cand_label = QLabel(self._elide(cand, font))
        self.cand_label.setFont(font)
        self.cand_label.setFixedWidth(COMPARE_VALUE_W)
        name_color = QColor("#c26a00" if diff else "#6b7280")
        value_color = QColor("#c26a00" if diff else "#1b2331")
        for label, color in (
            (self.name_label, name_color),
            (self.need_label, value_color),
            (self.cand_label, value_color),
        ):
            label.setAlignment(
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
            )
            label_palette = label.palette()
            label_palette.setColor(QPalette.ColorRole.WindowText, color)
            label.setPalette(label_palette)
        line.addWidget(self.name_label)
        line.addWidget(self.need_label)
        line.addWidget(self.cand_label)
        line.addStretch(1)

    @staticmethod
    def _elide(text: str, font: QFont) -> str:
        return QFontMetrics(font).elidedText(
            text, Qt.TextElideMode.ElideRight, COMPARE_VALUE_W - 6
        )


class _BlockSpec:
    """一个对比块要显示的全部内容（不含控件，方便先算好再一拍画出来）。"""

    def __init__(
        self,
        slot: StockSlot,
        title: str,
        fields: list[tuple[str, str, str, bool]],
        reason: str,
        matched: bool,
        pixmap: QPixmap | None = None,
        note: str = "",
        hint: str = "",
        retry_key: str = "",
        retry=None,
        token: str = "",
        active: bool = False,
        show_action: bool = False,
        on_use=None,
    ):
        self.slot = slot
        self.title = title
        self.fields = fields
        self.reason = reason
        self.matched = matched
        self.pixmap = pixmap
        self.note = note
        self.hint = hint
        self.retry_key = retry_key
        self.retry = retry
        self.token = token
        self.active = active
        self.show_action = show_action
        self.on_use = on_use


class _CompareBlock:
    """一个库位 / 候选的对比卡：标题 + 字段对比表 + 理由。

    候选完全不配图；已匹配库位在标题右侧带一张 120×68 的小盒子图。
    """

    def __init__(self, spec: _BlockSpec, with_rows: bool = True):
        self.spec = spec
        self.slot = spec.slot
        self.matched = spec.matched
        self.pixmap = spec.pixmap
        self.rows: list[_CompareRow] = []
        self.built = False
        self.note_label: QLabel | None = None
        self.hint_label: QLabel | None = None
        self._font = QFont()
        self._font.setPointSize(COMPARE_FONT_PT)

        self.widget = QWidget()
        self.widget.setObjectName("weldCompareBlock")
        self.widget.setAutoFillBackground(True)
        block_palette = self.widget.palette()
        block_palette.setColor(QPalette.ColorRole.Window, QColor("#ffffff"))
        self.widget.setPalette(block_palette)
        self._layout = QVBoxLayout(self.widget)
        self._layout.setContentsMargins(8, 7, 8, 8)
        self._layout.setSpacing(2)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(8)
        self.title_label = QLabel("<b>" + _html.escape(spec.title) + "</b>")
        self.title_label.setFont(self._font)
        self.title_label.setTextFormat(Qt.TextFormat.RichText)
        self.title_label.setWordWrap(True)
        head.addWidget(self.title_label, 1)
        self.active_label = QLabel("✓ 正在用这个")
        self.active_label.setFont(self._font)
        self.active_label.setStyleSheet(
            "color:#197a45;background:transparent;font-weight:600;"
        )
        self.active_label.setVisible(False)
        self.use_btn = QPushButton("用这个")
        self.use_btn.setObjectName("weldUseSlot")
        self.use_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.use_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.use_btn.setFixedHeight(24)
        self.use_btn.setStyleSheet(
            "QPushButton#weldUseSlot{background:#2f6fed;color:#ffffff;border:0;"
            "border-radius:6px;padding:0 10px;font-size:12px;}"
            "QPushButton#weldUseSlot:hover{background:#255ec9;}"
        )
        if spec.on_use is not None:
            self.use_btn.clicked.connect(lambda: spec.on_use())
        head.addWidget(self.active_label, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addWidget(self.use_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.thumb: QLabel | None = None
        if spec.matched:
            self.thumb = QLabel()
            self.thumb.setObjectName("weldCompareThumb")
            self.thumb.setFixedSize(*SMALL_THUMB)
            self.thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.thumb.setStyleSheet("background:#eef2f8;border-radius:6px;")
            if spec.pixmap is not None:
                self.thumb.setPixmap(spec.pixmap)
            head.addWidget(self.thumb, 0, Qt.AlignmentFlag.AlignTop)
        self._layout.addLayout(head)

        self.reason = QLabel()
        small = QFont(self._font)
        small.setPointSize(max(8, COMPARE_FONT_PT - 3))
        self.reason.setFont(small)
        self.reason.setTextFormat(Qt.TextFormat.RichText)
        self.reason.setWordWrap(True)

        if with_rows:
            self.build_rows()
        self.set_active(spec.active)

    def set_active(self, active: bool) -> None:
        """「用这个」↔「✓ 正在用这个」，只动标题行，不重建表格。"""
        self.active = bool(active)
        show = bool(self.spec.show_action)
        self.active_label.setVisible(show and self.active)
        self.use_btn.setVisible(show and not self.active)

    def build_rows(self) -> None:
        """字段表下一拍补：浮层先带着标题出现，不等 10 行控件建完。"""
        if self.built:
            return
        for index, (name, need, cand, diff) in enumerate(self.spec.fields):
            row = _CompareRow(
                self._font,
                name,
                need,
                cand,
                diff,
                "#fafbfc" if index % 2 else "#ffffff",
            )
            self.rows.append(row)
            self._layout.addWidget(row.widget)
        self.reason.setText(_reason_html(self.spec.reason, self.spec.matched))
        self._layout.addWidget(self.reason)
        small = self.reason.font()
        self.note_label: QLabel | None = None
        self.hint_label: QLabel | None = None
        if self.spec.note:
            note = QLabel(
                f'<span style="color:#8b95a7;">{_html.escape(self.spec.note)}</span>'
            )
            note.setTextFormat(Qt.TextFormat.RichText)
            note.setFont(small)
            note.setWordWrap(True)
            self.note_label = note
            self._layout.addWidget(note)
        if self.spec.hint:
            if self.spec.retry:
                hint = QLabel(
                    '<span style="color:#8b95a7;">'
                    f'{_html.escape(self.spec.hint)}（'
                    '<a href="retry" style="color:#6b7280;">点这里重试</a>）</span>'
                )
                hint.setTextFormat(Qt.TextFormat.RichText)
                hint.linkActivated.connect(
                    lambda _=None: self.spec.retry(self.spec.retry_key)
                )
            else:
                hint = QLabel(
                    f'<span style="color:#8b95a7;">'
                    f"{_html.escape(self.spec.hint)}</span>"
                )
                hint.setTextFormat(Qt.TextFormat.RichText)
            hint.setFont(small)
            hint.setWordWrap(True)
            self.hint_label = hint
            self._layout.addWidget(hint)
        self.built = True


class _ThumbTip(QWidget):
    """面板里的浮层覆盖层（子控件，不是独立窗口）。

    没有 HWND 就不会有 setGeometry / 任务栏 / Alt-Tab 问题；显示就是 show()，
    没有淡入淡出。鼠标停在浮层上可滚动，移出浮层和源单元格才收起。
    """

    def __init__(self, panel: "WeldPanel"):
        super().__init__(panel)
        self.panel = panel
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setObjectName("weldThumbTip")
        self._pos = QPoint()
        self.blocks: list[_CompareBlock] = []

        self.body = QWidget()
        self.body.setObjectName("weldTipBody")
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(6)
        self.body_layout.addStretch(1)

        self.scroll = QScrollArea()
        self.scroll.setObjectName("weldTipScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.scroll.setWidget(self.body)
        self.body.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.setSpacing(8)
        layout.addWidget(self.scroll)

        self.setStyleSheet(
            "#weldThumbTip{background:#ffffff;border:1px solid #dfe5ef;border-radius:10px;}"
            "QScrollArea{background:transparent;border:0;}"
            "QScrollBar:vertical{width:6px;background:transparent;margin:0;}"
            "QScrollBar::handle:vertical{background:#d8dee9;border-radius:3px;"
            "min-height:24px;}"
            "QScrollBar::handle:vertical:hover{background:#c3ccdb;}"
            "QScrollBar::add-line,QScrollBar::sub-line{height:0;}"
            "QScrollBar::add-page,QScrollBar::sub-page{background:transparent;}"
        )

    # ---------------- 内容 ----------------
    def clear_rows(self) -> None:
        for index in reversed(range(self.body_layout.count())):
            item = self.body_layout.itemAt(index)
            widget = item.widget()
            if widget is not None:
                self.body_layout.takeAt(index)
                widget.hide()
                widget.deleteLater()
        self.blocks = []

    def show_first(self, specs: list[_BlockSpec], pos: QPoint) -> None:
        """先把第一块的标题贴出来（浮层立刻可见），字段表下一拍补。"""
        self._pos = pos
        self.clear_rows()
        if specs:
            self._add_block(specs[0], with_rows=False)
        else:
            note = QLabel("没有匹配到本机库位，也没有候选。")
            note.setWordWrap(True)
            note.setFixedWidth(TIP_WIDTH - 24)
            note.setStyleSheet("color:#8b95a7;background:transparent;")
            self.body_layout.insertWidget(self.body_layout.count() - 1, note)
        self.scroll.verticalScrollBar().setValue(0)
        self.relayout()
        self.raise_()
        self.show()

    def show_rest(self, specs: list[_BlockSpec]) -> None:
        for spec in specs:
            self._add_block(spec)
        self.relayout()

    def update_active(self, token: str, key: tuple[int, int, int]) -> None:
        for block in self.blocks:
            if not block.matched or block.spec.token != token:
                continue
            block_key = (block.slot.box_id, block.slot.row, block.slot.col)
            block.set_active(block_key == key)

    def _add_block(self, spec: _BlockSpec, with_rows: bool = True) -> None:
        block = _CompareBlock(spec, with_rows=with_rows)
        self.blocks.append(block)
        self.body_layout.insertWidget(self.body_layout.count() - 1, block.widget)

    def relayout(self) -> None:
        width = TIP_WIDTH
        self.scroll.setFixedWidth(width - 24)
        self.body_layout.activate()
        self.body.adjustSize()
        content = self.body.sizeHint().height()
        panel = self.panel
        screen = QGuiApplication.screenAt(self._pos) or QGuiApplication.primaryScreen()
        screen_h = screen.availableGeometry().height() if screen else 900
        max_h = max(120, min(panel.height() - 12, int(screen_h * 0.6)))
        scroll_h = max(40, min(content, max_h - 22))
        self.scroll.setFixedHeight(scroll_h)
        self.resize(width, min(max_h, 10 + scroll_h + 12))
        self._place()

    def _place(self) -> None:
        """在面板内部找位置：优先右下，放不下就翻到左边 / 上边，不越出面板。"""
        panel = self.panel
        point = panel.mapFromGlobal(self._pos)
        width, height = self.width(), self.height()
        x = point.x() + 16
        if x + width > panel.width() - 6:
            x = point.x() - width - 16
        x = max(6, min(x, max(6, panel.width() - width - 6)))
        y = point.y() + 14
        if y + height > panel.height() - 6:
            y = point.y() - height - 14
        y = max(6, min(y, max(6, panel.height() - height - 6)))
        self.move(x, y)

    def move_at(self, pos: QPoint) -> None:
        self._pos = pos
        self._place()

    def leaveEvent(self, event) -> None:
        self.panel._maybe_hide_tip(from_tip=True)
        super().leaveEvent(event)


class _Segmented(QFrame):
    """推荐 / 搜索分段控件（页面内工具条，不碰菜单栏）。"""

    changed = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("weldSegBox")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(2)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: dict[str, QPushButton] = {}
        for index, (key, text) in enumerate((("recommend", "推荐"), ("search", "搜索"))):
            button = QPushButton(text)
            button.setObjectName("weldSeg")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.group.addButton(button, index)
            self.buttons[key] = button
            layout.addWidget(button)
        self.buttons["recommend"].setChecked(True)
        self.group.idClicked.connect(self._clicked)

    def _clicked(self, index: int) -> None:
        self.changed.emit("recommend" if index == 0 else "search")

    def mode(self) -> str:
        return "recommend" if self.buttons["recommend"].isChecked() else "search"

    def set_mode(self, mode: str) -> None:
        self.buttons["recommend" if mode == "recommend" else "search"].setChecked(True)


class _ActiveBarDelegate(QStyledItemDelegate):
    """二级表格：活动库位行左侧 2.5px 蓝条。"""

    def paint(self, painter, option, index) -> None:
        if index.column() == 0 and index.data(Qt.ItemDataRole.UserRole) == "active":
            rect = option.rect
            painter.fillRect(
                QRectF(rect.left(), rect.top(), 2.5, rect.height()),
                QColor("#2f6fed"),
            )
        super().paint(painter, option, index)


def _same_spec(name: str, left: str, right: str) -> bool:
    """两个规格值是否算一致：值/封装/耐压按语义比，其它按紧凑文本。"""
    left = (left or "").strip()
    right = (right or "").strip()
    if not left or not right or left == "—" or right == "—":
        return True
    if name == "封装":
        lkey, rkey = pkg_key(left), pkg_key(right)
        if lkey and rkey:
            return lkey == rkey
    if name == "耐压":
        lv, rv = voltage_text(left), voltage_text(right)
        if lv and rv:
            return lv == rv
    if name in ("容值", "阻值", "感值", "参数", "型号"):
        lp = parse_passive_text(left) or passive_from_pn(left)
        rp = parse_passive_text(right) or passive_from_pn(right)
        if lp and rp and lp[0] == rp[0]:
            return abs(lp[1] - rp[1]) <= max(abs(lp[1]) * 5e-4, 1e-15)
    return norm_token(left) == norm_token(right)


class _SlotTable(QTableWidget):
    """卡片/二级展开共用的 6 列库位表：需求 + 每个匹配库位一行。"""

    slotChosen = Signal(int, int, int)
    locateRequested = Signal(int, int, int)
    slotHovered = Signal(object, QPoint)
    hoverLeft = Signal()
    collapseRequested = Signal()

    HEADERS = ("库位", "容值", "耐压", "封装", "精度", "库存")

    def __init__(self, parent: QWidget | None = None):
        super().__init__(0, 6, parent)
        self._slots: list[StockSlot] = []
        self._active = None
        self._row = None
        self.setObjectName("weldSlotTable")
        self.verticalHeader().setVisible(False)
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setItemDelegate(_ActiveBarDelegate(self))
        header = self.horizontalHeader()
        header.setHighlightSections(False)
        header.setSectionsClickable(False)
        header.setMinimumSectionSize(40)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col, width in ((1, 72), (2, 56), (3, 56), (4, 52), (5, 56)):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
            self.setColumnWidth(col, width)
        self.cellClicked.connect(self._clicked)
        self.cellDoubleClicked.connect(self._double_clicked)

    def _row_height(self) -> int:
        return max(24, self.fontMetrics().height() + 8)

    def set_group(
        self,
        row: WeldRow,
        slots: list[StockSlot],
        active_key: tuple[int, int, int] | None,
    ) -> None:
        self._row = row
        self._slots = list(slots)
        self._active = active_key
        self.clearContents()
        self.setRowCount(1 + len(self._slots))
        value_name = value_column(row)
        self.setHorizontalHeaderLabels(
            ("库位", value_name, "耐压", "封装", "精度", "库存")
        )
        demand = [
            "需求",
            _cell_text(row.value or row.model),
            _cell_text(voltage_text(row.value, row.model)),
            _cell_text(row.footprint),
            _cell_text(tolerance_text(row.value, row.model)),
            f"{row.usage} 颗",
        ]
        self._set_line(0, demand, demand=True)
        for index, slot in enumerate(self._slots, start=1):
            values = [
                f"{slot.box} {slot.label}",
                _cell_text(slot.pn or slot.name),
                _cell_text(slot.voltage or voltage_text(slot.pn, slot.name)),
                _cell_text(slot.spec),
                _cell_text(tolerance_text(slot.pn, slot.name, slot.note)),
                "—" if slot.qty is None else fmt_qty(slot.qty),
            ]
            active = active_key == (slot.box_id, slot.row, slot.col)
            self._set_line(index, values, active=active, demand_values=demand)
        row_h = self._row_height()
        for index in range(self.rowCount()):
            self.setRowHeight(index, row_h)
        self.horizontalHeader().setFixedHeight(max(24, self.fontMetrics().height() + 6))
        height = (
            self.horizontalHeader().height()
            + row_h * self.rowCount()
            + 2 * self.frameWidth()
            + 2
        )
        self.setFixedHeight(min(height, row_h * 9 + 30))
        self.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
            if self.rowCount() > 9
            else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )

    def _set_line(
        self,
        index: int,
        values: list[str],
        *,
        demand: bool = False,
        active: bool = False,
        demand_values: list[str] | None = None,
    ) -> None:
        header = self.horizontalHeaderItem(1)
        name = header.text() if header else "容值"
        self.setVerticalHeaderItem(index, QTableWidgetItem(""))
        for col, text in enumerate(values):
            item = QTableWidgetItem(text)
            item.setTextAlignment(
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
            )
            if demand:
                item.setBackground(QColor("#f6f7f9"))
                item.setForeground(QColor("#7a8497"))
                font = item.font()
                font.setBold(True)
                item.setFont(font)
            elif active:
                item.setBackground(QColor("#eef4ff"))
            if active and col == 0:
                item.setData(Qt.ItemDataRole.UserRole, "active")
                item.setForeground(QColor("#2f6fed"))
                font = item.font()
                font.setBold(True)
                item.setFont(font)
            if (
                not demand
                and demand_values is not None
                and col in (1, 2, 3, 4)
            ):
                if not _same_spec(name if col == 1 else self.HEADERS[col], demand_values[col], text):
                    item.setForeground(QColor("#d97706"))
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
            self.setItem(index, col, item)

    def _slot_at_row(self, row: int) -> StockSlot | None:
        if row <= 0 or row - 1 >= len(self._slots):
            return None
        return self._slots[row - 1]

    def _clicked(self, row: int, _col: int) -> None:
        slot = self._slot_at_row(row)
        if slot is not None:
            self.slotChosen.emit(slot.box_id, slot.row, slot.col)

    def _double_clicked(self, row: int, _col: int) -> None:
        slot = self._slot_at_row(row)
        if slot is not None:
            self.locateRequested.emit(slot.box_id, slot.row, slot.col)

    def mouseMoveEvent(self, event) -> None:
        index = self.indexAt(event.position().toPoint())
        slot = self._slot_at_row(index.row()) if index.isValid() else None
        if slot is not None:
            self.slotHovered.emit(slot, event.globalPosition().toPoint())
        else:
            self.hoverLeft.emit()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        self.hoverLeft.emit()
        super().leaveEvent(event)


class _RecommendCard(QFrame):
    """推荐模式：一组一张卡。"""

    complete = Signal(str)
    skip = Signal(str)
    slotChosen = Signal(str, int, int, int)
    locateRequested = Signal(int, int, int)
    slotHovered = Signal(object, QPoint)
    hoverLeft = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("weldCard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self._row: WeldRow | None = None
        self._token = ""
        self._refs_full = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(6)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)
        self.value = QLabel("—")
        self.value.setObjectName("weldCardTitle")
        self.count = QLabel("")
        self.count.setObjectName("weldCardCount")
        self.count.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        title_row.addWidget(self.value)
        title_row.addStretch(1)
        title_row.addWidget(self.count)

        self.spec = QLabel("")
        self.spec.setObjectName("weldCardSpec")
        self.spec.setWordWrap(True)
        self.refs = QLabel("")
        self.refs.setObjectName("weldCardRefs")
        self.refs.setWordWrap(True)
        self.refs_more = _LinkLabel("展开全部")
        self.refs_more.setObjectName("weldCardMore")
        self.refs_more.clicked.connect(self._toggle_refs)
        refs_row = QHBoxLayout()
        refs_row.setContentsMargins(0, 0, 0, 0)
        refs_row.setSpacing(6)
        refs_row.addWidget(self.refs, 1)
        refs_row.addWidget(self.refs_more, 0, Qt.AlignmentFlag.AlignTop)

        self.table = _SlotTable(self)
        self.table.slotChosen.connect(
            lambda box, row, col: self.slotChosen.emit(self._token, box, row, col)
        )
        self.table.locateRequested.connect(self.locateRequested)
        self.table.slotHovered.connect(self.slotHovered)
        self.table.hoverLeft.connect(self.hoverLeft)

        self.hint = QLabel("")
        self.hint.setObjectName("weldCardHint")
        self.hint.setWordWrap(True)
        self.hint.hide()

        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 4, 0, 0)
        buttons.setSpacing(8)
        self.primary = QPushButton("")
        self.primary.setObjectName("weldCardPrimary")
        self.primary.setCursor(Qt.CursorShape.PointingHandCursor)
        self.primary.setMinimumHeight(34)
        self.primary.clicked.connect(
            lambda: self._row is not None and self.complete.emit(self._token)
        )
        self.skip_btn = QPushButton("跳过")
        self.skip_btn.setObjectName("weldCardSkip")
        self.skip_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.skip_btn.setMinimumHeight(34)
        self.skip_btn.clicked.connect(
            lambda: self._row is not None and self.skip.emit(self._token)
        )
        buttons.addWidget(self.primary, 1)
        buttons.addWidget(self.skip_btn)

        layout.addLayout(title_row)
        layout.addWidget(self.spec)
        layout.addLayout(refs_row)
        layout.addWidget(self.hint)
        layout.addSpacing(2)
        layout.addWidget(self.table)
        layout.addLayout(buttons)
        layout.addStretch(1)

    def _toggle_refs(self) -> None:
        self._refs_full = not self._refs_full
        self._render_refs()

    def _render_refs(self) -> None:
        if self._row is None:
            return
        if self._refs_full:
            self.refs.setText(" ".join(self._row.refs) or "（无位号）")
            self.refs_more.setText("收起")
        else:
            self.refs.setText(refs_summary(self._row, keep=8))
            more = len(self._row.refs) > 8
            self.refs_more.setVisible(more)
            self.refs_more.setText("展开全部")

    def set_group(self, row: WeldRow, token: str, active_key) -> None:
        self._row = row
        self._token = token
        self._refs_full = False
        self.value.setText(row.value.strip() or row.model.strip() or "（无位号）")
        self.count.setText(f"{row.usage} 颗")
        self.spec.setText(spec_line(row) or "—")
        self._render_refs()
        self.table.set_group(row, row.slots, active_key)
        self.hint.setVisible(not row.slots)
        if not row.slots:
            if row.suggestions:
                self.hint.setText(
                    f"没有匹配库位，下面有 {len(row.suggestions)} 个候选；"
                    "去「搜索」里确认一个再扣。"
                )
            else:
                self.hint.setText("没有匹配库位，也没有候选；只能跳过这一组。")
        self.primary.setEnabled(bool(row.slots))
        self.primary.setText(
            f"扣 {row.usage} 个并标记这组已焊"
            if row.slots
            else "没有可扣的库位"
        )
        self.primary.setToolTip(
            "" if row.slots else "先到搜索里确认候选库位，或跳过着这一组"
        )


class _WeldedSection(QWidget):
    """列表末尾的「已焊接 N 组」折叠分组（不悬浮）。"""

    rowFocus = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(0)
        self.header = QPushButton("已焊接 0 组 ▸")
        self.header.setObjectName("weldWeldedHead")
        self.header.setCheckable(True)
        self.header.setCursor(Qt.CursorShape.PointingHandCursor)
        self.header.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.header.toggled.connect(self.set_expanded)
        self.body = QListWidget()
        self.body.setObjectName("weldWeldedList")
        self.body.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.body.setMaximumHeight(170)
        self.body.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.body.itemClicked.connect(self._clicked)
        self.body.hide()
        layout.addWidget(self.header)
        layout.addWidget(self.body)
        self._count = 0

    def set_rows(
        self,
        items: list[tuple[WeldRow, str]],
        welded: set[str],
        active_slots: dict[str, tuple[int, int, int]],
    ) -> None:
        rows = [row for row, token in items if token in welded]
        self._count = len(rows)
        self.header.setText(
            f"已焊接 {self._count} 组 {'▾' if self.header.isChecked() else '▸'}"
        )
        self.header.setEnabled(self._count > 0)
        self.body.clear()
        for row in rows:
            token = next((t for r, t in items if r is row), "")
            active = active_slots.get(token)
            where = ""
            if active and row.slots:
                slot = next(
                    (
                        s
                        for s in row.slots
                        if (s.box_id, s.row, s.col) == active
                    ),
                    None,
                )
                if slot is not None:
                    where = f" · {slot.box} {slot.label}"
            item = QListWidgetItem(
                f"{refs_summary(row, 6)} · {row.value or row.model} · "
                f"{row.usage} 颗{where}"
            )
            item.setData(Qt.ItemDataRole.UserRole, token)
            self.body.addItem(item)

    def set_expanded(self, on: bool) -> None:
        self.header.setChecked(on)
        self.header.setText(
            f"已焊接 {self._count} 组 {'▾' if on else '▸'}"
        )
        self.body.setVisible(on and self._count > 0)

    def _clicked(self, item: QListWidgetItem) -> None:
        token = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if token:
            self.rowFocus.emit(token)


class _SlotMapTip(QFrame):
    """库位文字悬停的小浮层：盒名/格位/库存 + 该盒库位图。"""

    WIDTH = 268

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("weldSlotMap")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFixedWidth(self.WIDTH)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        self._slot: StockSlot | None = None
        self._box = None
        self._cells: dict = {}
        self._title = ""
        self.hide()

    def set_slot(self, slot: StockSlot, box, cells: dict) -> None:
        self._slot = slot
        self._box = box
        self._cells = cells
        qty = "数量未知" if slot.qty is None else fmt_qty(slot.qty)
        self._title = f"{slot.box} · {slot.label} · 库存 {qty}"
        rows = getattr(box, "rows", 1) or 1
        cols = getattr(box, "cols", 1) or 1
        map_h = int(max(40, min(200, 228 * rows / cols)))
        self.setFixedHeight(38 + map_h + 10)
        self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QColor("#3d4657"))
        font = QFont(self.font())
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(
            QRect(12, 8, self.width() - 24, 20),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._title,
        )
        box = self._box
        slot = self._slot
        if box is None or slot is None:
            painter.end()
            return
        rows = max(1, int(getattr(box, "rows", 1) or 1))
        cols = max(1, int(getattr(box, "cols", 1) or 1))
        area = QRect(12, 34, self.width() - 24, self.height() - 44)
        side = min(area.width() / cols, area.height() / rows)
        side = max(1.5, side)
        grid_w = side * cols
        grid_h = side * rows
        left = area.left() + (area.width() - grid_w) / 2
        top = area.top() + (area.height() - grid_h) / 2
        painter.setPen(QPen(QColor("#e3e8f0"), 1))
        for row in range(rows):
            for col in range(cols):
                x = left + col * side
                y = top + row * side
                rect = QRectF(x, y, side, side)
                if side >= 6:
                    filled = (row, col) in self._cells
                    painter.setBrush(QColor("#e8eef8" if filled else "#ffffff"))
                    painter.drawRect(rect)
                elif row % 2 == 0 or col == 0:
                    painter.drawRect(rect)
        target = QRectF(
            left + slot.col * side,
            top + slot.row * side,
            side,
            side,
        )
        painter.setPen(QPen(QColor("#2f6fed"), max(1.0, side * 0.12)))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(target.adjusted(-0.5, -0.5, 0.5, 0.5))
        painter.end()

    def place(self, panel: QWidget, global_pos: QPoint) -> None:
        local = panel.mapFromGlobal(global_pos)
        x = local.x() - 20
        y = local.y() - 12
        if x < 6:
            x = local.x() + 12
        if y < 6:
            y = local.y() + 12
        x = max(6, min(x, max(6, panel.width() - self.width() - 6)))
        y = max(6, min(y, max(6, panel.height() - self.height() - 6)))
        self.move(x, y)

    def leaveEvent(self, event) -> None:
        self.hide()
        super().leaveEvent(event)


class WeldPanel(QWidget):
    """左侧面板：位号 / 参数 / 库位 / 候选 / 状态一行的紧凑表格。"""

    rowFocus = Signal(str)          # 面板点行 → 页面定位（token）
    pickToggled = Signal(str, int, int, int, bool)  # token, box, row, col, checked
    markToggled = Signal(str, bool)  # 没有库位的行：只记已焊
    candidatePicked = Signal(str, int, int, int)
    activePicked = Signal(str, int, int, int)
    locateRequested = Signal(int, int, int)
    jlcWarmed = Signal()  # 后台预热/刷新完成（工作线程 emit，UI 线程收）

    SEL_BG = "#e8f0ff"
    HOVER_BG = "#f5f8fd"
    ALT_BG = "#fbfcfe"

    def __init__(
        self,
        store: Store,
        parent: QWidget | None = None,
        lookup: JlcLookup | None = None,
    ):
        super().__init__(parent)
        self.setMinimumWidth(PANEL_WIDTH_MIN)
        self.store = store
        self.jlc = lookup or JlcLookup(self.store.base_dir / "jlc_cache.json")
        self._jlc_pending = 0
        self._jlc_attempted: set[str] = set()
        self.jlcWarmed.connect(self._on_jlc_warmed)
        self.setObjectName("weldPanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._items: list[tuple[WeldRow, str]] = []
        self._solder_state: dict = {}
        self._welded: set[str] = set()
        self._active_slots: dict[str, tuple[int, int, int]] = {}
        self._explicit_slots: set[str] = set()
        self._shown: list[tuple[WeldRow, str]] = []
        self._row_sigs: dict[int, tuple] = {}
        self._row_cells: dict[int, list[QWidget]] = {}
        self._cell_lines: dict[int, list[tuple[QWidget, StockSlot | None]]] = {}
        self._hover: dict[QWidget, tuple[WeldRow, str, StockSlot | None]] = {}
        self._hover_row = -1
        self._hover_col = NAME_COL
        self._hover_hit = QRect()
        self._syncing = False
        self._flash_row = -1
        self._flash_token = 0
        self._tip_slot: StockSlot | None = None
        self._tip_full = True
        self._tip_cache: dict[tuple, QPixmap] = {}
        self._thumb_renders = 0
        self._builds = 0
        self._tip_pending_rows = None
        self._tip_reuse = None
        self._mode = "recommend"
        self._hover_shown = -1
        self._expanded_token = ""
        self._expanded_shown = -1
        self._inline: QWidget | None = None
        self._inline_anim: QVariantAnimation | None = None
        self._click_token = ""
        self._skipped: set[str] = set()
        self._recommend_token = ""
        self._board_title = "焊接面板"
        self._settings = QSettings("stockloc", "weld")
        try:
            self._scale = float(self._settings.value("ui_scale", 1.0))
        except (TypeError, ValueError):
            self._scale = 1.0
        if self._scale not in (0.9, 1.0, 1.1):
            self._scale = 1.0
        self._slotmap = _SlotMapTip(self)
        self._slotmap_slot: StockSlot | None = None
        self._last_global = QPoint()
        self._tip = _ThumbTip(self)
        self._tip_timer = QTimer(self)
        self._tip_timer.setSingleShot(True)
        self._tip_timer.setInterval(0)
        self._tip_timer.timeout.connect(self._tip_step)

        self.title = QLabel("焊接面板")
        self.title.setObjectName("section")
        self.stats = QLabel("已定位 0/0 · 已焊 0")
        self.stats.setObjectName("weldStats")
        self.stats.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )

        self.search = QLineEdit()
        self.search.setObjectName("weldSearch")
        self.search.setPlaceholderText("按位号 / 参数 / 型号过滤")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(
            _search_icon(), QLineEdit.ActionPosition.LeadingPosition
        )
        self.search.textChanged.connect(self._rebuild)

        self.chip_group = QButtonGroup(self)
        self.chip_group.setExclusive(True)
        self.chips: list[QPushButton] = []
        for index, text in enumerate(("全部", "未匹配", "已焊", "候选")):
            chip = QPushButton(text)
            chip.setObjectName("weldChip")
            chip.setCheckable(True)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.chip_group.addButton(chip, index)
            self.chips.append(chip)
        self.chip_all, self.chip_unmatched, self.chip_welded, self.chip_candidate = (
            self.chips
        )
        self.chip_all.setChecked(True)
        self.chip_group.idClicked.connect(lambda _id: self._filters_changed())

        self.segment = _Segmented(self)
        self.segment.changed.connect(self.set_mode)
        self.board_label = QLabel("焊接面板")
        self.board_label.setObjectName("weldBoard")
        self.scale = QComboBox()
        self.scale.setObjectName("weldScale")
        self.scale.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        for text, value in (("90%", 0.9), ("100%", 1.0), ("110%", 1.1)):
            self.scale.addItem(text, value)
        index = self.scale.findData(self._scale)
        self.scale.setCurrentIndex(index if index >= 0 else 1)
        self.scale.setToolTip("界面缩放（只影响焊接页，跟随系统 DPI）")
        self.scale.currentIndexChanged.connect(self._scale_changed)

        self.table = _WeldTable(0, 6)
        self.table.setObjectName("weldTable")
        self.table.setFrameShape(QFrame.Shape.NoFrame)
        self.table.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.table.setHorizontalHeaderLabels(
            ["位号", "参数 · 型号", "封装", "用量", "库位", "状态"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(ROW_HEIGHT)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.verticalScrollBar().setSingleStep(ROW_HEIGHT * 3)
        self.table.setMouseTracking(True)
        self.table.viewport().setMouseTracking(True)
        self.table.setItemDelegate(_WeldDelegate(self))
        header = self.table.horizontalHeader()
        header.setHighlightSections(False)
        header.setSectionsClickable(False)
        header.setFixedHeight(30)
        header.setMinimumSectionSize(40)
        header.setSectionResizeMode(REF_COL, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(REF_COL, 118)
        header.setSectionResizeMode(NAME_COL, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(FOOT_COL, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(FOOT_COL, 76)
        header.setSectionResizeMode(QTY_COL, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(QTY_COL, 54)
        header.setSectionResizeMode(SLOT_COL, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(SLOT_COL, 240)
        header.setSectionResizeMode(STATUS_COL, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(STATUS_COL, 80)
        self.table.cellClicked.connect(self._cell_clicked)
        self.table.verticalScrollBar().valueChanged.connect(self._on_scrolled)
        self.table.itemSelectionChanged.connect(self._repaint_rows)
        self.table.itemSelectionChanged.connect(lambda: self._clear_hover())
        self.table.viewport().installEventFilter(self)
        self.table.installEventFilter(self)

        self._empty_text = (
            "还没有读到 BOM。\n"
            "打开立创焊接 HTML（或「立创在线」）后，每一行的库位会列在这里；"
            "鼠标停在行上可以看到盒子缩略图和全部候选对比。"
        )
        self.empty = QLabel(self._empty_text)
        self.empty.setObjectName("weldEmpty")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setWordWrap(True)

        self.recommend = _RecommendCard(self)
        self.recommend.complete.connect(self._complete_group)
        self.recommend.skip.connect(self._skip_group)
        self.recommend.slotChosen.connect(self._queue_active)
        self.recommend.locateRequested.connect(self.locateRequested)
        self.recommend.slotHovered.connect(self._show_slotmap)
        self.recommend.hoverLeft.connect(self._slotmap.hide)
        recommend_scroll = QScrollArea()
        recommend_scroll.setObjectName("weldRecommendScroll")
        recommend_scroll.setWidgetResizable(True)
        recommend_scroll.setFrameShape(QFrame.Shape.NoFrame)
        recommend_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        recommend_scroll.setWidget(self.recommend)
        self.recommend_page = recommend_scroll

        self.stack = QStackedWidget()
        self.stack.addWidget(self.recommend_page)
        self.stack.addWidget(self.table)
        self.stack.addWidget(self.empty)
        self.stack.installEventFilter(self)

        self.welded = _WeldedSection(self)
        self.welded.rowFocus.connect(self.rowFocus)

        footer = QLabel(
            "推荐：Enter 完成当前组，Space 勾选；搜索：单击选中、再点展开，"
            "↑↓ 选行，Esc 收起。悬停位号/参数看对比表，悬停库位看库位图。"
        )
        footer.setObjectName("hint")
        footer.setWordWrap(True)

        head = QHBoxLayout()
        head.setSpacing(8)
        head.setContentsMargins(0, 0, 0, 0)
        head.addWidget(self.segment)
        head.addWidget(self.board_label)
        head.addStretch(1)
        head.addWidget(self.scale)
        head.addWidget(self.stats)

        filters = QHBoxLayout()
        filters.setSpacing(6)
        filters.setContentsMargins(0, 0, 0, 0)
        filters.addWidget(self.search, 1)
        for chip in self.chips:
            filters.addWidget(chip)
        self.filters_widget = QWidget()
        self.filters_widget.setLayout(filters)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)
        layout.addLayout(head)
        layout.addWidget(self.filters_widget)
        layout.addWidget(self.stack, 1)
        layout.addWidget(self.welded)
        layout.addWidget(footer)

        self.setStyleSheet(self._style_sheet())

        self._apply_scale(initial=True)
        self.filters_widget.setVisible(self._mode == "search")
        self._sync_stack()

    # ---------------- 缩放 / 样式 ----------------
    def _base_pt(self) -> float:
        font = QApplication.font()
        size = font.pointSizeF()
        return size if size > 0 else 9.0

    def _scaled_pt(self) -> float:
        return max(7.5, self._base_pt() * self._scale)

    def _row_height(self) -> int:
        return max(28, self.table.fontMetrics().height() + 12)

    def _line_h(self) -> int:
        return max(16, self.fontMetrics().height() + 2)

    def _style_sheet(self) -> str:
        pt = self._scaled_pt()
        return (
            f"#weldPanel, #weldPanel QWidget{{font-size:{pt:.2f}pt;}}"
            "#weldPanel{background:#ffffff;border:1px solid #e8ecf3;border-radius:10px;}"
            "#weldPanel QLineEdit#weldSearch{background:#f4f6f9;border:1px solid transparent;"
            "border-radius:8px;padding:5px 10px;}"
            "#weldPanel QLineEdit#weldSearch:focus{background:#ffffff;border-color:#2f6fed;}"
            "#weldPanel QPushButton#weldChip{border:0;border-radius:11px;padding:4px 11px;"
            "color:#5b6577;background:#f2f5fa;}"
            "#weldPanel QPushButton#weldChip:hover{background:#e9eef7;}"
            "#weldPanel QPushButton#weldChip:checked{background:#2f6fed;color:#ffffff;}"
            "#weldSegBox{background:#f1f4f9;border-radius:8px;}"
            "#weldSeg{border:0;border-radius:6px;padding:4px 14px;color:#5b6577;"
            "background:transparent;}"
            "#weldSeg:hover{background:#e9eef7;}"
            "#weldSeg:checked{background:#ffffff;color:#1b2331;font-weight:600;}"
            "#weldBoard{color:#1b2331;font-weight:600;}"
            "#weldScale{background:transparent;border:0;color:#8b95a7;padding:2px 4px;}"
            "#weldStats{color:#8b95a7;}"
            "#weldEmpty{color:#8b95a7;padding:24px;}"
            "#weldTable{background:#ffffff;border:0;outline:0;}"
            "#weldTable::item{border:0;padding:0 8px;}"
            "#weldTable QHeaderView::section{background:#ffffff;border:0;"
            "border-bottom:1px solid #eef1f6;color:#98a1b2;"
            "font-weight:500;padding:5px 8px;}"
            "#weldTable QScrollBar:vertical{width:8px;background:transparent;margin:2px;}"
            "#weldTable QScrollBar::handle:vertical{background:#d8dee9;border-radius:3px;"
            "min-height:28px;}"
            "#weldTable QScrollBar::handle:vertical:hover{background:#c3ccdb;}"
            "#weldTable QScrollBar::add-line,#weldTable QScrollBar::sub-line{height:0;}"
            "#weldTable QScrollBar::add-page,#weldTable QScrollBar::sub-page{"
            "background:transparent;}"
            "#weldPanel QCheckBox{spacing:6px;color:#3d4657;background:transparent;}"
            "#weldPanel QCheckBox::indicator{width:14px;height:14px;border-radius:4px;"
            "border:1px solid #ccd5e2;background:#ffffff;}"
            "#weldPanel QCheckBox::indicator:hover{border-color:#2f6fed;}"
            "#weldPanel QCheckBox::indicator:checked{background:#2f6fed;"
            "border:1px solid #2f6fed;}"
            "#weldRecommendScroll{background:transparent;border:0;}"
            "#weldCard{background:#ffffff;border:1px solid #e3e8f0;border-radius:12px;}"
            "#weldCardTitle{color:#1b2331;font-weight:700;}"
            "#weldCardCount{color:#5b6577;}"
            "#weldCardSpec{color:#7a8497;}"
            "#weldCardRefs{color:#3d4657;}"
            "#weldCardMore{color:#2f6fed;font-weight:600;background:transparent;}"
            "#weldCardHint{color:#b26a00;background:#fff8ec;border-radius:6px;"
            "padding:6px 8px;}"
            "#weldCardPrimary{background:#2f6fed;color:#ffffff;border:0;"
            "border-radius:8px;padding:6px 12px;font-weight:600;}"
            "#weldCardPrimary:hover{background:#255ec9;}"
            "#weldCardPrimary:disabled{background:#c7d6f5;color:#ffffff;}"
            "#weldCardSkip{background:#ffffff;color:#5b6577;border:1px solid #d7dde7;"
            "border-radius:8px;padding:6px 16px;}"
            "#weldCardSkip:hover{background:#f4f6f9;}"
            "#weldSlotTable{background:#ffffff;border:0;outline:0;}"
            "#weldSlotTable::item{border:0;padding:0 6px;}"
            "#weldSlotTable QHeaderView::section{background:#ffffff;border:0;"
            "border-bottom:1px solid #eef1f6;color:#98a1b2;padding:4px 6px;}"
            "#weldSlotTable QScrollBar:vertical{width:6px;background:transparent;}"
            "#weldSlotTable QScrollBar::handle:vertical{background:#d8dee9;"
            "border-radius:3px;min-height:20px;}"
            "#weldSlotTable QScrollBar::add-line,#weldSlotTable QScrollBar::sub-line{"
            "height:0;}"
            "#weldWeldedHead{border:0;background:transparent;text-align:left;"
            "color:#8b95a7;padding:5px 2px;}"
            "#weldWeldedHead:hover{color:#3d4657;}"
            "#weldWeldedList{border:0;background:transparent;color:#5b6577;}"
            "#weldWeldedList::item{padding:4px 2px;}"
            "#weldWeldedList::item:hover{background:#f5f8fd;border-radius:4px;}"
            "#weldSlotMap{background:#ffffff;border:1px solid #dfe5ef;border-radius:10px;}"
        )

    def _apply_scale(self, initial: bool = False) -> None:
        font = QFont(self.font())
        font.setPointSizeF(self._scaled_pt())
        self.setFont(font)
        self.setStyleSheet(self._style_sheet())
        row_h = self._row_height()
        self.table.verticalHeader().setDefaultSectionSize(row_h)
        self.table.horizontalHeader().setFixedHeight(
            max(28, self.table.fontMetrics().height() + 10)
        )
        title_font = QFont(font)
        title_font.setPointSizeF(self._scaled_pt() * 1.55)
        self.recommend.value.setFont(title_font)
        small = QFont(font)
        small.setPointSizeF(max(7.5, self._scaled_pt() * 0.92))
        self.stats.setFont(small)
        self.empty.setFont(small)
        self._apply_columns()
        if not initial:
            self._builds = 0
            self._rebuild()
            self._update_recommend()

    def _apply_columns(self) -> None:
        metrics = self.table.fontMetrics()
        ref_w = max(92, metrics.horizontalAdvance("R1, R2, R3") + 30)
        self.table.setColumnWidth(REF_COL, ref_w)
        self.table.setColumnWidth(FOOT_COL, max(64, metrics.horizontalAdvance("R0603") + 22))
        self.table.setColumnWidth(QTY_COL, max(46, metrics.horizontalAdvance("999 个") + 18))
        status_w = 80 if self.width() >= 600 else 30
        self.table.setColumnWidth(STATUS_COL, status_w)
        self.table.setColumnWidth(SLOT_COL, self._slot_col_width([]))
        self._status_icon_only = self.width() < 600

    def _scale_changed(self, _index: int) -> None:
        value = self.scale.currentData()
        try:
            value = float(value)
        except (TypeError, ValueError):
            value = 1.0
        if value == self._scale:
            return
        self._scale = value
        self._settings.setValue("ui_scale", value)
        self._apply_scale()
        self._resize_panel_hint()

    def _resize_panel_hint(self) -> None:
        page = self.window()
        if hasattr(page, "_apply_panel_sizes"):
            page._apply_panel_sizes()

    def _filters_changed(self) -> None:
        self._collapse_inline(animate=False)
        self._click_token = ""
        self._rebuild()
        if self.chip_welded.isChecked():
            self.welded.set_expanded(True)

    def set_mode(self, mode: str) -> None:
        if mode not in ("recommend", "search"):
            return
        if self._mode == mode:
            return
        self._mode = mode
        self.segment.set_mode(mode)
        self._collapse_inline(animate=False)
        self._click_token = ""
        self._clear_hover()
        self.filters_widget.setVisible(mode == "search")
        if mode == "search":
            self._rebuild()
        else:
            self._update_recommend()
            self._sync_stack()
        if mode == "recommend":
            self._sync_recommend_focus()
        self._repaint_rows()

    def mode(self) -> str:
        return self._mode

    def set_board_title(self, title: str) -> None:
        self._board_title = (title or "焊接面板").strip()
        self._update_stats()

    def _sync_recommend_focus(self, force: bool = False) -> None:
        token = self._recommend_token
        if not token:
            return
        if not force and token == getattr(self, "_recommend_focused", ""):
            return
        if self._mode != "recommend":
            return
        self._recommend_focused = token
        QTimer.singleShot(0, partial(self._emit_signal, "rowFocus", token))

    def _emit_signal(self, name: str, *args) -> None:
        """页面/面板已经销毁时，延后一拍的信号直接丢掉，别在测试收尾时报错。"""
        try:
            getattr(self, name).emit(*args)
        except RuntimeError:
            pass

    def _next_recommend(self) -> tuple[WeldRow, str] | None:
        rows = recommend_sorted([row for row, _token in self._items])
        by_token = {id(row): token for row, token in self._items}
        for row in rows:
            token = by_token.get(id(row), "")
            if token and token not in self._welded and token not in self._skipped:
                return row, token
        return None

    def _update_recommend(self) -> None:
        nxt = self._next_recommend()
        if nxt is None:
            self.recommend.hide()
            self._recommend_token = ""
            self._recommend_focused = ""
            return
        row, token = nxt
        self.recommend.show()
        self._recommend_token = token
        self.recommend.set_group(row, token, self._active_slots.get(token))
        if self._mode == "recommend":
            self._sync_recommend_focus()

    def _complete_group(self, token: str) -> None:
        row = next((item for item, _tok in self._items if _tok == token), None)
        if row is None:
            return
        slot = None
        active = self._active_slots.get(token)
        if active:
            slot = next(
                (
                    s
                    for s in row.slots
                    if (s.box_id, s.row, s.col) == active
                ),
                None,
            )
        if slot is None and row.slots:
            slot = row.slots[0]
        if slot is None:
            return
        self._queue_pick(token, slot, True)

    def _skip_group(self, token: str) -> None:
        if not token:
            return
        self._skipped.add(token)
        self._update_recommend()
        self._update_stats()


    # ---------------- 数据 ----------------
    def set_data(
        self,
        items: list[tuple[WeldRow, str]],
        solder_state: dict,
        welded: set[str],
        active_slots: dict[str, tuple[int, int, int]] | None = None,
        explicit_slots: set[str] | None = None,
        board_title: str = "",
    ) -> None:
        self._items = list(items)
        self._solder_state = solder_state
        self._welded = set(welded)
        self._active_slots = dict(active_slots or {})
        self._explicit_slots = set(explicit_slots or set())
        if board_title:
            self._board_title = board_title
        rows = self._visible()
        # 列宽变了（最长库位文案变长/变短）：重新铺一遍，标签宽度才跟着改
        if self._apply_slot_width(rows):
            self._rebuild()
            return
        if [token for _row, token in rows] != [token for _row, token in self._shown]:
            self._rebuild()
            return
        old = dict(self._row_sigs)
        self._shown = rows
        changed = 0
        for index, (row, token) in enumerate(rows):
            if old.get(index) != self._row_signature(row, token):
                self._fill_row(index, row, token)
                changed += 1
        if changed:
            self.table.viewport().update()
            self._repaint_rows()
            self._refresh_inline()
        self._update_stats()
        self._update_recommend()
        self.welded.set_rows(self._items, self._welded, self._active_slots)
        self._sync_stack()

    def _row_signature(self, row: WeldRow, token: str) -> tuple:
        picked = tuple(
            sorted(
                (key[1], key[2], key[3])
                for key in self._solder_state
                if key[0] == token
            )
        )
        return (
            token,
            tuple(row.refs),
            row.value,
            row.model,
            row.footprint,
            row.usage,
            tuple(
                (
                    slot.box_id,
                    slot.row,
                    slot.col,
                    slot.box,
                    slot.label,
                    slot.qty,
                    slot.pn,
                    slot.spec,
                    slot.voltage,
                    slot.name,
                )
                for slot in row.slots
            ),
            tuple(
                (slot.box_id, slot.row, slot.col, round(score, 2), why)
                for slot, score, why in row.suggestions
            ),
            token in self._welded,
            picked,
            self._active_slots.get(token),
            token in self._explicit_slots,
        )

    # ---------------- 过滤 ----------------
    def _visible(self) -> list[tuple[WeldRow, str]]:
        keyword = self.search.text().strip()
        chip = self.chip_group.checkedId()
        ordered = sorted(
            self._items,
            key=cmp_to_key(lambda left, right: compare_recommended(left[0], right[0])),
        )
        out = []
        done = []
        for row, token in ordered:
            welded = token in self._welded
            if chip == 2 and not welded:
                continue
            if chip == 1 and row.slots:
                continue
            if chip == 3 and (row.slots or not row.suggestions):
                continue
            if keyword and not search_hit(row, keyword):
                continue
            (done if welded else out).append((row, token))
        return out + done

    def _sync_stack(self) -> None:
        if not self._items:
            self.empty.setText(self._empty_text)
            self.stack.setCurrentWidget(self.empty)
        elif self._mode == "recommend":
            if self._recommend_token:
                self.stack.setCurrentWidget(self.recommend_page)
            else:
                self.empty.setText("要焊的都处理完了。下面可以展开「已焊接」回看。")
                self.stack.setCurrentWidget(self.empty)
        elif not self._shown:
            self.empty.setText("没有符合筛选条件的行。")
            self.stack.setCurrentWidget(self.empty)
        else:
            self.stack.setCurrentWidget(self.table)

    # ---------------- 表格 ----------------
    def _table_row(self, shown: int) -> int:
        if self._expanded_shown >= 0 and shown > self._expanded_shown:
            return shown + 1
        return shown

    def _shown_index(self, table_row: int) -> int | None:
        if self._expanded_shown < 0:
            return table_row if table_row < len(self._shown) else None
        if table_row == self._expanded_shown + 1:
            return None
        return (
            table_row
            if table_row <= self._expanded_shown
            else table_row - 1
        )

    def _rebuild(self, *_args) -> None:
        self._clear_hover()
        self._tip_reuse = None
        self._stop_inline_anim()
        token_at = self._selected_token()
        bar = self.table.verticalScrollBar()
        scroll = bar.value()
        self._hover.clear()
        self.table.clearSpans()
        self.table.setRowCount(0)
        self._row_sigs = {}
        self._row_cells = {}
        self._cell_lines = {}
        self._inline = None
        rows = self._visible()
        self._shown = rows
        self._apply_slot_width(rows)
        self._expanded_shown = -1
        if self._expanded_token and self._mode == "search":
            self._expanded_shown = next(
                (
                    index
                    for index, (_row, token) in enumerate(rows)
                    if token == self._expanded_token
                ),
                -1,
            )
        if self._expanded_shown < 0:
            self._expanded_token = ""
        total = len(rows) + (1 if self._expanded_shown >= 0 else 0)
        self.table.setRowCount(total)
        for index, (row, token) in enumerate(rows):
            self._fill_row(index, row, token)
        if self._expanded_shown >= 0:
            self._build_inline(self._expanded_shown + 1, animate=False)
        if token_at:
            self._select_token(token_at, scroll=False)
        bar.setValue(scroll)
        self._update_stats()
        self._update_recommend()
        self.welded.set_rows(self._items, self._welded, self._active_slots)
        self._sync_stack()
        self._builds += 1

    def _fill_row(self, index: int, row: WeldRow, token: str) -> None:
        # 同一行会换掉格子里的控件：旧的悬停登记先清掉，别让悬停表越攒越大
        self._tip_reuse = None
        self._hover = {
            widget: info for widget, info in self._hover.items() if info[1] != token
        }
        trow = self._table_row(index)
        value = plain(row.value)
        model = plain(row.model)
        if value and model.startswith(value):
            model = ""  # 立创「器件型号」常把参数再抄一遍（47uF 详情），别重复显示
        params = " · ".join(text for text in (value, model) if text) or "—"
        refs = ", ".join(row.refs) if row.refs else "—"

        refs_item = QTableWidgetItem(refs)
        refs_item.setData(Qt.ItemDataRole.UserRole, token)
        refs_item.setToolTip(f"{refs}\n{params} · {row.usage} 个")
        self.table.setItem(trow, REF_COL, refs_item)
        self.table.setItem(trow, NAME_COL, QTableWidgetItem(params))
        self.table.setItem(
            trow, FOOT_COL, QTableWidgetItem(row.footprint.strip() or "—")
        )
        self.table.setItem(trow, QTY_COL, QTableWidgetItem(f"{row.usage} 个"))

        slot_item = QTableWidgetItem("")
        slot_item.setData(Qt.ItemDataRole.UserRole, token)
        self.table.setItem(trow, SLOT_COL, slot_item)

        status_text = _row_status(row, token, self._welded)
        status = QTableWidgetItem(status_text)
        status.setToolTip(
            STATUS_TIPS.get(status_text, f"有 {len(row.suggestions)} 个候选库位，悬停查看对比")
        )
        self.table.setItem(trow, STATUS_COL, status)

        slot_cell = self._slot_cell(
            row, token, index, self.table.columnWidth(SLOT_COL)
        )
        self.table.setCellWidget(trow, SLOT_COL, slot_cell)
        self._row_cells[index] = [slot_cell]
        # 单库位保持基础行高；多库位 / 多候选按行数长高（每行 + 上下 padding）
        self.table.setRowHeight(
            trow, max(self._row_height(), slot_cell.sizeHint().height())
        )
        self._row_sigs[index] = self._row_signature(row, token)

    @staticmethod
    def _slot_line_text(slot: StockSlot) -> str:
        return f"{slot.box} {slot.label} · {slot.pn}" if slot.pn else f"{slot.box} {slot.label}"

    @staticmethod
    def _candidate_text(slot: StockSlot) -> str:
        return f"{slot.pn} · {slot.box} {slot.label}" if slot.pn else f"{slot.box} {slot.label}"

    def _slot_col_width(self, rows: list[tuple[WeldRow, str]]) -> int:
        metrics = self.fontMetrics()
        need = 0
        for row, _token in rows:
            for slot in row.slots:
                need = max(need, metrics.horizontalAdvance(self._slot_line_text(slot)))
            for slot, _score, _why in row.suggestions:
                need = max(need, metrics.horizontalAdvance(self._candidate_text(slot)))
        return max(SLOT_COL_MIN, min(SLOT_COL_MAX, need + 46))

    def _apply_slot_width(self, rows: list[tuple[WeldRow, str]]) -> bool:
        """库位列宽度：按最长的「盒名 格位 · 料号」算，200–340 之间。"""
        width = self._slot_col_width(rows)
        if self.table.columnWidth(SLOT_COL) == width:
            return False
        self.table.setColumnWidth(SLOT_COL, width)
        return True

    def _slot_cell(
        self, row: WeldRow, token: str, index: int, width: int
    ) -> QWidget:
        """库位/候选格：有匹配就一个库位一行；没匹配就「已焊」+ 全部候选一行一个。"""
        box = _RowCell(self, index)
        layout = QVBoxLayout(box)
        layout.setContentsMargins(8, 4, 6, 4)
        layout.setSpacing(0)
        layout.addStretch(1)
        text_width = max(80, width - 42)
        line_h = self._line_h()
        lines: list[tuple[QWidget, StockSlot | None, str]] = []

        if not row.slots:
            line = QWidget()
            inner = QHBoxLayout(line)
            inner.setContentsMargins(0, 0, 0, 0)
            inner.setSpacing(4)
            mark = QCheckBox("已焊")
            mark.setFixedHeight(line_h)
            mark.setChecked(token in self._welded)
            mark.setToolTip("这一行没有匹配到库位：只记已焊，不扣库存")
            mark.toggled.connect(
                lambda checked, t=token: self._queue_mark(t, bool(checked))
            )
            inner.addWidget(mark, 0, Qt.AlignmentFlag.AlignVCenter)
            if not row.suggestions:
                hint = QLabel("无库位")
                hint.setObjectName("hint")
                inner.addWidget(hint, 0, Qt.AlignmentFlag.AlignVCenter)
            inner.addStretch(1)
            layout.addWidget(line)
            self._attach_hover(mark, row, token, None)
            self._attach_hover(line, row, token, None)
            for slot, _score, why in row.suggestions:
                link = _LinkLabel(self._candidate_text(slot))
                link.setWordWrap(True)
                link.setFixedWidth(max(80, width - 14))
                link.setFixedHeight(
                    max(line_h, link.heightForWidth(max(80, width - 14)))
                )
                extra = "\n".join(
                    text
                    for text in (
                        f"{slot.box} {slot.label}",
                        why,
                        "点一下＝改用这个库位（不扣库存）",
                    )
                    if text
                )
                link.setToolTip(extra)
                link.clicked.connect(
                    lambda _=False, t=token, s=slot: self._queue_candidate(t, s)
                )
                self._attach_hover(link, row, token, slot)
                layout.addWidget(link)
                lines.append((link, slot, self._candidate_text(slot)))
                self._attach_hover(line, row, token, None)
            layout.addStretch(1)
            self._attach_hover(box, row, token, None)
            self._cell_lines[index] = lines
            return box

        for slot in row.slots:
            line = QWidget()
            inner = QHBoxLayout(line)
            inner.setContentsMargins(0, 0, 0, 0)
            inner.setSpacing(4)
            pick = QCheckBox()
            pick.setFixedHeight(line_h)
            key = (slot.box_id, slot.row, slot.col)
            picked = (token, *key) in self._solder_state
            pick.setChecked(picked)
            multi = len(row.slots) > 1
            is_active = key == self._active_slots.get(token)
            explicit = token in self._explicit_slots
            if multi:
                # 只有活动库位的勾选框能扣库存，其余只是切换入口
                pick.setEnabled(is_active)
            pick.setToolTip(_slot_caption(row, slot))
            pick.toggled.connect(
                lambda checked, t=token, s=slot: self._queue_pick(t, s, bool(checked))
            )
            label = _PickLabel(self._slot_line_text(slot))
            label.setFixedWidth(text_width)
            label.setFixedHeight(max(line_h, label.heightForWidth(text_width)))
            if multi:
                label.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
                if explicit:
                    color = "#2f6fed" if is_active else "#8b95a7"
                    weight = "font-weight:600;" if is_active else ""
                else:
                    color = "#3d4657"
                    weight = ""
                label.setStyleSheet(
                    f"color:{color};{weight}background:transparent;"
                )
                label.setToolTip("单击切换为这一行扣减的库位；双击跳库位图")
                if is_active:
                    label.clicked.connect(pick.toggle)
                else:
                    label.clicked.connect(
                        lambda _=False, t=token, s=slot: self._queue_active(t, s)
                    )
            else:
                label.clicked.connect(pick.toggle)
            inner.addWidget(pick, 0, Qt.AlignmentFlag.AlignTop)
            inner.addWidget(label, 1)
            line.setFixedHeight(max(line_h, label.height()))
            layout.addWidget(line)
            lines.append((label, slot, self._slot_line_text(slot)))
            self._attach_hover(pick, row, token, slot)
            self._attach_hover(label, row, token, slot)
            self._attach_hover(line, row, token, slot)
        layout.addStretch(1)
        self._attach_hover(box, row, token, row.slots[0])
        self._cell_lines[index] = lines
        return box

    def _stop_inline_anim(self) -> None:
        if self._inline_anim is not None:
            self._inline_anim.stop()
            self._inline_anim.deleteLater()
            self._inline_anim = None

    def _build_inline(self, trow: int, animate: bool) -> None:
        shown = trow - 1
        if shown < 0 or shown >= len(self._shown):
            return
        row, token = self._shown[shown]
        widget = QWidget()
        widget.setObjectName("weldInline")
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(6, 6, 6, 8)
        layout.setSpacing(4)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(8)
        title = QLabel(
            f"{refs_summary(row, 8)} · {row.value.strip() or row.model.strip()}"
            f" · {row.usage} 颗"
        )
        title.setObjectName("weldInlineTitle")
        title.setWordWrap(True)
        close = _LinkLabel("收起 ⌃")
        close.setObjectName("weldInlineClose")
        close.clicked.connect(lambda: self._collapse_inline(animate=True))
        head.addWidget(title, 1)
        head.addWidget(close, 0, Qt.AlignmentFlag.AlignTop)
        table = _SlotTable(widget)
        table.set_group(row, row.slots, self._active_slots.get(token))
        table.slotChosen.connect(
            lambda box, r, c, t=token: self._choose_slot(t, box, r, c)
        )
        table.locateRequested.connect(self.locateRequested)
        table.slotHovered.connect(self._show_slotmap)
        table.hoverLeft.connect(self._slotmap.hide)
        footer = QLabel("点库位行切换 · 双击跳库位图")
        footer.setObjectName("hint")
        layout.addLayout(head)
        layout.addWidget(table)
        layout.addWidget(footer)
        self.table.setSpan(trow, 0, 1, 6)
        self.table.setCellWidget(trow, 0, widget)
        target = max(80, widget.sizeHint().height())
        self.table.setRowHeight(trow, 0 if animate else target)
        self._inline = widget
        self._inline_table = table
        self._inline_title = title
        self._inline_target = target
        self._stop_inline_anim()
        if not animate:
            return
        anim = QVariantAnimation(self)
        anim.setStartValue(0)
        anim.setEndValue(target)
        anim.setDuration(150)
        anim.valueChanged.connect(
            lambda value: self.table.setRowHeight(trow, max(0, int(value)))
        )
        self._inline_anim = anim
        anim.start()

    def _refresh_inline(self) -> None:
        if self._expanded_shown < 0 or self._inline is None:
            return
        shown = self._expanded_shown
        if shown >= len(self._shown):
            return
        row, token = self._shown[shown]
        self._inline_title.setText(
            f"{refs_summary(row, 8)} · {row.value.strip() or row.model.strip()}"
            f" · {row.usage} 颗"
        )
        self._inline_table.set_group(
            row, row.slots, self._active_slots.get(token)
        )
        target = max(80, self._inline.sizeHint().height())
        self._inline_target = target
        self.table.setRowHeight(shown + 1, target)

    def _open_inline(self, shown: int) -> None:
        if shown < 0 or shown >= len(self._shown):
            return
        token = self._shown[shown][1]
        self._clear_hover()
        self._slotmap.hide()
        if self._expanded_token and self._expanded_token != token:
            self._collapse_inline(animate=False)
        if self._expanded_token == token:
            return
        self._expanded_token = token
        self._expanded_shown = shown
        self.table.insertRow(shown + 1)
        self._build_inline(shown + 1, animate=True)

    def _collapse_inline(self, animate: bool = True) -> None:
        if self._expanded_shown < 0:
            self._expanded_token = ""
            return
        trow = self._expanded_shown + 1
        self._stop_inline_anim()
        if animate:
            target = self.table.rowHeight(trow)
            anim = QVariantAnimation(self)
            anim.setStartValue(target)
            anim.setEndValue(0)
            anim.setDuration(150)

            def finish() -> None:
                if self._expanded_shown < 0:
                    return
                self._expanded_shown = -1
                self._expanded_token = ""
                self._inline = None
                self._table_remove_row(trow)

            anim.valueChanged.connect(
                lambda value: (
                    self.table.setRowHeight(trow, max(0, int(value)))
                    if trow < self.table.rowCount()
                    else None
                )
            )
            anim.finished.connect(finish)
            self._inline_anim = anim
            anim.start()
            return
        self._expanded_shown = -1
        self._expanded_token = ""
        self._inline = None
        self._table_remove_row(trow)

    def _table_remove_row(self, trow: int) -> None:
        if 0 <= trow < self.table.rowCount():
            self.table.removeRow(trow)

    def collapse_inline(self, animate: bool = True) -> None:
        self._collapse_inline(animate=animate)

    def recommend_token(self) -> str:
        return self._recommend_token

    def _choose_slot(self, token: str, box_id: int, row: int, col: int) -> None:
        row_obj = next((item for item, tok in self._items if tok == token), None)
        if row_obj is None:
            return
        slot = self._find_slot(row_obj, box_id, row, col)
        if slot is not None:
            self._queue_active(token, slot)

    @staticmethod
    def _find_slot(row: WeldRow, box_id: int, r: int, c: int):
        for slot in row.slots:
            if slot.box_id == box_id and slot.row == r and slot.col == c:
                return slot
        return None

    # ---------------- 库位图浮层 ----------------
    def _show_slotmap(self, slot: StockSlot, global_pos: QPoint) -> None:
        self._last_global = global_pos
        self._tip.hide()
        self._tip_timer.stop()
        self._tip_slot = None
        self._tip_pending_rows = None
        same = (
            self._slotmap_slot is not None
            and self._slotmap.isVisible()
            and self._slotmap_slot.box_id == slot.box_id
            and self._slotmap_slot.row == slot.row
            and self._slotmap_slot.col == slot.col
        )
        if not same:
            box = self.store.box(slot.box_id)
            cells = self.store.slots(slot.box_id)
            self._slotmap.set_slot(slot, box, cells)
            self._slotmap_slot = slot
        self._slotmap.place(self, global_pos)
        self._slotmap.raise_()
        self._slotmap.show()

    def _hide_tips(self) -> None:
        self._tip.hide()
        self._tip_timer.stop()
        self._tip_slot = None
        self._tip_pending_rows = None
        self._slotmap.hide()
        self._slotmap_slot = None
        if self._hover_row != -1:
            self._hover_row = -1
            self._hover_shown = -1
            self._repaint_rows()
            self.table.viewport().update()


    def _queue_pick(self, token: str, slot: StockSlot, checked: bool) -> None:
        """隔一拍再回写：面板更新会删掉正在发信号的勾选框，先让它的处理函数退栈。"""
        QTimer.singleShot(
            0,
            partial(
                self._emit_signal,
                "pickToggled",
                token,
                slot.box_id,
                slot.row,
                slot.col,
                bool(checked),
            ),
        )

    def _queue_mark(self, token: str, checked: bool) -> None:
        QTimer.singleShot(
            0, partial(self._emit_signal, "markToggled", token, bool(checked))
        )

    def _queue_candidate(self, token: str, slot: StockSlot) -> None:
        QTimer.singleShot(
            0,
            partial(
                self._emit_signal,
                "candidatePicked",
                token,
                slot.box_id,
                slot.row,
                slot.col,
            ),
        )

    def _queue_active(self, token: str, slot: StockSlot) -> None:
        QTimer.singleShot(
            0,
            partial(
                self._emit_signal,
                "activePicked",
                token,
                slot.box_id,
                slot.row,
                slot.col,
            ),
        )

    def update_tip_active(self, token: str, key: tuple[int, int, int]) -> None:
        """不重建浮层：把同一行各块的「用这个 / ✓ 正在用这个」就地换过来。"""
        self._active_slots[token] = key
        self._explicit_slots.add(token)
        if not self._tip_shown() or self._hover_shown < 0:
            return
        row_index = self._hover_shown
        if row_index >= len(self._shown) or self._shown[row_index][1] != token:
            return
        self._tip.update_active(token, key)

    def _cell_clicked(self, row_index: int, _column: int) -> None:
        if self._syncing:
            return  # 3D 反向联动选中的行，不要再反过来点 3D
        shown = self._shown_index(row_index)
        if shown is None:
            return
        item = self.table.item(row_index, REF_COL)
        if item is None:
            return
        token = item.data(Qt.ItemDataRole.UserRole)
        if not token:
            return
        token = str(token)
        if not self.table.selectionModel().isRowSelected(row_index, QModelIndex()):
            self.table.selectRow(row_index)
        # 只用「同一行（token）+ 当前是否已展开」判断，不看时间戳/双击：
        # 第一次点只选中并回写 3D；同一行再点才展开；已展开时再点收起。
        if self._mode == "search" and token == self._click_token:
            if self._expanded_token == token:
                self._collapse_inline(animate=True)
            else:
                self._open_inline(shown)
            return
        self._click_token = token
        if self._expanded_token and self._expanded_token != token:
            self._collapse_inline(animate=False)
        self.rowFocus.emit(token)

    # ---------------- 联动 ----------------
    def _selected_token(self) -> str:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return ""
        item = self.table.item(rows[0].row(), 0)
        return str(item.data(Qt.ItemDataRole.UserRole) or "") if item else ""

    def highlight(self, key: str) -> None:
        """页面点了一行：面板选中同一行并滚到可见位置。key 是页面行内容 key。"""
        if not key:
            return
        for row, token in self._items:
            if row.key == key:
                self._select_token(token)
                return

    def _select_token(self, token: str, scroll: bool = True) -> None:
        if not token:
            return
        for index in range(self.table.rowCount()):
            item = self.table.item(index, REF_COL)
            if item is None or item.data(Qt.ItemDataRole.UserRole) != token:
                continue
            self.table.selectRow(index)
            if scroll:
                self.table.scrollToItem(item)
            return

    # ---------------- 3D → 清单 ----------------
    def _has_filters(self) -> bool:
        return bool(self.search.text().strip()) or self.chip_group.checkedId() > 0

    def clear_filters(self) -> None:
        """清掉搜索和筛选，让被藏起来的 BOM 行重新可见。"""
        changed = False
        if self.search.text():
            self.search.blockSignals(True)
            self.search.clear()
            self.search.blockSignals(False)
            changed = True
        if self.chip_group.checkedId() != 0:
            self.chip_all.setChecked(True)
            changed = True
        if changed:
            self._rebuild()

    def _row_with_ref(self, ref: str) -> int | None:
        for index, (row, _token) in enumerate(self._shown):
            if ref in row.refs:
                return index
        return None

    def focus_ref(self, ref: str) -> str:
        """3D 点中的位号 → 选中并滚到对应 BOM 行；返回 found/cleared/missing。"""
        ref = (ref or "").strip()
        if not ref:
            return "missing"
        index = self._row_with_ref(ref)
        cleared = False
        if index is None:
            hidden = any(ref in row.refs for row, _token in self._items)
            if hidden and self._has_filters():
                self.clear_filters()
                cleared = True
                index = self._row_with_ref(ref)
        if index is None:
            return "missing"
        self._syncing = True
        try:
            self.table.setCurrentCell(index, NAME_COL)
            self.table.selectRow(index)
            item = self.table.item(index, 0)
            if item is not None:
                self.table.scrollToItem(
                    item, QAbstractItemView.ScrollHint.PositionAtCenter
                )
        finally:
            self._syncing = False
        self._flash_token += 1
        token = self._flash_token
        self._flash_row = index
        self._repaint_rows()
        QTimer.singleShot(600, lambda: self._end_flash(token))
        return "cleared" if cleared else "found"

    def _end_flash(self, token: int) -> None:
        if token != self._flash_token:
            return
        self._flash_row = -1
        self._repaint_rows()

    def _update_stats(self) -> None:
        total = len(self._items)
        located = sum(1 for row, _token in self._items if row.slots)
        welded = len({token for _row, token in self._items if token in self._welded})
        candidates = sum(
            1 for row, _token in self._items if not row.slots and row.suggestions
        )
        self.stats.setText(
            f"已定位 {located}/{total} · 已焊 {welded} · 候选 {candidates}"
        )
        self.board_label.setText(
            f"{self._board_title} · 已焊 {welded}/{total}"
        )

    # ---------------- 行底色 / 悬停 ----------------
    def _row_bg(self, row: int) -> QColor | None:
        trow = self._table_row(row)
        selection = self.table.selectionModel()
        if selection is not None and selection.isRowSelected(trow, QModelIndex()):
            return QColor(self.SEL_BG)
        if trow == self._hover_row:
            return QColor(self.HOVER_BG)
        if trow % 2:
            return QColor(self.ALT_BG)
        return None

    def _repaint_rows(self, *_args) -> None:
        for cells in list(self._row_cells.values()):
            for cell in cells:
                try:
                    cell.update()
                except RuntimeError:
                    pass  # 行刚被重建，旧 cell 已删

    def _attach_hover(
        self, widget: QWidget, row: WeldRow, token: str, slot: StockSlot | None
    ) -> None:
        widget.setMouseTracking(True)
        widget.installEventFilter(self)
        self._hover[widget] = (row, token, slot)

    def _blank_clicked(self) -> None:
        self._click_token = ""
        if self._expanded_shown >= 0:
            self._collapse_inline(animate=False)
        self._clear_hover()

    def _handle_key(self, event) -> bool:
        if not hasattr(event, "key"):
            return False
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self._click_token = ""
            self._collapse_inline(animate=True)
            self._clear_hover()
            return True
        if self._mode == "search":
            if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
                self._move_selection(-1 if key == Qt.Key.Key_Up else 1)
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._toggle_inline_current()
                return True
            if key == Qt.Key.Key_Space:
                self._pick_current()
                return True
        else:
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
                if self._recommend_token:
                    self._complete_group(self._recommend_token)
                return True
        return False

    def _move_selection(self, step: int) -> None:
        current = self.table.currentRow()
        shown = self._shown_index(current) if current >= 0 else -1
        if shown is None or shown < 0:
            shown = 0 if step > 0 else len(self._shown) - 1
        else:
            shown = max(0, min(len(self._shown) - 1, shown + step))
        if not self._shown:
            return
        target = self._table_row(shown)
        if self._expanded_shown >= 0:
            self._collapse_inline(animate=False)
            target = self._table_row(shown)
        item = self.table.item(target, REF_COL)
        if item is None:
            return
        self.table.selectRow(target)
        self.table.scrollToItem(item)
        self._click_token = ""
        token = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if token:
            self.rowFocus.emit(token)

    def _toggle_inline_current(self) -> None:
        current = self.table.currentRow()
        shown = self._shown_index(current) if current >= 0 else None
        if shown is None:
            return
        token = self._shown[shown][1]
        if self._expanded_token == token:
            self._collapse_inline(animate=True)
        else:
            self._open_inline(shown)

    def _pick_current(self) -> None:
        if not self._shown:
            return
        shown = self._shown_index(self.table.currentRow())
        if shown is None:
            return
        row, token = self._shown[shown]
        key = self._active_slots.get(token)
        slot = None
        if key:
            slot = self._find_slot(row, key[0], key[1], key[2])
        if slot is None and row.slots:
            slot = row.slots[0]
        if slot is None:
            self._queue_mark(token, token not in self._welded)
            return
        picked = any(book[0] == token for book in self._solder_state)
        self._queue_pick(token, slot, not picked)

    def eventFilter(self, obj, event) -> bool:
        kind = event.type()
        if kind == QEvent.Type.KeyPress and (
            obj is self.table or obj is self.table.viewport() or obj in self._hover
        ):
            if self._handle_key(event):
                return True
        if obj is self.table:
            if kind in (QEvent.Type.KeyPress, QEvent.Type.Wheel):
                self._clear_hover()
            return super().eventFilter(obj, event)
        if obj is self.table.viewport() or obj in self._hover:
            if kind == QEvent.Type.MouseMove:
                self._hover_at(event.globalPosition().toPoint())
                return False
            if kind == QEvent.Type.Enter:
                self._hover_at(event.globalPosition().toPoint())
                return False
            if kind in (QEvent.Type.Leave, QEvent.Type.Hide):
                self._maybe_hide_tip()
                return False
            if kind == QEvent.Type.Wheel:
                self._clear_hover()
                return False
            if (
                kind == QEvent.Type.MouseButtonRelease
                and obj is self.table.viewport()
            ):
                pos = event.position().toPoint()
                if not self.table.indexAt(pos).isValid():
                    self._blank_clicked()
                    return False
            if kind == QEvent.Type.ToolTip:
                return True  # 挡掉系统自带的延迟 tooltip
            target = self._hover.get(obj) if isinstance(obj, QWidget) else None
            if target is not None and kind == QEvent.Type.MouseButtonDblClick:
                slot = target[2]
                if slot is not None:
                    self.locateRequested.emit(slot.box_id, slot.row, slot.col)
                    return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event) -> None:
        if self._handle_key(event):
            return
        super().keyPressEvent(event)

    def _tip_shown(self) -> bool:
        """浮层是不是显示着（面板本身没显示时也按“会显示”算，测试无头可用）。"""
        return self._tip.isVisibleTo(self)

    def _slotmap_shown(self) -> bool:
        return self._slotmap.isVisibleTo(self)

    @staticmethod
    def _slot_key(slot: StockSlot | None):
        return None if slot is None else (slot.box_id, slot.row, slot.col)

    @classmethod
    def _same_slot(cls, left: StockSlot | None, right: StockSlot | None) -> bool:
        return cls._slot_key(left) == cls._slot_key(right)

    def _cell_hover_slot(
        self, shown: int, trow: int, pos: QPoint
    ) -> tuple[StockSlot | None, QRect]:
        """「库位」列：只有压在某一行的文字上才算命中。"""
        cell = self.table.cellWidget(trow, SLOT_COL)
        lines = self._cell_lines.get(shown) or []
        if cell is None or not lines:
            return None, QRect()
        local = cell.mapFrom(self.table.viewport(), pos)
        cores: list[tuple[StockSlot | None, QRect]] = []
        for widget, slot, text in lines:
            top_left = widget.mapTo(cell, QPoint(0, 0))
            width = min(
                widget.width(), widget.fontMetrics().horizontalAdvance(text)
            )
            cores.append((slot, QRect(top_left.x(), top_left.y(), width, widget.height())))
        # 先按文字本体判定：相邻两行的 2px 容差会重叠，不让上一行抢下一行
        for slot, core in cores:
            if core.contains(local):
                top_left = cell.mapTo(self.table.viewport(), core.topLeft())
                return slot, QRect(top_left, core.size())
        for slot, core in cores:
            hit = core.adjusted(-2, -2, 2, 2)
            if hit.contains(local):
                top_left = cell.mapTo(self.table.viewport(), hit.topLeft())
                return slot, QRect(top_left, hit.size())
        return None, QRect()

    def _text_hit(self, trow: int, col: int, pos: QPoint) -> QRect:
        """位号/参数列：只压在文字上才算命中（左右 2px 容差）。"""
        rect = self.table.visualRect(self.table.model().index(trow, col))
        item = self.table.item(trow, col)
        if rect.isEmpty() or item is None:
            return QRect()
        metrics = self.table.fontMetrics()
        width = min(
            rect.width() - 16, metrics.horizontalAdvance(str(item.text() or ""))
        )
        line_h = metrics.height()
        top = rect.top() + (rect.height() - line_h) // 2
        hit = QRect(rect.left() + 8 - 2, top - 2, width + 4, line_h + 4)
        return hit if hit.contains(pos) else QRect()

    def _hover_at(self, global_pos: QPoint) -> None:
        """位号/参数 → 对比表；库位文字 → 库位图；展开时都不弹。"""
        viewport = self.table.viewport()
        pos = viewport.mapFromGlobal(global_pos)
        self._last_global = global_pos
        if self._expanded_token:
            self._hide_tips()
            return
        index = self.table.indexAt(pos)
        if not index.isValid():
            self._hide_tips()
            return
        trow = index.row()
        shown = self._shown_index(trow)
        if shown is None:
            self._hide_tips()
            return
        if index.column() == SLOT_COL:
            focus, hit = self._cell_hover_slot(shown, trow, pos)
            if focus is None or hit.isNull():
                self._hide_tips()
                return
            self._show_slotmap(focus, global_pos)
            return
        if index.column() in (REF_COL, NAME_COL):
            hit = self._text_hit(trow, index.column(), pos)
            if hit.isNull():
                self._hide_tips()
                return
            if (
                shown == self._hover_shown
                and self._tip_shown()
                and not self._slotmap.isVisible()
            ):
                self._tip.move_at(global_pos)
                return
            self._slotmap.hide()
            self._slotmap_slot = None
            self._hover_col = index.column()
            self._hover_hit = hit
            self._show_row_tip(shown, global_pos)
            return
        self._hide_tips()

    def _show_row_tip(
        self,
        index: int,
        pos: QPoint,
        focus: StockSlot | None = None,
        full: bool = True,
    ) -> None:
        if index < 0 or index >= len(self._shown):
            return
        row, token = self._shown[index]
        self._slotmap.hide()
        self._slotmap_slot = None
        signature = self._row_signature(row, token)
        # 同一行隐藏后再次悬停：直接重新显示已经建好的浮层。
        # 行数据/活动库位没变时不重建控件，也不重新画缩略图。
        if (
            self._tip_reuse is not None
            and self._tip_reuse[0] == index
            and self._tip_reuse[1] == token
            and self._tip_reuse[2] == signature
            and self._tip.blocks
        ):
            self._hover_shown = index
            self._hover_row = self._table_row(index)
            self._repaint_rows()
            self.table.viewport().update()
            self._tip.move_at(pos)
            self._tip.raise_()
            self._tip.show()
            self._tip_pending_rows = self._tip_reuse[3]
            self._tip_timer.start()
            return
        matched = bool(row.slots)
        if matched:
            pairs = [(slot, "") for slot in row.slots]
        else:
            pairs = [(slot, why) for slot, _score, why in row.suggestions]
        total = len(pairs)
        numbered = [
            (number, slot, why)
            for number, (slot, why) in enumerate(pairs, start=1)
        ]
        self._hover_shown = index
        self._hover_row = self._table_row(index)
        self._repaint_rows()
        self.table.viewport().update()
        # 第一张对比表同步画出来（出现 ≤5ms）；其余候选的规格计算和控件
        # 都留到下一拍，别让第一张被后面几块拖慢。
        first_spec = (
            self._block_spec(
                row, numbered[0][1], numbered[0][2], numbered[0][0], total,
                matched, token, with_thumb=False,
            )
            if numbered
            else None
        )
        self._tip.show_first([first_spec] if first_spec else [], pos)
        self._tip_slot = None
        self._tip_full = True
        self._tip_pending_rows = (
            (row, token, matched, total, numbered[1:])
            if first_spec and len(numbered) > 1
            else None
        )
        self._tip_reuse = (index, token, signature, self._tip_pending_rows)
        # 立即显示只带标题；字段表由 _tip_step 在下一拍补
        self._tip_timer.start()

    def _block_spec(
        self,
        row: WeldRow,
        slot: StockSlot,
        why: str,
        number: int,
        total: int,
        matched: bool,
        token: str,
        with_thumb: bool = True,
    ) -> _BlockSpec:
        qty = "—" if slot.qty is None else fmt_qty(slot.qty)
        if matched:
            title = (
                f"库位 {number} / {total} · {slot.box} {slot.label}"
                f" · 库存 {slot.pn} ×{qty}"
            )
        else:
            title = f"候选 {number} / {total} · {slot.box} {slot.label} · 库存 {qty}"
        pixmap = self._thumb_pix(slot, *SMALL_THUMB) if matched and with_thumb else None
        fields, part = self._compare_fields(row, slot)
        hint = ""
        retry_key = ""
        if part is None:
            if self._jlc_pending:
                hint = "正在获取嘉立创参数…"
            else:
                hint = "未获取嘉立创参数"
                retry_key = self._jlc_key(slot)
        note = (
            "按型号匹配，可能不是同一颗"
            if part is not None and part.matched_by == "keyword"
            else ""
        )
        key = (slot.box_id, slot.row, slot.col)
        show_action = bool(matched and total > 1)
        return _BlockSpec(
            slot,
            title,
            fields,
            why,
            matched,
            pixmap,
            note=note,
            hint=hint,
            retry_key=retry_key,
            retry=self._retry_jlc if retry_key else None,
            token=token,
            active=bool(
                matched
                and token in self._explicit_slots
                and self._active_slots.get(token) == key
            ),
            show_action=show_action,
            on_use=(
                (lambda t=token, s=slot: self._queue_active(t, s))
                if show_action
                else None
            ),
        )

    # ---------------- 嘉立创参数 ----------------
    @staticmethod
    def _jlc_key(slot: StockSlot) -> str:
        return (slot.lcsc or slot.pn or "").strip()

    def start_jlc_warm(self, keys) -> None:
        """把一批编号/型号丢进后台预热；UI 不等待，完成时发一次信号。"""
        todo: list[str] = []
        for raw in keys:
            key = (raw or "").strip()
            if key and key not in self._jlc_attempted:
                todo.append(key)
        if not todo:
            return
        self._jlc_attempted.update(todo)
        self._jlc_pending += 1
        future = self.jlc.warm(todo)
        future.add_done_callback(lambda _future: self.jlcWarmed.emit())

    def _on_jlc_warmed(self) -> None:
        self._jlc_pending = max(0, self._jlc_pending - 1)
        self._refresh_tip()

    def _refresh_tip(self) -> None:
        """参数到齐后原地重画已经打开的浮层。"""
        if self._hover_shown < 0 or not self._tip_shown():
            return
        self._tip_reuse = None
        self._show_row_tip(
            self._hover_shown,
            self._tip._pos,
            focus=self._tip_slot,
            full=self._tip_full,
        )

    def _jlc_peek(self, slot: StockSlot) -> JlcPart | None:
        """纯缓存查询；hover 路径绝不能走网络（首次请求要 1.3–2.9s）。"""
        key = self._jlc_key(slot)
        if not key:
            return None
        norm = key.upper() if re.match(r"^C\d+$", key, re.IGNORECASE) else key
        try:
            return self.jlc._fresh(norm)  # jlc.py 没有公开 peek，这是它的缓存入口
        except Exception:
            return None

    def _retry_jlc(self, key: str) -> None:
        """用户点「重试」：后台 refresh=True 拉一次，绝不阻塞 UI。"""
        key = (key or "").strip()
        if not key:
            return
        self._jlc_attempted.add(key)
        self._jlc_pending += 1

        def work() -> None:
            self.jlc.get(key, refresh=True)
            self.jlcWarmed.emit()

        threading.Thread(target=work, daemon=True).start()
        self._refresh_tip()

    def _compare_fields(
        self, row: WeldRow, slot: StockSlot
    ) -> tuple[list[tuple[str, str, str, bool]], JlcPart | None]:
        part = self._jlc_peek(slot)
        if part is None:
            fields = _block_fields(row, slot)
            if self._jlc_pending:
                # 预热中：参数列先占位，别让人以为是「没有」
                fields = [
                    (name, need, "…" if name == "参数" else cand, diff)
                    for name, need, cand, diff in fields
                ]
            return fields, None
        ours = {
            "value": plain(row.value),
            "footprint": plain(row.footprint),
            "pn": plain(row.model) or plain(row.value),
            "model": plain(row.model) or plain(row.value),
            "tolerance": "",
            "voltage": "",
            "brand": "",
        }
        fields = []
        for name, need, cand in compare_rows(part.category, ours, part):
            need = _cell_text(need)
            cand = _cell_text(cand)
            fields.append((name, need, cand, _row_diff(name, need, cand)))
        return fields, part

    def _tip_step(self) -> None:
        """第一块字段表 → 其余候选：都在浮层可见之后再补，不拖慢出现。"""
        if not self._tip_shown():
            self._tip_pending_rows = None
            return
        blocks = self._tip.blocks
        if blocks and not blocks[0].built:
            block = blocks[0]
            # 缩略图第一拍不画：先让浮层带标题出现，下一拍再把小盒子图补上
            if block.matched and block.pixmap is None and block.thumb is not None:
                pixmap = self._thumb_pix(block.slot, *SMALL_THUMB)
                if pixmap is not None:
                    block.pixmap = pixmap
                    block.thumb.setPixmap(pixmap)
            block.build_rows()
            self._tip.relayout()
            self._tip_timer.start()
            return
        rows = self._tip_pending_rows
        if rows:
            self._tip_pending_rows = None
            row, token, matched, total, rest = rows
            specs = [
                self._block_spec(row, slot, why, number, total, matched, token)
                for number, slot, why in rest
            ]
            self._tip.show_rest(specs)

    def _thumb_pix(self, slot: StockSlot, width: int, height: int) -> QPixmap | None:
        dpr = max(1.0, float(self.devicePixelRatioF()))
        key = (slot.box_id, slot.row, slot.col, width, height, round(dpr, 2))
        pixmap = self._tip_cache.get(key)
        if pixmap is not None:
            return pixmap
        box = self.store.box(slot.box_id)
        if box is None:
            return None
        pw, ph = max(1, int(round(width * dpr))), max(1, int(round(height * dpr)))
        inner = render_box_thumb(
            box, [(slot.row, slot.col)], max_width=pw, max_height=ph
        )
        # 固定缩略图槽位：盒子格子按实际宽高比居中放进去；按物理像素渲染
        image = QImage(pw, ph, QImage.Format_ARGB32)
        image.fill(QColor("#ffffff"))
        painter = QPainter(image)
        painter.drawImage((pw - inner.width()) // 2, (ph - inner.height()) // 2, inner)
        painter.end()
        pixmap = QPixmap.fromImage(image)
        pixmap.setDevicePixelRatio(dpr)
        # 不插值：1px 网格线保持清楚，不糊成一团
        pixmap = pixmap.scaled(
            width,
            height,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            THUMB_SCALE_MODE,
        )
        pixmap.setDevicePixelRatio(dpr)
        self._tip_cache[key] = pixmap
        self._thumb_renders += 1
        return pixmap

    def _cursor_pos(self) -> QPoint:
        return QCursor.pos()

    def _pointer_over_tip(self, margin: int = 0) -> bool:
        if not self._tip_shown():
            return False
        local = self._tip.mapFromGlobal(self._cursor_pos())
        return self._tip.rect().adjusted(-margin, -margin, margin, margin).contains(
            local
        )

    def _pointer_over_source_cell(self) -> bool:
        """光标还在触发浮层的那一段文字上（命中矩形自带 2px 容差）。"""
        if self._hover_hit.isNull():
            return False
        pos = self.table.viewport().mapFromGlobal(self._cursor_pos())
        return self._hover_hit.contains(pos)

    def _maybe_hide_tip(self, from_tip: bool = False) -> None:
        """离开源单元格/面板就收起；停在浮层上（或从格子挪向浮层的空隙里）不收起。"""
        if self._slotmap.isVisible():
            local = self.mapFromGlobal(self._last_global)
            if self._slotmap.geometry().contains(local):
                return
        if not self._tip_shown():
            self._clear_hover()
            return
        if from_tip:
            # 从浮层里出来：回到源单元格就继续显示，否则立刻收起
            if not self._pointer_over_source_cell():
                self._clear_hover()
            return
        if self._pointer_over_tip(20) or self._pointer_over_source_cell():
            return
        self._clear_hover()

    def _clear_hover(self) -> None:
        self._tip_pending_rows = None
        self._tip_slot = None
        self._tip_full = True
        self._hover_hit = QRect()
        if self._hover_row != -1 or self._hover_shown != -1:
            self._hover_row = -1
            self._hover_shown = -1
            self._repaint_rows()
            self.table.viewport().update()
        self._tip.hide()
        self._slotmap.hide()
        self._slotmap_slot = None

    def _on_scrolled(self, *_args) -> None:
        self._clear_hover()

    def resizeEvent(self, event) -> None:
        # 面板大小变了：浮层还开着就重新贴边定位，不越出面板
        if self._tip_shown():
            self._tip.relayout()
        super().resizeEvent(event)

    def hideEvent(self, event) -> None:
        self._clear_hover()
        super().hideEvent(event)


class WeldBridge(QObject):
    def __init__(self, page: "WeldPage"):
        super().__init__(page)
        self.page = page

    @Slot(str)
    def rowFocus(self, key: str) -> None:
        self.page.focus_panel_row(key)


def _load_qwebchannel_js() -> str:
    if QWebChannel is None:
        return ""
    file = QFile(":/qtwebchannel/qwebchannel.js")
    if not file.open(QIODevice.ReadOnly):
        return ""
    try:
        return bytes(file.readAll()).decode("utf-8")
    finally:
        file.close()


QWEBCHANNEL_JS = _load_qwebchannel_js()


class WeldPage(QWidget):
    locateRequested = Signal(int, int, int)
    onlineRequested = Signal()
    stockChanged = Signal()

    def __init__(self, store: Store, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self._rows: list[WeldRow] = []
        self._index = InventoryIndex([])
        self._index_loaded = False
        self._solder_state: dict[
            tuple[str, int, int, int], tuple[float | None, float]
        ] = {}
        self._welded: set[str] = set()
        # 用户点候选确认过的库位：行 token → 库位；不落库，只在本页有效
        self._manual: dict[str, StockSlot] = {}
        # 每行的活动库位：token → (box, row, col)；没有就默认第一个匹配库位
        self._active: dict[str, tuple[int, int, int]] = {}
        # 只有用户明确选过（点「用这个」/勾选/状态文件里存过）才在 UI 里标成已选中
        self._active_explicit: set[str] = set()
        self._active_reported: set[str] = set()
        self._native_ready = False
        self._restore_scheduled = False
        self._load_note = ""
        self._board_key = ""
        self._status_at = 0.0
        self._state = WeldState(state_path(store.path))
        self._web: QWidget | None = None
        self._using_web2 = False
        self._channel: QWebChannel | None = None
        self._bridge: WeldBridge | None = None
        self._path = ""
        self._gen = 0
        self._scraping = False
        self._scrape_token = 0
        self._loaded_once = False
        self._settings = QSettings("stockloc", "weld")
        self._last_path = self._settings.value("html", "", str)
        self._panel_open = True
        saved_ratio = self._settings.value("panel_ratio", None)
        try:
            self._panel_ratio = float(saved_ratio) if saved_ratio is not None else 0.0
        except (TypeError, ValueError):
            self._panel_ratio = 0.0
        saved_width = self._settings.value("panel_width", None)
        self._panel_width_saved = saved_width is not None or bool(self._panel_ratio)
        self._panel_width = (
            clamp_panel_width(saved_width)
            if saved_width is not None
            else PANEL_WIDTH_DEFAULT
        )
        self.setMinimumSize(*WINDOW_MIN)
        self._sizes_applied = False
        self._saving_split = False
        self._syncing = False
        self._picked_t = 0.0
        self._last_pick_ref = ""
        self._degraded = False
        self._saw_3d = False
        self._fit_bad = 0
        self._fit_token = 0
        self._httpd: http.server.ThreadingHTTPServer | None = None
        self._http_thread: threading.Thread | None = None

        self.jlc = JlcLookup(store.base_dir / "jlc_cache.json")
        self.panel = WeldPanel(store, lookup=self.jlc)
        self.panel.setMinimumWidth(PANEL_WIDTH_MIN)
        self.panel.rowFocus.connect(self._focus_page_row)
        self.panel.pickToggled.connect(self.set_slot_pick)
        self.panel.activePicked.connect(self.set_active_slot)
        self.panel.markToggled.connect(self.set_weld_mark)
        self.panel.candidatePicked.connect(self.use_suggested_slot)
        self.panel.locateRequested.connect(self.locateRequested)

        self.open_btn = QPushButton("打开立创焊接 HTML…")
        self.open_btn.setObjectName("accent")
        self.open_btn.clicked.connect(self.open_file)

        self.online_btn = QPushButton("立创在线")
        self.online_btn.clicked.connect(self.onlineRequested)

        self.file_label = QLabel("未加载")
        self.file_label.setObjectName("hint")
        self.file_label.setMinimumWidth(80)
        self.file_label.setMaximumWidth(240)

        self.reload_btn = QPushButton("重载")
        self.reload_btn.setEnabled(False)
        self.reload_btn.clicked.connect(self.reload)

        self.next_btn = QPushButton("开始下一块板")
        self.next_btn.setEnabled(False)
        self.next_btn.setToolTip("清空本板的勾选，已扣的库存保留")
        self.next_btn.clicked.connect(self.start_next_board)

        self.panel_btn = QPushButton("收起面板")
        self.panel_btn.setToolTip("收起 / 展开左侧焊接清单（Ctrl+Alt+W）")
        self.panel_btn.clicked.connect(self.toggle_panel)
        self._panel_shortcut = QShortcut(QKeySequence("Ctrl+Alt+W"), self)
        self._panel_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._panel_shortcut.activated.connect(self.toggle_panel)

        # 3D/简图的切换按钮被我们藏掉了，用这个按钮去点立创原生按钮
        self.view_btn = QPushButton("3D / 简图")
        self.view_btn.setToolTip("切换右侧 3D 与简图（调用立创原生按钮）")
        self.view_btn.setEnabled(False)
        self.view_btn.clicked.connect(self.toggle_view)

        self.status = QLabel("")
        self.status.setObjectName("hint")
        self.status.setMaximumWidth(430)
        self.status.setWordWrap(True)

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(self.open_btn)
        top.addWidget(self.online_btn)
        top.addWidget(self.file_label)
        top.addWidget(self.reload_btn)
        top.addWidget(self.next_btn)
        top.addWidget(self.panel_btn)
        top.addWidget(self.view_btn)
        top.addStretch(1)
        top.addWidget(self.status)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._make_empty())

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setObjectName("weldSplitter")
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(6)
        self.splitter.setStyleSheet(
            "#weldSplitter::handle:horizontal{background:#e6ebf4;"
            "border-radius:3px;margin:10px 0;}"
            "#weldSplitter::handle:horizontal:hover{background:#c7d3e8;}"
        )
        # 左 = 清单，右 = 立创 3D；分隔条拖动方向就是清单宽度
        self.splitter.addWidget(self.panel)
        self.splitter.addWidget(self.stack)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 3)
        self.splitter.setSizes([self._panel_width, 3 * self._panel_width])
        self.splitter.splitterMoved.connect(self._split_moved)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)
        layout.addLayout(top)
        layout.addWidget(self.splitter, 1)

        self._timer = QTimer(self)
        self._timer.setInterval(2000)
        self._timer.timeout.connect(self._scrape)

        self._3d_timer = QTimer(self)
        self._3d_timer.setInterval(2000)
        self._3d_timer.timeout.connect(self._try_3d)
        self._3d_tries = 0

        self.refresh_stock()

    # ---------------- 侧栏 ----------------
    def toggle_panel(self) -> None:
        """一键收起 / 展开左侧清单；收起时 3D 占满，展开时按记住的宽度恢复。"""
        self._panel_open = not self._panel_open
        self.panel.setVisible(self._panel_open)
        self.panel_btn.setText("收起面板" if self._panel_open else "展开面板")
        if not self._panel_open:
            self._resize_web()
            return
        total = max(self.splitter.width(), PANEL_WIDTH_MIN + 1)
        width = clamp_panel_width(self._panel_width)
        self._saving_split = True
        self.splitter.setSizes([width, max(total - width, 1)])
        self._saving_split = False
        self._resize_web()

    def _split_moved(self, _pos: int, _index: int) -> None:
        if self._saving_split or not self._panel_open:
            return
        width = self.panel.width()
        if width < PANEL_WIDTH_MIN:
            return
        self._panel_width = clamp_panel_width(width)
        self._panel_width_saved = True
        total = max(self.splitter.width(), 1)
        self._panel_ratio = self._panel_width / total
        self._settings.setValue("panel_ratio", self._panel_ratio)
        self._settings.setValue("panel_width", self._panel_width)
        # 3D 画布跟着 web view 改大小：让立创自己重算一次
        self._resize_web()

    def _resize_web(self) -> None:
        if self._web is not None:
            QTimer.singleShot(0, lambda: self._run_js(RESIZE_JS))

    # ---------------- 空状态 ----------------
    def _make_empty(self) -> QWidget:
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(30, 30, 30, 30)
        layout.setSpacing(14)
        layout.addStretch(1)

        title = QLabel("焊接辅助")
        title.setObjectName("section")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.empty_hint = QLabel(NO_WEB_TEXT if not HAVE_WEBVIEW else EMPTY_TEXT)
        self.empty_hint.setObjectName("hint")
        self.empty_hint.setWordWrap(True)
        self.empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_hint.setMaximumWidth(560)

        online = QPushButton("打开立创在线 EDA")
        online.setObjectName("accent")
        online.clicked.connect(self.onlineRequested)
        online.setEnabled(QWebEngineView is not None)

        button = QPushButton("打开立创焊接 HTML…")
        button.clicked.connect(self.open_file)
        button.setEnabled(HAVE_WEBVIEW)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(online)
        buttons.addWidget(button)
        buttons.addStretch(1)

        layout.addWidget(title)
        layout.addWidget(self.empty_hint, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addLayout(buttons)
        layout.addStretch(1)
        return box

    # ---------------- 本地 HTTP 服务 ----------------
    def _stop_http(self) -> None:
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
            except Exception:
                pass
            try:
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None
        self._http_thread = None

    def _load_via_http(self, file: Path) -> QUrl | None:
        """用本机临时 HTTP 服务加载 HTML；file:// 会阻止页面 fetch，3D 预览会黑。"""
        self._stop_http()
        handler = partial(_QuietHandler, directory=str(file.parent))
        try:
            self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        except OSError:
            return None
        self._httpd.daemon_threads = True
        self._http_thread = threading.Thread(
            target=self._httpd.serve_forever, daemon=True
        )
        self._http_thread.start()
        port = self._httpd.server_address[1]
        return QUrl(f"http://127.0.0.1:{port}/{quote(file.name)}")

    def _activate_3d(self) -> None:
        self._run_js(AUTO_3D_JS, self._on_3d)

    def _try_3d(self) -> None:
        self._3d_tries += 1
        if self._3d_tries > 12:
            self._3d_timer.stop()
            return
        self._activate_3d()

    def _on_3d(self, found) -> None:
        if found:
            self._saw_3d = True
            self._3d_timer.stop()
            # 切到 3D 后容器会换一次，马上把「只留 3D」的样式补回去
            QTimer.singleShot(200, self._apply_3d_only)

    def _apply_3d_only(self) -> None:
        """注入 / 更新我们自己的 style：只留 3D 画布占满，其他 DOM 只是 display:none。"""
        if self._web is None:
            return
        self._run_js(hide_js(self._degraded), self._after_hide)

    def _after_hide(self, applied) -> None:
        if applied:
            # 只有样式真的变了才让立创重算画布，避免每 2 秒抖动一次
            self._run_js(RESIZE_JS)
        self._check_fit()

    def _check_fit(self) -> None:
        self._fit_token += 1
        token = self._fit_token
        QTimer.singleShot(
            250,
            lambda: self._run_js(FIT_JS, lambda result: self._on_fit(token, result)),
        )

    def _on_fit(self, token: int, result) -> None:
        if token != self._fit_token or not isinstance(result, dict):
            return
        if self._degraded:
            return
        if result.get("ok"):
            self._fit_bad = 0
            return
        # 页面刚起来时画布还没初始化，别急着降级；连续 3 次（约 6 秒）都不行才降
        if not self._saw_3d and not result.get("mode3d") and self._3d_tries <= 12:
            return
        self._fit_bad += 1
        if self._fit_bad < 3:
            return
        # 画布没占满（0 或明显偏小）：降级露出立创原生工具条，别让用户对着空白
        self._degraded = True
        self._apply_3d_only()
        self._set_status("3D 未能占满，已保留原生控件")

    def toggle_view(self) -> None:
        """切 3D / 简图：点被隐藏的立创原生按钮，切完重新占满。"""
        if self._web is None:
            return

        def done(mode) -> None:
            if mode:
                self._set_status(f"已切换到{mode}视图")
            QTimer.singleShot(250, self._apply_3d_only)

        self._run_js(TOGGLE_VIEW_JS, done)

    def closeEvent(self, event) -> None:
        self._stop_http()
        self._3d_timer.stop()
        super().closeEvent(event)

    def open_file(self) -> None:
        start = str(Path(self._path).parent) if self._path else str(Path.home())
        path, _ = QFileDialog.getOpenFileName(
            self,
            "打开立创焊接辅助 HTML",
            start,
            "HTML (*.html *.htm);;所有文件 (*)",
        )
        if path:
            self.open_path(path)

    def open_path(self, path: str) -> None:
        file = Path(path)
        if not file.is_file():
            QMessageBox.warning(self, "无法打开", f"文件不存在：\n{file}")
            return
        if file.suffix.lower() not in {".html", ".htm"}:
            QMessageBox.warning(
                self, "文件类型不对", "请选择嘉立创焊接辅助工具导出的 .html 文件。"
            )
            return
        web = self._ensure_web()
        if web is None:
            return
        self._path = str(file)
        self._settings.setValue("html", self._path)
        self._gen += 1
        self._reset_board_state()
        self._3d_timer.stop()
        self.file_label.setText(
            self.file_label.fontMetrics().elidedText(
                file.name, Qt.TextElideMode.ElideMiddle, self.file_label.maximumWidth() - 8
            )
        )
        self.file_label.setToolTip(str(file))
        self.reload_btn.setEnabled(True)
        self.status.setText("正在加载立创焊接界面…")
        self.stack.setCurrentWidget(web)
        self._timer.start()
        url = self._load_via_http(file)
        if url is None:
            QMessageBox.warning(self, "无法打开", "本地预览服务启动失败。")
            return
        self._load_page(url)

    def _load_page(self, url: QUrl) -> None:
        if self._using_web2:
            self._web.load_url(url.toString())
        else:
            self._web.load(url)

    def reload(self) -> None:
        if self._web is not None and self._path:
            self._gen += 1
            self._reset_board_state()
            self.status.setText("正在重载…")
            self._web.reload()
            self._timer.start()
            self._3d_timer.stop()

    def _reset_board_state(self) -> None:
        """换板或重载：勾选等读到 BOM 后再按板子标识从状态文件装回来。"""
        self._rows = []
        self._solder_state.clear()
        self._welded.clear()
        self._manual.clear()
        self._active.clear()
        self._active_explicit.clear()
        self._active_reported.clear()
        self._native_ready = False
        self._restore_scheduled = False
        self._load_note = ""
        self._board_key = ""
        self._scraping = False
        self._scrape_token += 1
        self._degraded = False
        self._saw_3d = False
        self._fit_bad = 0
        self._picked_t = 0.0
        self._active.clear()
        self._active_explicit.clear()
        self._active_reported.clear()
        self.view_btn.setEnabled(False)
        self.panel.set_data([], {}, set())

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._sizes_applied:
            QTimer.singleShot(0, self._apply_panel_sizes)
        if self._loaded_once:
            return
        self._loaded_once = True
        if self._last_path and Path(self._last_path).is_file():
            QTimer.singleShot(0, lambda: self.open_path(self._last_path))

    def _apply_panel_sizes(self) -> None:
        """第一次显示时定清单宽度：比例优先（默认 56%，窄窗 50%）。"""
        if self._sizes_applied or not self._panel_open:
            return
        self._sizes_applied = True
        total = max(
            self.splitter.width(),
            self.width() - 28,
            PANEL_WIDTH_MIN + 1,
        )
        default_ratio = (
            PANEL_RATIO_NARROW if self.width() < WINDOW_MIN[0] else PANEL_RATIO
        )
        ratio = self._panel_ratio if self._panel_ratio > 0 else default_ratio
        width = clamp_panel_width(total * ratio)
        if width < PANEL_WIDTH_MIN and total >= PANEL_WIDTH_MIN:
            width = PANEL_WIDTH_MIN
        self._panel_width = width
        self._saving_split = True
        self.splitter.setSizes([width, max(total - width, 1)])
        self._saving_split = False

    def _ensure_web(self) -> QWidget | None:
        if self._web is not None:
            return self._web
        if QtWebView2Widget is not None:
            web = self._ensure_web2()
            if web is not None:
                return web
        return self._ensure_webengine()

    def _ensure_web2(self) -> QWidget | None:
        """默认视图：Edge 内核（WebView2）内嵌页面，3D 绘图走 GPU（WebGPU）。"""
        if self._bridge is None:
            self._bridge = WeldBridge(self)
        try:
            web = QtWebView2Widget(
                parent=self,
                js_apis={"rowFocus": self._bridge.rowFocus},
            )
        except Exception:
            return None
        web.bridge.initialization_done.connect(self._web2_init_done)
        web.bridge.domContentLoaded.connect(self._web2_loaded)
        self._web = web
        self._using_web2 = True
        self.stack.addWidget(web)
        return web

    def _web2_init_done(self, ok: bool, _message: str) -> None:
        if ok:
            return
        # WebView2 启动失败（多半没装 Edge WebView2 运行库），退到 Qt WebEngine
        failed = self._web
        self._web = None
        self._using_web2 = False
        if failed is not None:
            self.stack.removeWidget(failed)
        web = self._ensure_webengine()
        if web is None or not self._path:
            return
        self.stack.setCurrentWidget(web)
        QTimer.singleShot(0, lambda: self.open_path(self._path))

    def _ensure_webengine(self) -> QWidget | None:
        if QWebEngineView is None:
            self.empty_hint.setText(NO_WEB_TEXT)
            QMessageBox.warning(self, "缺少内嵌浏览器", NO_WEB_TEXT)
            return None
        self._web = QWebEngineView(self)
        settings = self._web.settings()
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, True
        )
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.JavascriptEnabled, True
        )
        for attr_name in (
            "WebGLEnabled",
            "Accelerated2dCanvasEnabled",
            "LocalContentCanAccessRemoteUrls",
        ):
            attr = getattr(QWebEngineSettings.WebAttribute, attr_name, None)
            if attr is not None:
                settings.setAttribute(attr, True)
        if QWebChannel is not None:
            self._channel = QWebChannel(self._web.page())
            if self._bridge is None:
                self._bridge = WeldBridge(self)
            self._channel.registerObject("stockloc", self._bridge)
            self._web.page().setWebChannel(self._channel)
        self._web.loadFinished.connect(self._load_finished)
        self.stack.addWidget(self._web)
        return self._web

    def _run_js(self, script: str, callback=None) -> None:
        """在内嵌页里执行 JS；两种内核都把页面返回值交给 callback。"""
        if self._web is None:
            return
        if self._using_web2:
            wrapped = "return (" + script + "\n)"
            if callback is None:
                self._web.evaluate_js(wrapped)
                return

            def done(result: dict) -> None:
                if isinstance(result, dict) and result.get("success"):
                    callback(result.get("result"))
                else:
                    callback(None)

            self._web.evaluate_js(wrapped, done)
        elif callback is None:
            self._web.page().runJavaScript(script)
        else:
            self._web.page().runJavaScript(script, callback)

    def _web2_loaded(self) -> None:
        self._run_js(CHANNEL_JS2)
        self._view_loaded()

    def _load_finished(self, ok: bool) -> None:
        if not ok:
            self.status.setText("焊接 HTML 加载失败；文件可能不完整。")
            return
        page = self._web.page() if self._web is not None else None
        if page is not None:
            if QWEBCHANNEL_JS:
                page.runJavaScript(QWEBCHANNEL_JS)
            page.runJavaScript(CHANNEL_JS)
        self._view_loaded()

    def _view_loaded(self) -> None:
        self.status.setText("已打开，正在读取 BOM…")
        self.view_btn.setEnabled(True)
        self._degraded = False
        QTimer.singleShot(800, self._scrape)
        QTimer.singleShot(300, self._apply_3d_only)
        self._3d_tries = 0
        self._3d_timer.start()

    # ---------------- 只读抓取 ----------------
    def _scrape(self) -> None:
        if self._web is None or not self._path or self._scraping:
            return
        # 每次轮询都确认「只留 3D」的 style 还在（页面重渲染后可能被冲掉）
        self._apply_3d_only()
        self._scraping = True
        self._scrape_token += 1
        token = self._scrape_token
        gen = self._gen
        # 页面忙的时候 runJavaScript 的回调可能一直不来；别让 2 秒轮询就此停摆
        QTimer.singleShot(10000, lambda: self._scrape_lost(token))
        self._run_js(SCRAPE_JS, lambda result: self._scrape_done(gen, result, token))

    def _scrape_lost(self, token: int) -> None:
        if token == self._scrape_token and self._scraping:
            self._scraping = False

    def _scrape_done(self, gen: int, result, token: int = 0) -> None:
        if token and token != self._scrape_token:
            return  # 迟到的旧结果：新一轮抓取已经开始了
        self._scraping = False
        if gen != self._gen or not result:
            return
        try:
            data = json.loads(result) if isinstance(result, str) else result
        except (TypeError, ValueError):
            self.status.setText("没有读懂焊接 HTML 里的 BOM。")
            return
        if not isinstance(data, dict):
            return
        self._consume_pick(data.get("picked"))
        rows = rows_from_scraped(data.get("tables") or [])
        if not rows and isinstance(data.get("pcbdata"), dict):
            rows = rows_from_pcbdata(data["pcbdata"])
        if not rows:
            if not self._rows:
                self.status.setText(
                    "没有读到 BOM 行；确认这是「焊接辅助工具 → 导出 → 离线 Html」的文件。"
                )
            return
        self._rows = rows
        self._match_rows()
        self._ensure_board()
        self._refresh_panel()
        self._warm_jlc()
        self._run_js(ROW_FOCUS_JS)
        self._restore_welded()
        # 每 2 秒都会重读一次 BOM，别把刚弹出来的提示冲掉
        if time.monotonic() - self._status_at > 5:
            self._set_status(self._load_note or f"已读取 {len(rows)} 项 BOM")

    def _set_status(self, text: str) -> None:
        self.status.setText(text)
        self._status_at = time.monotonic()

    # ---------------- 3D → 清单 ----------------
    def _consume_pick(self, picked) -> None:
        """轮询顺带读到的 3D 选中：t 变了才处理，同一个 t 不重复触发。"""
        if not isinstance(picked, dict):
            return
        try:
            t = float(picked.get("t") or 0)
        except (TypeError, ValueError):
            return
        ref = str(picked.get("ref") or "").strip()
        if not t or t == self._picked_t:
            return
        self._picked_t = t
        previous_ref = self._last_pick_ref
        self._last_pick_ref = ref
        if not ref:
            # 只有「3D 原来选中了某个位号 → 现在变空白」才算点了空白。
            # 轮询里 BOM 本来就没选中时会持续回传空 ref，不能每次都清掉
            # 面板的点击状态，否则第二次点击永远展开不了。
            if not previous_ref:
                return
            self.panel.collapse_inline(animate=True)
            self.panel._click_token = ""
            if self.panel.mode() == "recommend":
                token = self.panel.recommend_token()
                if token:
                    self._focus_page_row(token)
            return
        if self.panel.mode() == "recommend":
            return  # 推荐模式固定高亮当前组，不跟着 3D 点选
        self._focus_ref_from_3d(ref)

    def _focus_ref_from_3d(self, ref: str) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            result = self.panel.focus_ref(ref)
        finally:
            self._syncing = False
        if result == "missing":
            self._set_status(f"3D 里点的是 {ref}，BOM 里没有这一项")
        elif result == "cleared":
            self._set_status(f"已清除筛选以显示 {ref}")
        else:
            self._set_status(f"3D 里点了 {ref}，已定位到 BOM 行")

    def _warm_jlc(self) -> None:
        """这一板所有库位的立创编号/型号丢后台预热；UI 照常显示，不等待。"""
        keys: list[str] = []
        for row in self._rows:
            slots = list(row.slots) + [
                slot for slot, _score, _why in row.suggestions
            ]
            for slot in slots:
                keys.append(slot.lcsc or slot.pn)
        if keys:
            self.panel.start_jlc_warm(keys)

    def _match_rows(self) -> None:
        if not self._index_loaded:
            self._index = InventoryIndex.from_store(self.store)
            self._index_loaded = True
        for row in self._rows:
            token = self._row_token(row)
            manual = self._manual.get(token)
            if manual is not None:
                if self._slot_alive(manual):
                    row.slots = [manual]
                    row.suggestions = []
                    row.match_note = "手动确认的库位"
                    continue
                # 库位被清空了：这条手动确认作废，退回自动匹配
                self._manual.pop(token, None)
            slots, note = self._index.match(row)
            row.slots = slots
            row.match_note = note
            if slots:
                row.suggestions = []
                continue
            row.suggestions = self._index.suggest(row)
            if row.suggestions:
                row.match_note = f"候选 {len(row.suggestions)} 个（仅供参考，点一下确认）"
        self._resolve_active()

    def _resolve_active(self) -> None:
        """校验每行的活动库位：没有就默认第一个；原来那个没了就回退并提示一次。"""
        changed = False
        missing: list[str] = []
        for row in self._rows:
            token = self._row_token(row)
            if not row.slots:
                if self._active.pop(token, None) is not None:
                    changed = True
                continue
            keys = [(slot.box_id, slot.row, slot.col) for slot in row.slots]
            key = self._active.get(token)
            if key in keys:
                continue
            if key is not None:
                missing.append(token)
            self._active[token] = keys[0]
            changed = True
        if missing:
            for token in missing:
                if token in self._active_reported:
                    continue
                self._active_reported.add(token)
                self._set_status("活动库位不存在了，已回退到第一个匹配库位")
                break
        if changed and self._board_key:
            self._save_board()

    def _slot_alive(self, slot: StockSlot) -> bool:
        """候选/手动确认的库位还在不在当前库存里。"""
        return any(
            item.box_id == slot.box_id and item.row == slot.row
            and item.col == slot.col and item.pn == slot.pn
            for entry in self._index.entries
            for item in entry.slots
        )

    @staticmethod
    def _row_token(row: WeldRow) -> str:
        return "|".join(
            (",".join(row.refs), row.value, row.model, row.footprint)
        )

    # ---------------- 面板刷新 ----------------
    def _board_label(self) -> str:
        if not self._path:
            return "焊接面板"
        stem = Path(self._path).stem
        stem = re.sub(r"^(InteractiveBOM|iBOM)[_-]?", "", stem, flags=re.I)
        stem = re.sub(r"[_-]20\d{2}[-_]?\d{2}[-_]?\d{2}$", "", stem)
        return stem or "焊接面板"

    def _refresh_panel(self) -> None:
        items = [(row, self._row_token(row)) for row in self._rows]
        self.panel.set_data(
            items,
            self._solder_state,
            self._welded,
            self._active,
            self._active_explicit,
            board_title=self._board_label(),
        )

    # ---------------- 板子勾选状态（落盘） ----------------
    def _ensure_board(self) -> None:
        """第一次读到 BOM 时定下板子标识，并把这块板上次的勾选装回来。"""
        if self._board_key or not self._rows:
            return
        self._board_key = board_key(self._row_token(row) for row in self._rows)
        self.next_btn.setEnabled(True)
        restored, skipped, welded = self._restore_board(
            self._state.record(self._board_key)
        )
        self._resolve_active()
        parts = []
        if self._state.corrupt:
            parts.append("焊接记录文件读不出来，已从空状态开始")
        if restored:
            parts.append(f"已恢复 {restored} 项库位勾选（库存没有再扣）")
        if welded:
            parts.append(f"已恢复 {welded} 项「已焊接」")
        if skipped:
            parts.append(f"{skipped} 项记录与当前库存对不上，已跳过")
        self._load_note = "；".join(parts)

    def _restore_board(self, record: dict) -> tuple[int, int, int]:
        """把记录装进内存；库位没了或数量对不上的条目跳过，绝不写库存。"""
        by_token = {self._row_token(row): row for row in self._rows}
        restored = 0
        skipped = 0
        for item in record.get("solder") or []:
            token = item.get("token")
            row = by_token.get(token)
            if row is None:
                skipped += 1
                continue
            box_id, r, c = item["box"], item["row"], item["col"]
            if self._find_slot(row, box_id, r, c) is None:
                skipped += 1
                continue
            before = item.get("before")
            used = float(item.get("used") or 0)
            expect = (0.0 if before is None else float(before)) - used
            state = self.store.slot_state(box_id, r, c)
            qty = None if state is None else state["qty"]
            if qty is None or abs(float(qty) - expect) > 1e-6:
                skipped += 1
                continue
            self._solder_state[(token, box_id, r, c)] = (before, used)
            restored += 1
        welded = 0
        for token in record.get("welded") or []:
            if token in by_token:
                self._welded.add(token)
                welded += 1
        raw_active = record.get("active_slot")
        if isinstance(raw_active, dict):
            for token, pos in raw_active.items():
                if token not in by_token:
                    continue
                if not isinstance(pos, (list, tuple)) or len(pos) != 3:
                    continue
                try:
                    self._active[token] = (
                        int(pos[0]),
                        int(pos[1]),
                        int(pos[2]),
                    )
                    self._active_explicit.add(token)
                except (TypeError, ValueError):
                    continue
        self._sync_welded()
        return restored, skipped, len(self._welded)

    def _sync_welded(self) -> None:
        """匹配行的「已焊接」跟着库位勾选走：有勾选就算焊了，最后一个取消就不算。"""
        picked = {key[0] for key in self._solder_state}
        matched = {self._row_token(row) for row in self._rows if row.slots}
        self._welded = (self._welded - matched) | picked

    def _save_board(self) -> None:
        if not self._board_key:
            return
        self._sync_welded()
        record = {
            "saved_at": datetime.now().isoformat(timespec="seconds"),
            "title": Path(self._path).stem if self._path else "",
            "picked": {
                token: [box_id, row, col]
                for (token, box_id, row, col) in self._solder_state
            },
            "solder": [
                {
                    "token": token,
                    "box": box_id,
                    "row": row,
                    "col": col,
                    "before": before,
                    "used": used,
                }
                for (token, box_id, row, col), (before, used)
                in self._solder_state.items()
            ],
            "welded": sorted(self._welded),
            "active_slot": {
                token: [box_id, row, col]
                for token, (box_id, row, col) in self._active.items()
                if token in self._active_explicit
            },
        }
        if not self._state.set_board(self._board_key, record):
            self._set_status(f"焊接进度没能写入 {self._state.path.name}")

    def set_weld_mark(self, token: str, checked: bool) -> None:
        """没有库位的行：只记「这一颗焊了」，不扣也不写库存。"""
        row = next((item for item in self._rows if self._row_token(item) == token), None)
        if row is None:
            return
        self._load_note = ""
        if checked:
            self._welded.add(token)
        else:
            self._welded.discard(token)
        self._save_board()
        self._refresh_panel()
        self._apply_row_native(row, checked)
        self._set_status("已记录这一行焊了（没有库位，未扣库存）" if checked else "已取消这一行的已焊标记")

    def use_suggested_slot(self, token: str, box_id: int, row: int, col: int) -> None:
        """用户点了候选库位：把这一行改认这个库位。

        只改「这一行去哪拿料」，不动库存；扣库存仍然只发生在勾选「已焊接」时。
        """
        target = next(
            (item for item in self._rows if self._row_token(item) == token), None
        )
        if target is None:
            return
        slot = next(
            (
                item
                for entry in self._index.entries
                for item in entry.slots
                if item.box_id == int(box_id)
                and item.row == int(row)
                and item.col == int(col)
            ),
            None,
        )
        if slot is None:
            self._set_status("这个库位已经不在库存里了，没有改这一行")
            return
        self._manual[token] = slot
        target.slots = [slot]
        target.suggestions = []
        target.match_note = "手动确认的库位"
        self._active[token] = (int(box_id), int(row), int(col))
        self._active_explicit.add(token)
        self._load_note = ""
        self._refresh_panel()
        self._set_status(
            f"已把这一行改认 {slot.pn} · {slot.box} {slot.label}"
            "（未扣库存，勾选「已焊接」才扣）"
        )

    def _welded_keys(self) -> list[str]:
        """已焊接的行在立创表格里的行内容 key，用来点原生勾选框。"""
        return [row.key for row in self._rows if self._row_token(row) in self._welded]

    def _restore_welded(self) -> None:
        """抓取完成后，把这块板上次勾的「已焊接」点回去，让立创自己划线。"""
        if self._native_ready or self._restore_scheduled:
            return
        if not [key for key in self._welded_keys() if key]:
            self._native_ready = True
            return
        # 页面刚起来时立创还在初始化，点早了会被它自己弹回去，稍等一下再点
        self._restore_scheduled = True
        gen = self._gen
        QTimer.singleShot(600, lambda: self._restore_apply(gen))

    def _restore_apply(self, gen: int) -> None:
        """恢复前重新读一次已焊行：等这 600ms 里用户可能已经取消了某个勾选。"""
        if gen != self._gen:
            return
        self._restore_scheduled = False
        if self._native_ready:
            return
        keys = [key for key in self._welded_keys() if key]
        if not keys:
            self._native_ready = True
            return
        self._apply_welded(keys, True, gen)

    def _apply_row_native(self, row: WeldRow, checked: bool) -> None:
        if self._web is not None and row.key:
            self._apply_welded([row.key], checked)

    def _apply_welded(self, keys: list[str], checked: bool, gen: int | None = None) -> None:
        """按行内容把立创原生勾选框点成想要的状态，一次点一个、点完再补。"""
        gen = self._gen if gen is None else gen
        if gen != self._gen:
            return
        if self._web is None or not keys:
            self._native_ready = True
            self._restore_scheduled = False
            return
        self._welded_try({key: 0 for key in keys}, bool(checked), gen)

    def _welded_try(self, pending: dict[str, int], checked: bool, gen: int) -> None:
        if gen != self._gen:
            return
        if self._web is None or not pending:
            self._native_ready = True
            self._restore_scheduled = False
            return
        payload = json.dumps({"keys": list(pending), "checked": checked})
        js = WELDED_JS.replace("__PAYLOAD__", payload)
        self._run_js(js, lambda key: self._welded_clicked(gen, pending, checked, key))

    def _welded_clicked(
        self, gen: int, pending: dict[str, int], checked: bool, key
    ) -> None:
        if gen != self._gen:
            return
        if not isinstance(key, str) or not key:
            self._native_ready = True
            self._restore_scheduled = False
            return
        pending[key] = pending.get(key, 0) + 1
        if pending[key] >= 3:  # 点几次都不认（比如这行没有位号），放弃
            pending.pop(key, None)
        QTimer.singleShot(120, lambda: self._welded_try(pending, checked, gen))

    def start_next_board(self) -> None:
        """清空本板勾选，已扣的库存保留，准备焊下一块。"""
        if not self._board_key:
            self._set_status("还没有读到这块板的 BOM，没有可清空的勾选")
            return
        used = sum(amount for _before, amount in self._solder_state.values())
        if not self._ask_next_board():
            return
        welded_keys = [key for key in self._welded_keys() if key]
        self._solder_state.clear()
        self._welded.clear()
        self._active.clear()
        self._active_explicit.clear()
        self._active_reported.clear()
        self._load_note = ""
        self._state.drop(self._board_key)
        self._native_ready = True  # 刚清空的板子不需要再跑恢复
        self._restore_scheduled = False
        if welded_keys:
            self._apply_welded(welded_keys, False)
        self._resolve_active()
        self._refresh_panel()
        self._set_status(
            f"已为下一块板做好准备（库存保持已扣 {fmt_qty(used)} 件）"
        )

    def _ask_next_board(self) -> bool:
        answer = QMessageBox.question(
            self,
            "开始下一块板",
            NEXT_CONFIRM_TEXT,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    # ---------------- 页面 ↔ 面板 ----------------
    def _focus_page_row(self, token: str) -> None:
        if self._syncing:
            return  # 3D 自己带过来的选中，不要再点回去
        row = next((item for item in self._rows if self._row_token(item) == token), None)
        if row is None or not row.key or self._web is None:
            return
        js = PANEL_FOCUS_JS.replace("__KEY__", json.dumps(row.key))
        self._run_js(js)

    def focus_panel_row(self, key: str) -> None:
        """立创页面里点了某一行：面板高亮同一行。"""
        if key:
            self.panel.highlight(key)

    def set_slot_pick(
        self,
        token: str,
        box_id: int,
        row: int,
        col: int,
        checked: bool,
        qty: float = 0.0,
    ) -> None:
        """勾选面板里的某个库位：这一行的用量从这个库位扣；取消勾选精确恢复。"""
        self._load_note = ""
        row_obj = next((r for r in self._rows if self._row_token(r) == token), None)
        if row_obj is None:
            return
        key = (token, int(box_id), int(row), int(col))
        if checked:
            if key in self._solder_state:
                return
            slot = self._find_slot(row_obj, box_id, row, col)
            if slot is None:
                self.status.setText("这个库位不在这行里，未扣库存")
                self._refresh_panel()
                return
            need = float(qty) if qty and qty > 0 else float(row_obj.usage)
            if need <= 0:
                self.status.setText("这一行没有用量，未扣库存")
                self._refresh_panel()
                return
            state = self.store.slot_state(box_id, row, col)
            if state is None:
                self.status.setText("这个库位已经空了，未扣库存")
                self._refresh_panel()
                return
            original = state["qty"]
            # 同一行单选：先把这一行之前勾选的库位恢复，再扣这个库位
            restored = sum(
                self._restore_soldered(other)
                for other in [k for k in self._solder_state if k[0] == token]
            )
            current = 0.0 if original is None else float(original)
            self.store.set_slot_qtys(
                [(box_id, row, col, current - need)], action="焊接扣减"
            )
            self._solder_state[key] = (original, need)
            self._active[token] = (int(box_id), int(row), int(col))
            self._active_explicit.add(token)
            self.status.setText(
                f"已从 {self._slot_text(row_obj, box_id, row, col)} 扣库存 "
                f"{fmt_qty(need)}"
                + (f"（并恢复 {fmt_qty(restored)}）" if restored else "")
            )
            self.stockChanged.emit()
            self._save_board()
            self._refresh_panel()
            self._apply_row_native(row_obj, True)
            return

        amount = self._restore_soldered(key)
        if not amount:
            self._refresh_panel()
            return
        self._sync_welded()
        self.status.setText(
            f"已恢复 {self._slot_text(row_obj, box_id, row, col)} 库存 "
            f"{fmt_qty(amount)}"
        )
        self.stockChanged.emit()
        self._save_board()
        self._refresh_panel()
        self._apply_row_native(row_obj, token in self._welded)

    def set_active_slot(
        self, token: str, box_id: int, row: int, col: int
    ) -> None:
        """切换一行的活动库位；已勾选时先还旧库位再扣新库位，新库位没货就不切。"""
        target = next(
            (item for item in self._rows if self._row_token(item) == token), None
        )
        if target is None:
            return
        slot = self._find_slot(target, box_id, row, col)
        if slot is None:
            self._set_status("这个库位已经不在这行里了，未切换")
            return
        new_key = (int(box_id), int(row), int(col))
        if self._active.get(token) == new_key and token in self._active_explicit:
            return
        old_pick = next(
            (key for key in self._solder_state if key[0] == token), None
        )
        if old_pick is not None and old_pick[1:] == new_key:
            # 旧文件可能勾在“非默认”库位上：只把它标成活动库位，不再动库存
            self._active[token] = new_key
            self._active_explicit.add(token)
            self._save_board()
            self._refresh_panel()
            self.panel.update_tip_active(token, new_key)
            self._set_status(f"活动库位已改为 {slot.box} {slot.label}")
            return
        if old_pick is None:
            self._active[token] = new_key
            self._active_explicit.add(token)
            self._save_board()
            self._refresh_panel()
            self.panel.update_tip_active(token, new_key)
            self._set_status(
                f"活动库位已改为 {slot.box} {slot.label}（还没勾选，不扣库存）"
            )
            return
        used = float(self._solder_state[old_pick][1])
        state = self.store.slot_state(box_id, row, col)
        current = None if state is None else state["qty"]
        if current is None or float(current) < used:
            have = "数量未知" if current is None else f"现有 {fmt_qty(current)}"
            self._set_status(
                f"{slot.box} {slot.label} 没有库存（{have}，要扣 "
                f"{fmt_qty(used)}），未切换"
            )
            self._refresh_panel()
            return
        old_slot = self._find_slot(target, old_pick[1], old_pick[2], old_pick[3])
        old_text = (
            f"{old_slot.box} {old_slot.label}"
            if old_slot is not None
            else f"{old_pick[1]}:{old_pick[2]},{old_pick[3]}"
        )
        self._restore_soldered(old_pick)
        self.store.set_slot_qtys(
            [(box_id, row, col, float(current) - used)], action="更换库位扣减"
        )
        self._solder_state[(token, *new_key)] = (current, used)
        self._active[token] = new_key
        self._active_explicit.add(token)
        self.stockChanged.emit()
        self._save_board()
        self._sync_welded()
        self._refresh_panel()
        self.panel.update_tip_active(token, new_key)
        self._set_status(
            f"已改从 {slot.box} {slot.label} 扣 {fmt_qty(used)}"
            f"（原 {old_text} 已恢复）"
        )

    def _restore_soldered(self, key: tuple[str, int, int, int]) -> float:
        """把某一笔扣减按记录的原数量写回；没有记录返回 0。"""
        saved = self._solder_state.pop(key, None)
        if saved is None:
            return 0.0
        original, amount = saved
        self.store.set_slot_qtys(
            [(key[1], key[2], key[3], original)], action="焊接恢复"
        )
        return float(amount)

    @staticmethod
    def _find_slot(row: WeldRow, box_id: int, r: int, c: int):
        for slot in row.slots:
            if slot.box_id == box_id and slot.row == r and slot.col == c:
                return slot
        return None

    @classmethod
    def _slot_text(cls, row: WeldRow, box_id: int, r: int, c: int) -> str:
        slot = cls._find_slot(row, box_id, r, c)
        if slot is not None:
            return f"{slot.label} · {slot.box}"
        return f"{box_id}:{r},{c}"

    def refresh_stock(self) -> None:
        if not self._rows:
            self._index = InventoryIndex.from_store(self.store)
            self._index_loaded = True
            return
        self._index_loaded = False
        self._match_rows()
        self._refresh_panel()
