"""焊接页：左边是嘉立创焊接辅助 HTML，右边是本机的焊接面板（Qt 原生表格）。

不再往立创页面里插任何节点：每 2 秒只读抓取 BOM 文本，库位、勾选、候选和
缩略图全部画在 Qt 侧栏里。面板里的勾选是唯一的扣库存入口，并单向驱动立创
原生的「已焊接」勾选框（让它自己的划线 / 过滤 / 3D 跟随）。
"""

from __future__ import annotations

import http.server
import json
import sys
import threading
import time
from datetime import datetime
from functools import partial
from pathlib import Path
from urllib.parse import quote

from PySide6.QtCore import (
    QEvent,
    QFile,
    QIODevice,
    QObject,
    QPoint,
    QSettings,
    Qt,
    QTimer,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QColor,
    QCursor,
    QGuiApplication,
    QKeySequence,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..box_thumb import render_box_thumb
from ..store import Slot as StockSlot
from ..store import Store, fmt_qty
from ..weld import (
    InventoryIndex,
    WeldRow,
    plain,
    rows_from_pcbdata,
    rows_from_scraped,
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
  var windows = frameWindows();
  var pcbdata = null;
  for (var i = 0; i < windows.length; i++) {
    pcbdata = pcbFrom(windows[i]);
    if (pcbdata) break;
  }
  var tables = [];
  for (var i = 0; i < windows.length; i++) {
    try {
      var table = nativeTableFrom(windows[i].document) || tableFrom(windows[i].document);
      if (table) tables.push(table);
    } catch (e) {}
  }
  return JSON.stringify({ pcbdata: pcbdata, tables: tables });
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

FOOTER_TEXT = (
    "勾选框＝已焊接，并从该库位扣这一行的用量；同一行只认一个库位，取消勾选就恢复（库存可为负）。"
    "没有匹配库位的行只有「已焊」标记，不扣库存。"
    "状态「冲突」表示这行有多个库位，勾一个确认从哪盒扣。"
    "候选最多 3 条，点一下改用该库位（不扣库存，勾选才扣）。"
    "点清单一行会在右边 3D 里定位并高亮；鼠标停在清单任意一行显示盒子缩略图和详情，"
    "双击库位跳到库位图。右侧只显示 3D 图。"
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

# 左侧清单宽度：默认按 3D:清单 = 2:1，但首次打开至少给 440，四列才放得下；
# 拖动分隔条时改，存在 QSettings("stockloc","weld")/panel_width
PANEL_WIDTH_DEFAULT = 440
PANEL_WIDTH_MIN = 320
PANEL_WIDTH_MAX = 1100

STATUS_COLORS = {
    "已焊": "#197a45",
    "冲突": "#9a5b00",
    "未匹配": "#8b95a7",
    "待焊": "#55607a",
}
STATUS_TIPS = {
    "已焊": "这一行已焊：勾选的库位已经扣过用量",
    "冲突": "多个库位都有这颗料，勾一个确认从哪盒扣；勾选前不扣库存",
    "未匹配": "没有匹配到本机库位：只有「已焊」标记，不扣库存",
    "待焊": "已匹配到库位，勾选库位即扣库存",
}


def clamp_panel_width(value) -> int:
    """面板宽度夹到可用范围；读不出数字时回默认值。"""
    try:
        width = int(round(float(value)))
    except (TypeError, ValueError):
        return PANEL_WIDTH_DEFAULT
    return max(PANEL_WIDTH_MIN, min(PANEL_WIDTH_MAX, width))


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


def _row_caption(row: WeldRow) -> str:
    value = plain(row.value)
    model = plain(row.model)
    lines = [
        "位号：" + (", ".join(row.refs) if row.refs else "—"),
        "参数：" + (value or "—"),
    ]
    if model and model != value:
        lines.append("型号：" + model)
    if row.footprint:
        lines.append("封装（BOM）：" + row.footprint)
    lines.append(f"需求：{row.usage} 个")
    if row.slots:
        lines.append("库位：")
        for item in row.slots:
            qty = f" ×{fmt_qty(item.qty)}" if item.qty is not None else " 数量未知"
            lines.append(f"  {item.box} {item.label}{qty}")
        if row.stock_text:
            lines.append("库存合计：" + row.stock_text)
    else:
        lines.append("库位：没有匹配到")
    if row.match_note:
        lines.append(row.match_note)
    return "\n".join(lines)


def _row_status(row: WeldRow, token: str, welded: set[str]) -> str:
    if token in welded:
        return "已焊"
    if not row.slots:
        return "未匹配"
    if len(row.slots) > 1:
        return "冲突"
    return "待焊"


class _LinkLabel(QLabel):
    """候选库位：可点击的文字，点击即确认改用这个库位。"""

    clicked = Signal()

    def __init__(self, text: str, parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setWordWrap(True)
        self.setStyleSheet("color:#a86400;")

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class _ThumbTip(QWidget):
    """自绘的缩略图浮层：盒子格子图 + 库位详情，跟着鼠标出现在面板旁边。"""

    def __init__(self, parent: QWidget):
        super().__init__(
            parent, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)
        self.image = QLabel()
        self.caption = QLabel()
        self.caption.setWordWrap(True)
        self.caption.setMaximumWidth(320)
        self.caption.setStyleSheet("color:#4a5468;font-size:11px;")
        layout.addWidget(self.image)
        layout.addWidget(self.caption)
        self.setObjectName("weldThumbTip")
        self.setStyleSheet(
            "#weldThumbTip{background:#ffffff;border:1px solid #c9d2e3;"
            "border-radius:8px;}"
        )

    def show_at(self, image, caption: str, pos: QPoint) -> None:
        if image is None:
            self.image.clear()
            self.image.hide()
        else:
            self.image.setPixmap(QPixmap.fromImage(image))
            self.image.show()
        self.caption.setText(caption)
        self.adjustSize()
        self.move_at(pos)
        self.show()

    def move_at(self, pos: QPoint) -> None:
        """只跟着鼠标挪位置，不重画缩略图（避免同一行移动时闪烁）。"""
        screen = QGuiApplication.screenAt(pos) or QGuiApplication.primaryScreen()
        x, y = pos.x() + 16, pos.y() + 16
        if screen is not None:
            area = screen.availableGeometry()
            x = min(x, area.right() - self.width() - 8)
            y = min(y, area.bottom() - self.height() - 8)
            x = max(area.left() + 8, x)
            y = max(area.top() + 8, y)
        self.move(x, y)


class WeldPanel(QWidget):
    """右侧面板：Qt 原生表格，显示 BOM 行、库位勾选、候选和状态。"""

    rowFocus = Signal(str)          # 面板点行 → 页面定位（token）
    pickToggled = Signal(str, int, int, int, bool)  # token, box, row, col, checked
    markToggled = Signal(str, bool)  # 没有库位的行：只记已焊
    candidatePicked = Signal(str, int, int, int)
    locateRequested = Signal(int, int, int)

    def __init__(self, store: Store, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self._items: list[tuple[WeldRow, str]] = []
        self._solder_state: dict = {}
        self._welded: set[str] = set()
        self._signature = None
        self._hover: dict[QWidget, tuple[WeldRow, StockSlot, str]] = {}
        self._hover_row = -1
        self._shown: list[tuple[WeldRow, str]] = []
        self._thumb_cache: dict[tuple[int, int, int], object] = {}
        self._tip = _ThumbTip(self)

        self.title = QLabel("焊接面板")
        self.title.setObjectName("section")
        self.stats = QLabel("已定位 0/0 · 已焊 0")
        self.stats.setObjectName("summary")

        self.search = QLineEdit()
        self.search.setPlaceholderText("按位号 / 参数 / 型号过滤")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._rebuild)

        self.only_matched = QCheckBox("只用已匹配")
        self.only_matched.setToolTip("隐藏没有匹配到本机库位的行")
        self.only_matched.toggled.connect(self._rebuild)
        self.only_unwelded = QCheckBox("只看未焊接")
        self.only_unwelded.setToolTip("隐藏已经勾选过（已焊）的行")
        self.only_unwelded.toggled.connect(self._rebuild)

        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(self.title)
        head.addStretch(1)
        head.addWidget(self.stats)

        filters = QHBoxLayout()
        filters.setSpacing(10)
        filters.addWidget(self.search, 1)
        filters.addWidget(self.only_matched)
        filters.addWidget(self.only_unwelded)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["元件", "库位", "候选", "状态"])
        self.table.verticalHeader().setVisible(False)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        header = self.table.horizontalHeader()
        header.setHighlightSections(False)
        for col, width in ((0, 150), (3, 54)):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
            self.table.setColumnWidth(col, width)
        header.setMinimumSectionSize(30)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.cellClicked.connect(self._cell_clicked)
        self.table.verticalScrollBar().valueChanged.connect(self._hide_tip)
        # 整行都能悬停：表格本身不接收鼠标移动事件，要装在 viewport 上
        self.table.setMouseTracking(True)
        self.table.viewport().setMouseTracking(True)
        self.table.viewport().installEventFilter(self)

        footer = QLabel(FOOTER_TEXT)
        footer.setObjectName("hint")
        footer.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(7)
        layout.addLayout(head)
        layout.addLayout(filters)
        layout.addWidget(self.table, 1)
        layout.addWidget(footer)

    # ---------------- 数据 ----------------
    def set_data(
        self,
        items: list[tuple[WeldRow, str]],
        solder_state: dict,
        welded: set[str],
    ) -> None:
        self._items = list(items)
        self._solder_state = solder_state
        self._welded = set(welded)
        signature = self._make_signature()
        if signature != self._signature:
            self._signature = signature
            self._rebuild()
        self._update_stats()

    def _make_signature(self) -> tuple:
        out = []
        for row, token in self._items:
            picked = tuple(
                sorted(
                    (key[1], key[2], key[3])
                    for key in self._solder_state
                    if key[0] == token
                )
            )
            out.append(
                (
                    token,
                    tuple(row.refs),
                    row.value,
                    row.model,
                    row.footprint,
                    row.usage,
                    tuple(
                        (slot.box_id, slot.row, slot.col, slot.box, slot.label, slot.qty)
                        for slot in row.slots
                    ),
                    tuple(
                        (slot.box_id, slot.row, slot.col, round(score, 2), why)
                        for slot, score, why in row.suggestions
                    ),
                    token in self._welded,
                    picked,
                )
            )
        return tuple(out)

    # ---------------- 表格 ----------------
    def _visible(self) -> list[tuple[WeldRow, str]]:
        keyword = self.search.text().strip().lower()
        matched_only = self.only_matched.isChecked()
        unwelded_only = self.only_unwelded.isChecked()
        out = []
        for row, token in self._items:
            if matched_only and not row.slots:
                continue
            if unwelded_only and token in self._welded:
                continue
            if keyword:
                blob = " ".join(
                    [",".join(row.refs), row.value, row.model, row.footprint]
                ).lower()
                if keyword not in blob:
                    continue
            out.append((row, token))
        return out

    def _rebuild(self, *_args) -> None:
        self._hide_tip()
        self._hover_row = -1
        token_at = self._selected_token()
        scroll = self.table.verticalScrollBar().value()
        self._hover.clear()
        # setRowCount(0) 会一并删掉格子里的控件，避免旧勾选框留在表里
        self.table.setRowCount(0)
        rows = self._visible()
        self._shown = rows
        self.table.setRowCount(len(rows))
        for index, (row, token) in enumerate(rows):
            self._fill_row(index, row, token)
        if token_at:
            self._select_token(token_at, scroll=False)
        self.table.verticalScrollBar().setValue(scroll)
        self._update_stats()

    def _fill_row(self, index: int, row: WeldRow, token: str) -> None:
        refs = ", ".join(row.refs) if row.refs else "—"
        value = plain(row.value)
        model = plain(row.model)
        if value and model.startswith(value):
            model = ""  # 立创「器件型号」常把参数再抄一遍（47uF 详情），别重复显示
        params = " · ".join(
            text for text in (value, model) if text
        ) or "—"
        # 位号可以截断（完整内容在 tooltip 里）；两行固定高度，长位号不会把下一行挤花
        metrics = self.table.fontMetrics()
        width = max(40, self.table.columnWidth(0) - 12)
        refs_text = metrics.elidedText(refs, Qt.TextElideMode.ElideRight, width)
        params_text = metrics.elidedText(
            f"{params} · {row.usage} 个", Qt.TextElideMode.ElideRight, width
        )
        item = QTableWidgetItem(f"{refs_text}\n{params_text}")
        item.setData(Qt.ItemDataRole.UserRole, token)
        self.table.setItem(index, 0, item)

        self.table.setCellWidget(index, 1, self._slot_cell(row, token))
        self.table.setCellWidget(index, 2, self._suggestion_cell(row, token))

        status_text = _row_status(row, token, self._welded)
        status = QTableWidgetItem(status_text)
        status.setForeground(QColor(STATUS_COLORS[status_text]))
        status.setToolTip(STATUS_TIPS[status_text])
        self.table.setItem(index, 3, status)

        # 行高按库位 / 候选条数算：格子里是可以换行的控件，别让 QTableWidget 只给一行
        height = max(48, 24 * len(row.slots) + 8)
        if row.suggestions and not row.slots:
            height = max(height, 24 * len(row.suggestions[:3]) + 20)
        self.table.setRowHeight(index, height)

    def _slot_cell(self, row: WeldRow, token: str) -> QWidget:
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(2)
        if not row.slots:
            mark = QCheckBox("已焊")
            mark.setChecked(token in self._welded)
            mark.setToolTip("这一行没有匹配到库位：只记已焊，不扣库存")
            mark.toggled.connect(
                lambda checked, t=token: self._queue_mark(t, bool(checked))
            )
            layout.addWidget(mark)
            none = QLabel("无库位")
            none.setObjectName("hint")
            none.setToolTip("没有匹配到本机库位")
            layout.addWidget(none)
            return box
        for slot in row.slots:
            line = QWidget()
            row_layout = QHBoxLayout(line)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(4)
            pick = QCheckBox()
            picked = (token, slot.box_id, slot.row, slot.col) in self._solder_state
            pick.setChecked(picked)
            pick.setToolTip(_slot_caption(row, slot))
            pick.toggled.connect(
                lambda checked, t=token, s=slot: self._queue_pick(t, s, bool(checked))
            )
            text = QLabel(f"{slot.box} {slot.label}")
            text.setWordWrap(True)
            text.setToolTip(_slot_caption(row, slot))
            self._attach_hover(pick, row, slot)
            self._attach_hover(text, row, slot)
            row_layout.addWidget(pick, 0, Qt.AlignmentFlag.AlignTop)
            row_layout.addWidget(text, 1)
            layout.addWidget(line)
        return box

    def _suggestion_cell(self, row: WeldRow, token: str) -> QWidget:
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(2)
        if row.slots or not row.suggestions:
            layout.addWidget(QLabel("—"))
            return box
        for slot, _score, why in row.suggestions[:3]:
            link = _LinkLabel(f"{slot.pn} · {slot.box} {slot.label}")
            extra = "\n".join(
                text for text in (why, "点一下＝改用这个库位（不扣库存，勾选才扣）") if text
            )
            link.setToolTip(extra)
            link.clicked.connect(
                lambda _=False, t=token, s=slot: self._queue_candidate(t, s)
            )
            self._attach_hover(link, row, slot, extra)
            layout.addWidget(link)
        note = QLabel("仅供参考，点一下确认")
        note.setObjectName("hint")
        layout.addWidget(note)
        return box

    def _queue_pick(self, token: str, slot: StockSlot, checked: bool) -> None:
        """隔一拍再回写：面板重建会删掉正在发信号的勾选框，先让它的处理函数退栈。"""
        QTimer.singleShot(
            0,
            lambda: self.pickToggled.emit(
                token, slot.box_id, slot.row, slot.col, bool(checked)
            ),
        )

    def _queue_mark(self, token: str, checked: bool) -> None:
        QTimer.singleShot(0, lambda: self.markToggled.emit(token, bool(checked)))

    def _queue_candidate(self, token: str, slot: StockSlot) -> None:
        QTimer.singleShot(
            0,
            lambda: self.candidatePicked.emit(
                token, slot.box_id, slot.row, slot.col
            ),
        )

    def _cell_clicked(self, row_index: int, _column: int) -> None:
        item = self.table.item(row_index, 0)
        if item is None:
            return
        token = item.data(Qt.ItemDataRole.UserRole)
        if token:
            self.rowFocus.emit(str(token))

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
            item = self.table.item(index, 0)
            if item is None or item.data(Qt.ItemDataRole.UserRole) != token:
                continue
            self.table.selectRow(index)
            if scroll:
                self.table.scrollToItem(item)
            return

    def _update_stats(self) -> None:
        total = len(self._items)
        located = sum(1 for row, _token in self._items if row.slots)
        welded = len({token for _row, token in self._items if token in self._welded})
        self.stats.setText(f"已定位 {located}/{total} · 已焊 {welded}")

    # ---------------- 缩略图浮层 ----------------
    def _attach_hover(
        self, widget: QWidget, row: WeldRow, slot: StockSlot, extra: str = ""
    ) -> None:
        widget.installEventFilter(self)
        self._hover[widget] = (row, slot, extra)

    def eventFilter(self, obj, event) -> bool:
        if obj is self.table.viewport():
            return self._viewport_hover(event)
        target = self._hover.get(obj) if isinstance(obj, QWidget) else None
        if target is not None:
            if event.type() == QEvent.Type.ToolTip:
                self._show_thumb(target[0], target[1], target[2], event.globalPos())
                return True
            if event.type() == QEvent.Type.MouseButtonDblClick:
                slot = target[1]
                self.locateRequested.emit(slot.box_id, slot.row, slot.col)
                return True
            if event.type() == QEvent.Type.Hide:
                self._hide_tip()
            elif event.type() == QEvent.Type.Leave:
                # 在格子里从勾选框挪到文字不算离开这一行，别把浮层闪没
                viewport = self.table.viewport()
                if not viewport.rect().contains(
                    viewport.mapFromGlobal(QCursor.pos())
                ):
                    self._hover_row = -1
                    self._hide_tip()
        return super().eventFilter(obj, event)

    def _viewport_hover(self, event) -> bool:
        """「元件」列悬停：整行都能弹出缩略图 + 详情，跟随鼠标移动，移出即消失。"""
        kind = event.type()
        if kind in (QEvent.Type.Leave, QEvent.Type.Hide):
            self._hover_row = -1
            self._hide_tip()
            return False
        if kind == QEvent.Type.ToolTip:
            index = self.table.indexAt(event.pos())
            if not index.isValid():
                return False
            self._show_row_tip(index.row(), event.globalPos())
            return True  # 挡掉 QTableWidget 自己的纯文字 tooltip
        if kind == QEvent.Type.MouseMove:
            pos = event.position().toPoint()
            index = self.table.indexAt(pos)
            if not index.isValid():
                self._hover_row = -1
                self._hide_tip()
                return False
            if index.row() == self._hover_row and self._tip.isVisible():
                self._tip.move_at(event.globalPosition().toPoint())
            else:
                self._show_row_tip(index.row(), event.globalPosition().toPoint())
        return False

    def _show_row_tip(self, index: int, pos: QPoint) -> None:
        if index < 0 or index >= len(self._shown):
            return
        row = self._shown[index][0]
        self._hover_row = index
        slot, extra = self._tip_slot(row)
        if slot is None:
            self._tip.show_at(None, _row_caption(row), pos)
            return
        if len(row.slots) > 1:
            extra = (
                f"多库位：共 {len(row.slots)} 个，这里显示第一个；勾选前请确认用哪盒"
                + ("\n" + extra if extra else "")
            )
        self._show_thumb(row, slot, extra, pos)

    @staticmethod
    def _tip_slot(row: WeldRow) -> tuple[StockSlot | None, str]:
        """悬停用哪个库位：优先已匹配的第一个，没有就借第一条候选。"""
        if row.slots:
            return row.slots[0], ""
        if row.suggestions:
            return row.suggestions[0][0], "候选库位（尚未确认，勾选前请核对）"
        return None, ""

    def _show_thumb(
        self, row: WeldRow, slot: StockSlot, extra: str, pos: QPoint
    ) -> None:
        key = (slot.box_id, slot.row, slot.col)
        image = self._thumb_cache.get(key)
        if image is None:
            box = self.store.box(slot.box_id)
            if box is None:
                return
            image = render_box_thumb(box, [(slot.row, slot.col)])
            self._thumb_cache[key] = image
        caption = _slot_caption(row, slot)
        if extra:
            caption += "\n" + extra
        self._tip.show_at(image, caption, pos)

    def _hide_tip(self, *_args) -> None:
        if self._tip.isVisible():
            self._tip.hide()

    def hideEvent(self, event) -> None:
        self._hide_tip()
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
        saved_width = self._settings.value("panel_width", None)
        self._panel_width_saved = saved_width is not None
        self._panel_width = (
            clamp_panel_width(saved_width)
            if saved_width is not None
            else PANEL_WIDTH_DEFAULT
        )
        self._sizes_applied = False
        self._saving_split = False
        self._degraded = False
        self._saw_3d = False
        self._fit_bad = 0
        self._fit_token = 0
        self._httpd: http.server.ThreadingHTTPServer | None = None
        self._http_thread: threading.Thread | None = None

        self.panel = WeldPanel(store)
        self.panel.setMinimumWidth(PANEL_WIDTH_MIN)
        self.panel.rowFocus.connect(self._focus_page_row)
        self.panel.pickToggled.connect(self.set_slot_pick)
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
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(8)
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
        self._native_ready = False
        self._restore_scheduled = False
        self._load_note = ""
        self._board_key = ""
        self._scraping = False
        self._scrape_token += 1
        self._degraded = False
        self._saw_3d = False
        self._fit_bad = 0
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
        """第一次显示时定清单宽度：记住的值优先，否则默认清单约占 1/3。"""
        if self._sizes_applied or not self._panel_open:
            return
        self._sizes_applied = True
        total = max(self.splitter.width(), PANEL_WIDTH_MIN + 1)
        if self._panel_width_saved:
            width = clamp_panel_width(self._panel_width)
        else:
            width = max(440, min(PANEL_WIDTH_MAX, total // 3))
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
        # 页面重渲染会换掉表体：每次抓取都补挂一次点击监听（重复调用是幂等的）
        self._run_js(ROW_FOCUS_JS)
        self._restore_welded()
        # 每 2 秒都会重读一次 BOM，别把刚弹出来的提示冲掉
        if time.monotonic() - self._status_at > 5:
            self._set_status(self._load_note or f"已读取 {len(rows)} 项 BOM")

    def _set_status(self, text: str) -> None:
        self.status.setText(text)
        self._status_at = time.monotonic()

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
    def _refresh_panel(self) -> None:
        items = [(row, self._row_token(row)) for row in self._rows]
        self.panel.set_data(items, self._solder_state, self._welded)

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
        self._load_note = ""
        self._state.drop(self._board_key)
        self._native_ready = True  # 刚清空的板子不需要再跑恢复
        self._restore_scheduled = False
        if welded_keys:
            self._apply_welded(welded_keys, False)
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
