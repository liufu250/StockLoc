"""焊接页：左边是嘉立创焊接辅助 HTML，右边是本机的焊接面板（Qt 原生表格）。

不再往立创页面里插任何节点：每 2 秒只读抓取 BOM 文本，库位、勾选、候选和
缩略图全部画在 Qt 侧栏里。面板里的勾选是唯一的扣库存入口，并单向驱动立创
原生的「已焊接」勾选框（让它自己的划线 / 过滤 / 3D 跟随）。
"""

from __future__ import annotations

import http.server
import json
import re
import sys
import threading
import time
import zipfile
from dataclasses import replace
from datetime import datetime
from functools import partial
from pathlib import Path
from urllib.parse import quote

from PySide6.QtCore import (
    QEvent,
    QFile,
    QIODevice,
    QEasingCurve,
    QModelIndex,
    QObject,
    QPoint,
    QPointF,
    QPropertyAnimation,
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
    QIcon,
    QKeySequence,
    QPainter,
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
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .. import board_files, board_scene, gerber, html_match
from ..bom import natural_key, package_of, split_spec
from ..electrical_check import GREEN, ORANGE, RED, check_candidate
from ..machine import MachineStore, coverage, machine_path
from ..machine import parse_placements, read_text
from ..smtez import SmtezFeeder, feeder_for
from ..store import Slot as StockSlot
from ..store import Store, fmt_qty
from ..weld import (
    InventoryIndex,
    PHASE_FIRST,
    PHASE_SECOND,
    SIDE_BOTTOM,
    SIDE_TOP,
    WeldRow,
    is_through_hole,
    norm_token,
    parse_passive_text,
    passive_from_pn,
    pkg_key,
    plain,
    recommend_sorted,
    refs_summary,
    row_phase,
    row_to_dict,
    rows_from_dicts,
    rows_from_pcbdata,
    rows_from_scraped,
    same_type_refs,
    search_hit,
    side_label,
    spec_line,
    split_faces,
    tolerance_text,
    value_column,
    voltage_text,
)
from ..weld_html import HtmlSourceStore, html_path
from ..weld_state import WeldState, board_key, state_path
from .board_image import from_data_url, normalize, stale
from .board3d import Board3DView
from .gerber_view import FabBoardView, placement_marks
from .machine_dialog import MachineDialog
from .shortcuts import keys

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
  function selectedRef(doc) {
    var body = doc.getElementById("founded");
    if (!body) return "";
    var trs = body.querySelectorAll("tbody tr");
    for (var i = 0; i < trs.length; i++) {
      var ref = pickRow(trs[i]);
      if (ref) return ref;
    }
    return "";
  }
  function pushPick(doc) {
    // 事件驱动：只在用户点完 3D 后读一次页面自己的选中态，然后主动回传。
    // 不再靠 2 秒轮询去扫 DOM 背景色。
    var ref = selectedRef(doc);
    var ts = Date.now();
    window.__weldPicked = { ref: ref, t: ts };
    var api = null;
    try {
      api = window.stockloc || (window.top && window.top.stockloc);
    } catch (e) {}
    if (api && api.boardRef) api.boardRef(ref, ts);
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
        // 等页面自己更新选中态（50ms）再读位号；空白也回传空 ref。
        setTimeout(function () { pushPick(doc); }, 50);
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

# 清掉立创 BOM 行上的选中态；切推荐组时先 clear 再 focus 新组。
CLEAR_PANEL_FOCUS_JS = r"""
(function () {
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
      tr.setAttribute("aria-selected", "false");
      tr.classList.remove("selected");
      tr.classList.remove("active");
      tr.classList.remove("highlight");
    }
  }
  return true;
})()
"""

# 清高亮 + 聚焦是同一个表达式，给 WebView2 的 _run_js 包一层 return (...) 也能执行。
# 之前把两个 IIFE 用分号拼起来，WebEngine 能跑，WebView2 会得到非法 JS，静默不聚焦。
FOCUS_ROW_JS = (
    "(function () {"
    + CLEAR_PANEL_FOCUS_JS
    + ";\n  return "
    + PANEL_FOCUS_JS
    + ";\n})()"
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
    },
    boardRef: function (ref, ts) {
      window.qtwebview2.api.boardRef(String(ref || ""), Number(ts) || 0);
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

# 板图：立创 3D 画布抓一张 PNG 存进板子库。WebView2 的截屏接口在 pythonnet 里调不动，
# 但画布本身就是 WebGL，toDataURL 能拿到同样的一帧；挑面积最大、真正显示着的那个画布。
BOARD_IMAGE_JS = r"""
(function () {
  var best = null;
  var area = 0;
  var all = document.querySelectorAll("canvas");
  for (var i = 0; i < all.length; i++) {
    var c = all[i];
    var w = c.width || c.clientWidth || 0;
    var h = c.height || c.clientHeight || 0;
    if (w < 240 || h < 180) continue;
    var box = c.getBoundingClientRect();
    if (box.width < 120 || box.height < 100) continue;
    var style = window.getComputedStyle(c);
    if (style.display === "none" || style.visibility === "hidden") continue;
    if (parseFloat(style.opacity || "1") < 0.05) continue;
    if (w * h <= area) continue;
    var url = "";
    try { url = c.toDataURL("image/png"); } catch (err) { url = ""; }
    if (!url || url.length < 512) continue;
    best = { w: w, h: h, url: url };
    area = w * h;
  }
  if (!best) return JSON.stringify({ ok: false });
  return JSON.stringify({ ok: true, w: best.w, h: best.h, url: best.url });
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

# 立创原生「适应全部(K)」：画布藏起来初始化时相机会按 0 尺寸算，露脸后
# 就成了「大白底中间一个小板子」；点一次这个按钮相机会按真实画布重新铺满。
# 按钮被我们的 HIDE_CSS 藏了，但 click 照样能触发（display:none 不影响派发）。
FIT_ALL_JS = r"""
(function () {
  var icon = document.querySelector('[class*="adapt-window-icon"]');
  if (!icon) return false;
  icon.click();
  return true;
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


# 已焊组在页面里的绿色：只加 class，不碰 DOM 结构。蓝选中行优先，绿只留描边。
WELDED_CSS = (
    "tr.sl-welded{background-color:#e7f7ee!important;}"
    "tr.sl-welded>td{color:#197a45!important;}"
    "tr.sl-welded>td:first-child{box-shadow:inset 3px 0 0 #22a06b!important;}"
    "tr.sl-welded[style*='e6f7ff'],"
    "tr.sl-welded[style*='rgb(230, 247, 255)'],"
    "tr.sl-welded.selected,"
    "tr.sl-welded.active,"
    "tr.sl-welded[aria-selected='true']{background-color:#e6f7ff!important;}"
    "tr.sl-welded[style*='e6f7ff']>td,"
    "tr.sl-welded[style*='rgb(230, 247, 255)']>td,"
    "tr.sl-welded.selected>td,"
    "tr.sl-welded.active>td,"
    "tr.sl-welded[aria-selected='true']>td{color:#1b2331!important;}"
    "tr.sl-welded[style*='e6f7ff']>td:first-child,"
    "tr.sl-welded[style*='rgb(230, 247, 255)']>td:first-child,"
    "tr.sl-welded.selected>td:first-child,"
    "tr.sl-welded.active>td:first-child,"
    "tr.sl-welded[aria-selected='true']>td:first-child{"
    "box-shadow:inset 3px 0 0 #2f6fed,inset 6px 0 0 #22a06b!important;}"
)

# 一次调用传整组 refs：在页面里按位号行加 / 去 sl-welded，并顺手维护样式节点。
# MutationObserver 只负责页面重渲染后把 class 补回来，不再从 Python 逐位号发脚本。
WELDED_REFS_JS = (
    "(function (refs) {"
    + _TEXT_HELPERS
    + r"""
  var wanted = {};
  for (var i = 0; i < refs.length; i++) {
    var ref = String(refs[i] || "").trim().toUpperCase();
    if (ref) wanted[ref] = true;
  }
  function ensureStyle(doc) {
    var style = doc.getElementById("stockloc-welded");
    if (!style) {
      style = doc.createElement("style");
      style.id = "stockloc-welded";
      (doc.head || doc.documentElement).appendChild(style);
    }
    if (style.textContent !== __CSS__) style.textContent = __CSS__;
  }
  function mark(doc) {
    var body = doc.getElementById("founded");
    if (!body) return 0;
    var marked = 0;
    var trs = body.querySelectorAll("tr");
    for (var r = 0; r < trs.length; r++) {
      var tr = trs[r];
      var hit = false;
      var cells = tr.children;
      for (var c = 1; c < cells.length && c < 3 && !hit; c++) {
        var words = textOf(cells[c]).toUpperCase().split(/[\s,，;；、/]+/);
        for (var w = 0; w < words.length; w++) {
          if (words[w] && wanted[words[w]]) { hit = true; break; }
        }
      }
      if (hit) {
        tr.classList.add("sl-welded");
        marked++;
      } else {
        tr.classList.remove("sl-welded");
      }
    }
    return marked;
  }
  function docs() {
    var list = [document];
    var frames = document.querySelectorAll("iframe");
    for (var i = 0; i < frames.length; i++) {
      try { if (frames[i].contentDocument) list.push(frames[i].contentDocument); } catch (e) {}
    }
    return list;
  }
  function applyAll() {
    var all = docs();
    var marked = 0;
    for (var d = 0; d < all.length; d++) {
      try { ensureStyle(all[d]); marked += mark(all[d]); } catch (e) {}
    }
    return marked;
  }
  window.__stocklocWeldedRefs = refs || [];
  // 已焊组在 3D 里染绿；当前行选中仍是立创自己的蓝色高亮。
  // setModelChecked 的 ID 必须和 SIDE_PREVIEW_FN 一样按 designator_info 拼，
  // 否则引擎找不到模型，只会 console.error。
  var WELD_GREEN = { r: 0.13, g: 0.63, b: 0.35 };
  function windows() {
    var list = [window];
    var frames = document.querySelectorAll("iframe");
    for (var i = 0; i < frames.length; i++) {
      try { if (frames[i].contentWindow) list.push(frames[i].contentWindow); } catch (e) {}
    }
    return list;
  }
  function indexIds(w) {
    var files = (w && w.files) || null;
    if (files && w.__stocklocSideIndexFor === files && w.__stocklocSideIndex) {
      return w.__stocklocSideIndex;
    }
    var index = { top: {}, bottom: {} };
    var data = null;
    try {
      var store = (w && w.files) || {};
      for (var key in store) {
        try {
          var outer = typeof store[key] === "string" ? JSON.parse(store[key]) : store[key];
          if (!outer || !outer.data) continue;
          var inner = typeof outer.data === "string" ? JSON.parse(outer.data) : outer.data;
          if (inner && inner.designator_info) { data = inner; break; }
        } catch (e) {}
      }
    } catch (e) {}
    if (!data) return index;
    function add(map, des, uid) {
      if (!des) return;
      var key = String(des).toUpperCase();
      var list = map[key];
      if (!list) { list = []; map[key] = list; }
      if (list.indexOf(uid) < 0) list.push(uid);
    }
    // 引擎 modelIndex 的键是「层名-组名-序号」：实机（WebView2）里是
    // top-default-1 / bottom-default-1，旧版按 T-/B- 拼的 ID 会 console.error
    // 「找不到器件」，颜色根本不会生效。两套都发，哪个拼法对得上就亮哪个。
    function addIds(map, des, setName, index, layer) {
      add(map, des, layer + "-" + setName + "-" + index);
      add(map, des, (layer === "top" ? "T-" : "B-") + setName + "-" + index);
    }
    var groups = data.designator_info || [];
    for (var g = 0; g < groups.length; g++) {
      var sets = groups[g].set || [];
      var top = groups[g].top || [];
      var bot = groups[g].bottom || [];
      for (var ss = 0; ss < sets.length; ss++) {
        var setName = String((sets[ss] && sets[ss].name) || "");
        for (var t = 0; t < top.length; t++) {
          addIds(index.top, top[t] && top[t].des, setName, t + 1, "top");
        }
        for (var b = 0; b < bot.length; b++) {
          addIds(index.bottom, bot[b] && bot[b].des, setName, b + 1, "bottom");
        }
      }
    }
    if (files) {
      w.__stocklocSideIndexFor = files;
      w.__stocklocSideIndex = index;
    }
    return index;
  }
  function applyGreen() {
    var all = windows();
    var maps = [];
    var shared = null;
    for (var i = 0; i < all.length; i++) {
      var one = indexIds(all[i]);
      maps.push(one);
      if (!shared && ((one.top && Object.keys(one.top).length) || (one.bottom && Object.keys(one.bottom).length))) {
        shared = one;
      }
    }
    for (var i = 0; i < all.length; i++) {
      var w = all[i];
      var bus = w._MSG_BUS_;
      if (!bus || !bus.rpcCall) continue;
      var index = maps[i];
      var hasOwn = (index.top && Object.keys(index.top).length) || (index.bottom && Object.keys(index.bottom).length);
      if (!hasOwn) index = shared || index;
      var next = {};
      for (var n = 0; n < refs.length; n++) {
        var ref = String(refs[n] || "").trim().toUpperCase();
        if (!ref) continue;
        if (index.top && index.top[ref]) {
          for (var t = 0; t < index.top[ref].length; t++) next[index.top[ref][t]] = true;
        }
        if (index.bottom && index.bottom[ref]) {
          for (var b = 0; b < index.bottom[ref].length; b++) next[index.bottom[ref][b]] = true;
        }
      }
      var previous = w.__stocklocGreenIds || [];
      for (var p = 0; p < previous.length; p++) {
        if (!next[previous[p]]) {
          try { bus.rpcCall("/engine/model/setModelChecked", [previous[p], false]); } catch (e) {}
        }
      }
      var ids = Object.keys(next);
      for (var q = 0; q < ids.length; q++) {
        try { bus.rpcCall("/engine/model/setModelChecked", [ids[q], true, WELD_GREEN, true]); } catch (e) {}
      }
      w.__stocklocGreenIds = ids;
    }
  }
  function scheduleGreen() {
    if (window.__stocklocGreenTimer) return;
    window.__stocklocGreenTimer = setTimeout(function () {
      window.__stocklocGreenTimer = 0;
      try { applyGreen(); } catch (e) {}
    }, 120);
  }
  try { applyGreen(); } catch (e) {}
  var marked = applyAll();
  try {
    if (window.__stocklocWeldObserver) window.__stocklocWeldObserver.disconnect();
    var observer = new MutationObserver(function () { applyAll(); scheduleGreen(); });
    observer.observe(document.body || document.documentElement, {
      childList: true,
      subtree: true
    });
    window.__stocklocWeldObserver = observer;
  } catch (e) {}
  return marked;
})(__REFS__)
"""
)


def welded_refs_js(refs: list[str] | tuple[str, ...]) -> str:
    """整组位号一次注入；CSS / refs 都用 json 转义。"""
    return WELDED_REFS_JS.replace("__CSS__", json.dumps(WELDED_CSS)).replace(
        "__REFS__", json.dumps(list(refs))
    )


# 悬停「顶面/底面/直插」分类、或选中一组时，在 3D 里点亮这一组元件：
# 顶层染蓝、底层染橙，两层分开看。传空清掉。
#
# 位号 → 立创 UniqueID：引擎 modelIndex 的键是
#   [层名("top"/"bottom"), set 名, 该层数组里的序号(从 1 开始)].join("-")
# 实机（WebView2 + 立创离线导出）里就是 top-default-1 / bottom-default-1。
# 早期版本按 T-/B- 拼（照着 loadComponent 源码推的），实机对不上：那条
# setModelChecked 只会 console.error「找不到器件」，颜色根本不生效——这就是
# 「点了元件同类不高亮」的根因。为了兼容另一种拼法，两套 ID 都发一遍，
# 引擎认哪个就亮哪个（对不上的那条只是一行 console.error，无副作用）。
#
# 高亮 ID 存在 window.__stocklocSideIds，每层的颜色存在 __stocklocSideColors。
SIDE_PREVIEW_FN = (
    "(function (payload) {"
    + r"""
  var TOP_COLOR = { r: 0.16, g: 0.55, b: 1.0 };
  var BOTTOM_COLOR = { r: 1.0, g: 0.45, b: 0.1 };
  function names(list) {
    var map = {};
    list = list || [];
    for (var i = 0; i < list.length; i++) {
      var name = String(list[i] || "").trim().toUpperCase();
      if (name) map[name] = true;
    }
    return map;
  }
  var topWanted = {}, bottomWanted = {}, side = "";
  if (payload && typeof payload.length === "number") {
    // 兼容只给一串位号的老调用：两层都查，能对上哪层就点亮哪层
    topWanted = names(payload);
    bottomWanted = names(payload);
  } else if (payload) {
    topWanted = names(payload.top);
    bottomWanted = names(payload.bottom);
    side = String(payload.side || "");
  }
  function windows() {
    var list = [window];
    var frames = document.querySelectorAll("iframe");
    for (var i = 0; i < frames.length; i++) {
      try { if (frames[i].contentWindow) list.push(frames[i].contentWindow); } catch (e) {}
    }
    return list;
  }
  function indexIds(w) {
    var files = (w && w.files) || null;
    // window.files 是几百 KB 的双层 JSON，解析一次就缓存；换板时对象会换，自动失效
    if (files && w.__stocklocSideIndexFor === files && w.__stocklocSideIndex) {
      return w.__stocklocSideIndex;
    }
    var index = { top: {}, bottom: {} };
    var data = null;
    try {
      var store = (w && w.files) || {};
      for (var key in store) {
        try {
          var outer = typeof store[key] === "string" ? JSON.parse(store[key]) : store[key];
          if (!outer || !outer.data) continue;
          var inner = typeof outer.data === "string" ? JSON.parse(outer.data) : outer.data;
          if (inner && inner.designator_info) { data = inner; break; }
        } catch (e) {}
      }
    } catch (e) {}
    if (!data) return index;
    function add(map, des, uid) {
      if (!des) return;
      var key = String(des).toUpperCase();
      var list = map[key];
      if (!list) { list = []; map[key] = list; }
      if (list.indexOf(uid) < 0) list.push(uid);
    }
    // 和 WELDED_REFS_JS 一样：引擎认的是「层名-组名-序号」，T-/B- 那套实机
    // 对不上（console.error 找不到器件），两套都发才不会白跑一趟
    function addIds(map, des, setName, index, layer) {
      add(map, des, layer + "-" + setName + "-" + index);
      add(map, des, (layer === "top" ? "T-" : "B-") + setName + "-" + index);
    }
    var groups = data.designator_info || [];
    for (var g = 0; g < groups.length; g++) {
      var sets = groups[g].set || [];
      var top = groups[g].top || [];
      var bot = groups[g].bottom || [];
      // 每个 set 条目都会把同一层数组重走一遍；重复的自动去重
      for (var s = 0; s < sets.length; s++) {
        var setName = String((sets[s] && sets[s].name) || "");
        for (var t = 0; t < top.length; t++) {
          addIds(index.top, top[t] && top[t].des, setName, t + 1, "top");
        }
        for (var b = 0; b < bot.length; b++) {
          addIds(index.bottom, bot[b] && bot[b].des, setName, b + 1, "bottom");
        }
      }
    }
    if (files) {
      w.__stocklocSideIndexFor = files;
      w.__stocklocSideIndex = index;
    }
    return index;
  }
  function hasKeys(map) {
    for (var key in map) return true;
    return false;
  }
  // 切到这一面：立创自己的「顶层/底层」就是给相机 setDirect 一个方向。
  // 传 null 让引擎取默认相机（getCamere 里 !id 就是 singleCamera）。
  function flipCamera(w, isTop) {
    var bus = w._MSG_BUS_;
    if (!bus || !bus.rpcCall) return;
    try { bus.rpcCall("/engine/camera/setDirect", [null, !!isTop]); } catch (e) {}
    try {
      // 顺手通知页面自己的 isFront 状态，别让它以为还停在另一面
      if (bus.publish) bus.publish("/engine/camera/changeDirect", !!isTop);
    } catch (e) {}
  }
  var all = windows();
  var maps = [];
  var shared = null;
  for (var i = 0; i < all.length; i++) {
    var one = indexIds(all[i]);
    maps.push(one);
    if (!shared && (hasKeys(one.top) || hasKeys(one.bottom))) shared = one;
  }
  var result = { top: 0, bottom: 0, applied: 0 };
  for (var i = 0; i < all.length; i++) {
    var w = all[i];
    var bus = w._MSG_BUS_;
    if (!bus || !bus.rpcCall) continue;
    var index = maps[i];
    if (!hasKeys(index.top) && !hasKeys(index.bottom)) index = shared || index;
    var nextColor = {};
    var wants = [
      { names: topWanted, ids: index.top, color: TOP_COLOR, layer: "top" },
      { names: bottomWanted, ids: index.bottom, color: BOTTOM_COLOR, layer: "bottom" }
    ];
    for (var q = 0; q < wants.length; q++) {
      var want = wants[q];
      for (var name in want.names) {
        var ids = want.ids[name];
        if (!ids) continue;
        for (var k = 0; k < ids.length; k++) nextColor[ids[k]] = want;
      }
    }
    var previous = w.__stocklocSideIds || [];
    var nextIds = Object.keys(nextColor);
    var colors = {};
    for (var n = 0; n < nextIds.length; n++) {
      var uid = nextIds[n];
      var color = nextColor[uid].color;
      // 每次都重新上色：立创页面自己也会调 setModelChecked（同一种青色），
      // 点行、点空白时会把我们的颜色顶掉；这里补回来才不会被它盖住。
      colors[uid] = color.r + "," + color.g + "," + color.b;
      bus.rpcCall("/engine/model/setModelChecked", [uid, true, color, true]);
      // 层名不再看前缀：两套 ID 拼法（top-… / T-…）都会发
      if (nextColor[uid].layer === "top") result.top++; else result.bottom++;
    }
    for (var p = 0; p < previous.length; p++) {
      if (!(previous[p] in nextColor)) {
        bus.rpcCall("/engine/model/setModelChecked", [previous[p], false]);
      }
    }
    w.__stocklocSideIds = nextIds;
    w.__stocklocSideColors = colors;
    // 点「顶面」就把板子转到顶面看，点「底面」转到背面；正反面都有的组不转。
    if (side === "top" || side === "bottom") {
      var isTop = side === "top";
      if (w.__stocklocSideView !== isTop) {
        w.__stocklocSideView = isTop;
        flipCamera(w, isTop);
      }
    } else if (!nextIds.length) {
      // 高亮全清掉：把「已经替用户转过面」的记录作废，下次点某一面还会转
      w.__stocklocSideView = null;
    }
  }
  result.applied = result.top + result.bottom;
  if (!result.applied && (hasKeys(topWanted) || hasKeys(bottomWanted))) {
    console.warn(
      "[stockloc] 3D 分层高亮没找到元件：window.files 里没有可用的 designator_info"
    );
  }
  return result;
})"""
)

SIDE_PREVIEW_JS = SIDE_PREVIEW_FN + "(__PAYLOAD__)"


def side_preview_js(
    top: list[str] | tuple[str, ...] = (),
    bottom: list[str] | tuple[str, ...] = (),
    side: str = "",
) -> str:
    """生成分层高亮脚本：顶层位号染蓝、底层位号染橙。

    `side` 给 "top"/"bottom" 时顺便把 3D 转到那一面（和立创自己的
    「切换到顶层/底层」一样走 `/engine/camera/setDirect`）。
    只给一串位号的老写法（`side_preview_js(["R1"])`）两层都查一遍。
    """
    side = side if side in ("top", "bottom") else ""
    payload = {
        "top": list(top or ()),
        "bottom": list(bottom or ()),
        "side": side,
    }
    return SIDE_PREVIEW_JS.replace("__PAYLOAD__", json.dumps(payload))


def side_preview_js_refs(refs: list[str] | tuple[str, ...]) -> str:
    """老调用入口：只给一串位号（工具脚本用），两层都查、不转视角。"""
    return SIDE_PREVIEW_JS.replace("__PAYLOAD__", json.dumps(list(refs)))


SIDE_WATCH_FN = """(function (win) {
  if (win.__stocklocSideWatch) return true;
  var timer = 0;
  function repaint() {
    var payload = win.__stocklocSidePayload;
    var apply = win.__stocklocSideApply;
    if (!payload || !apply) return;
    var top = payload.top || [];
    var bottom = payload.bottom || [];
    if (!top.length && !bottom.length) return;
    try {
      apply({ top: top, bottom: bottom, side: payload.side || "" });
    } catch (e) {}
  }
  function soon(delay) {
    if (timer) clearTimeout(timer);
    timer = setTimeout(function () { timer = 0; repaint(); }, delay || 80);
  }
  var bus = win._MSG_BUS_;
  var hooked = false;
  if (bus && typeof bus.subscribe === "function") {
    // 鼠标扫到元件上：立创会把那一颗换成它自己的青色，我们这一组的颜色得留着
    bus.subscribe("/engine/model/hover", function () { soon(60); });
    // 鼠标离开那一颗：立创这时会 setModelChecked(false)，连我们的颜色一起关掉，
    // 退出后必须把原来那一组补回来，否则底层（或顶层）的高亮就只剩被扫过那颗
    bus.subscribe("/engine/model/hoverCancel", function () { soon(60); });
    // 左键点完：立创要重排一遍选中状态，排完再补一次
    bus.subscribe("/engine/leftClick", function () { soon(140); });
    hooked = true;
  }
  var doc = win.document;
  if (doc && doc.addEventListener) {
    doc.addEventListener("mouseout", function (ev) {
      // relatedTarget 还在页面里说明只是换了个元素，不算离开 3D 画面
      if (ev && ev.relatedTarget && ev.relatedTarget.nodeType === 1) return;
      soon(60);
    }, true);
    doc.addEventListener("mouseleave", function () { soon(60); }, true);
    hooked = true;
  }
  // 引擎还没起来时别记「已经挂过」：下一次注入再试一遍
  if (hooked) win.__stocklocSideWatch = true;
  return hooked;
})(window)"""


def apply_side_js(
    top: list[str] | tuple[str, ...] = (),
    bottom: list[str] | tuple[str, ...] = (),
    side: str = "",
) -> str:
    """点亮这些位号，并把这一组记在页面上，等立创自己动手之后补回来。

    立创的悬停 / 点选都会自己调 `setModelChecked`（颜色是它那套青色），
    补一次的时机交给 `SIDE_WATCH_FN` 挂到引擎总线上的监听。空 payload 也会
    记下来（表示当前没有分组高亮），这样补的时候不会把旧颜色又画回来。
    """
    payload = json.dumps(
        {
            "top": list(top or ()),
            "bottom": list(bottom or ()),
            "side": side if side in ("top", "bottom") else "",
        },
        ensure_ascii=False,
    )
    return (
        "(function (payload) {\n"
        "  var apply = " + SIDE_PREVIEW_FN + ";\n"
        "  window.__stocklocSideApply = apply;\n"
        "  window.__stocklocSidePayload = payload;\n"
        "  var result = apply(payload);\n"
        "  " + SIDE_WATCH_FN + ";\n"
        "  return result;\n"
        "})(" + payload + ")"
    )



class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, _format, *_args):
        return  # 静态文件服务不需要日志


NEXT_CONFIRM_TEXT = (
    "将清空本板所有勾选记录；已扣减的库存保留（视为已用掉）。"
    "如需退回库存，请先取消勾选，或在「变动记录」页撤销"
)

EMPTY_TEXT = (
    "可以打开 Gerber 制版包（ZIP）在本机查看 PCB，也可以打开嘉立创焊接辅助工具导出的离线 HTML。"
)

NO_WEB_TEXT = (
    (
        "没有可用的内嵌浏览器（Qt WebEngine）。仍可查看 Gerber，不能打开立创 HTML。\n\n"
        "请安装完整版 PySide6：pip install PySide6-Addons\n"
        "安装后重新打开程序。"
    )
    if sys.platform == "darwin"
    else (
        "没有可用的内嵌浏览器。仍可查看 Gerber，不能打开立创 HTML。\n\n"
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

# 板图：3D 画布要等渲染完再抓（立创从切 3D 到画完常常十几秒），
# 抓不到（还没画出来 / 空白）就隔一会儿再来，最多一分钟左右。
IMAGE_TRIES = 30
IMAGE_DELAY_MS = 2000
IMAGE_LOST_MS = 4500
# 抓到的是「大白底中间一个小板子」这种废帧时，最多点几次立创的「适应全部」
IMAGE_KICKS = 3

STATUS_STYLES = {
    # 状态 → (字色, 浅底色)
    "已焊": ("#197a45", "#e7f7ee"),
    "已贴": ("#197a45", "#e7f7ee"),
    "机贴": ("#0f6e7a", "#e2f4f6"),
    "冲突": ("#c0392b", "#fdecea"),
    "未匹配": ("#7a8497", "#eef1f6"),
    "待焊": ("#2f6fed", "#eaf1ff"),
}
CANDIDATE_STYLE = ("#b26a00", "#fff3e0")
ROW_HEIGHT = 34
LINE_H = 16
REF_COL = 0    # 位号列
NAME_COL = 1   # 参数 · 型号列
FOOT_COL = 2   # 封装
QTY_COL = 3    # 用量
STATUS_COL = 4  # 状态
MAIN_COL_MIN = (70, 120, 70, 50, 70)
LEVEL_ROLE = Qt.ItemDataRole.UserRole + 12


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


def _cell_text(value: str) -> str:
    """对比表里没有值的统一显示 —，不留空。"""
    text = (plain(value) or "").strip()
    if text in ("", "-", "--", "—", "–", "－"):
        return "—"
    return text


def _row_status(
    row: WeldRow, token: str, welded: set[str], machine: str = ""
) -> str:
    """状态列；machine 是这一组和机贴资料的关系（machine / partial / 空）。"""
    if token in welded:
        return "已贴" if machine == "machine" else "已焊"
    if machine == "machine":
        return "机贴"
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


class _RedSummary(QWidget):
    """展开表下方：不满足需求的库位汇总，点一下就地展开明细。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._text = ""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(2)
        self.summary = _LinkLabel("", self)
        self.summary.setObjectName("weldRedSummary")
        self.summary.setStyleSheet("color:#c0392b;background:transparent;")
        self.summary.clicked.connect(self._toggle)
        self.detail = QLabel("", self)
        self.detail.setObjectName("weldRedDetail")
        self.detail.setWordWrap(True)
        self.detail.hide()
        layout.addWidget(self.summary)
        layout.addWidget(self.detail)
        self.hide()

    def update_from(self, table: "_SlotTable") -> None:
        text, detail = table.red_summary()
        self._text = text
        self.summary.setText(f"{text} ▸" if text else "")
        self.detail.setText(detail)
        self.detail.hide()
        self.setVisible(bool(text))

    def _toggle(self) -> None:
        if not self._text:
            return
        shown = not self.detail.isVisibleTo(self)
        self.detail.setVisible(shown)
        self.summary.setText(self._text + (" ▾" if shown else " ▸"))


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
    """表格自绘：整行底色、选中左侧 3px 竖条、状态胶囊。"""

    def __init__(self, panel: "WeldPanel"):
        super().__init__(panel)
        self.panel = panel

    def paint(self, painter, option, index) -> None:
        row, col = index.row(), index.column()
        rect = option.rect
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        if selected:
            painter.fillRect(rect, QColor("#e8f0ff"))
        elif row % 2:
            painter.fillRect(rect, QColor("#fbfcfe"))
        flash_row = getattr(self.panel, "_flash_row", -1)
        alpha = getattr(self.panel, "_flash_alpha", 0.0)
        if flash_row >= 0 and alpha > 0:
            shown = self.panel._shown_index(row)
            if shown == flash_row:
                color = QColor("#2f6fed")
                color.setAlphaF(0.13 * alpha)
                painter.fillRect(rect, color)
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
                self._paint_fade(painter, rect, index)
                return
            self._paint_pill(painter, rect, option, index)
            self._paint_fade(painter, rect, index)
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
        self._paint_fade(painter, rect, index)

    def _paint_fade(self, painter, rect: QRect, index) -> None:
        panel = self.panel
        token = str(
            index.model()
            .index(index.row(), REF_COL)
            .data(Qt.ItemDataRole.UserRole)
            or ""
        )
        alpha = getattr(panel, "_fade_alpha", 0.0)
        if not token or token != getattr(panel, "_fade_token", "") or alpha <= 0:
            return
        painter.fillRect(rect, QColor(255, 255, 255, int(235 * alpha)))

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


class _Segmented(QFrame):
    """机贴 / 手贴 / 搜索分段控件（页面内工具条，不碰菜单栏）。"""

    changed = Signal(str)

    MODES = (("machine", "机贴"), ("recommend", "手贴"), ("search", "搜索"))

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("weldSegBox")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(2)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: dict[str, QPushButton] = {}
        self._keys = [key for key, _text in self.MODES]
        for index, (key, text) in enumerate(self.MODES):
            button = QPushButton(text)
            button.setObjectName("weldSeg")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setToolTip(
                {
                    "machine": "机贴：只走坐标文件里有的组，按贴片机顺序上料、标记已贴",
                    "recommend": "手贴：手贴 / 手焊坐标文件里没有的组",
                    "search": "搜索：全部位号，逐行查库位",
                }[key]
            )
            self.group.addButton(button, index)
            self.buttons[key] = button
            layout.addWidget(button)
        self.buttons["recommend"].setChecked(True)
        self.group.idClicked.connect(self._clicked)

    def _clicked(self, index: int) -> None:
        if 0 <= index < len(self._keys):
            self.changed.emit(self._keys[index])
        else:
            self.changed.emit("recommend")

    def mode(self) -> str:
        for key in self._keys:
            if self.buttons[key].isChecked():
                return key
        return "recommend"

    def set_mode(self, mode: str) -> None:
        self.buttons["recommend" if mode not in self.buttons else mode].setChecked(True)


class _ActiveBarDelegate(QStyledItemDelegate):
    """二级表格：活动库位行左侧 2.5px 蓝条；红档红条、替代料绿条。"""

    def paint(self, painter, option, index) -> None:
        super().paint(painter, option, index)
        if index.column() == 0:
            rect = option.rect
            level = index.data(LEVEL_ROLE)
            if level == RED:
                painter.fillRect(
                    QRectF(rect.left(), rect.top(), 3, rect.height()),
                    QColor("#c0392b"),
                )
            elif level == GREEN:
                painter.fillRect(
                    QRectF(rect.left(), rect.top(), 3, rect.height()),
                    QColor("#22a06b"),
                )
            elif index.data(Qt.ItemDataRole.UserRole) == "active":
                painter.fillRect(
                    QRectF(rect.left(), rect.top(), 2.5, rect.height()),
                    QColor("#2f6fed"),
                )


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


def _need_fields(row: WeldRow, active_slot: StockSlot | None = None) -> dict:
    """把 BOM 行整理成 electrical_check 需要的需求参数；缺的留空。"""
    voltage = voltage_text(row.value, row.model)
    tolerance = tolerance_text(row.value, row.model)
    package = row.footprint.strip()
    if active_slot is not None:
        if not voltage:
            voltage = active_slot.voltage or voltage_text(
                active_slot.pn, active_slot.name
            )
        if not tolerance:
            tolerance = _slot_tolerance_text(active_slot)
        if not package:
            package = active_slot.spec
    return {
        "value": (row.value or row.model or "").strip(),
        "voltage": voltage,
        "tolerance": tolerance,
        "package": package,
        "model": row.model or row.value,
    }


def _slot_tolerance_text(slot: StockSlot) -> str:
    """库存位精度：优先 jlc.py 拉到的参数，其次用户备注/料号。"""
    return tolerance_text(slot.pn, slot.name, slot.note)


def _slot_fields(slot: StockSlot) -> dict:
    """库存库位 → electrical_check 的候选参数。"""
    value = slot.pn or slot.name
    for text in (slot.name, slot.pn, slot.spec):
        if text and parse_passive_text(text):
            value = text
            break
    return {
        "value": value,
        "voltage": slot.voltage or voltage_text(slot.pn, slot.name),
        "tolerance": _slot_tolerance_text(slot),
        "package": slot.spec,
        "model": value,
    }

def _alt_why_text(why: str, green: bool) -> str:
    """绿色替代料先显示耐压/精度两条关键理由；完整理由放 tooltip。"""
    if not green or not why:
        return why
    parts = [part.strip() for part in why.split("；") if part.strip()]
    key = [part for part in parts if part.startswith(("耐压", "精度"))]
    return " · ".join(key) if key else why


def _reason_category(reason: str) -> str:
    for prefix, label in (
        ("耐压", "耐压"),
        ("精度", "精度"),
        ("封装", "封装"),
        ("类型", "类型"),
        ("阻值", "值"),
        ("容值", "值"),
        ("值", "值"),
        ("缺参数", "缺参数"),
    ):
        if (reason or "").startswith(prefix):
            return label
    return "参数"


def _red_reasons(reasons: list[str]) -> list[str]:
    """从 check_candidate 的理由里挑出真正不满足的（红），不把满足项算进去。"""
    return [
        reason
        for reason in reasons
        if any(mark in reason for mark in (" < ", " > ", " ≠ "))
    ] or list(reasons)


class _ClickCell(QWidget):
    """带标签的库位/候选/待入库单元格：点整格都当选中这一行。"""

    clicked = Signal()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class _SlotTable(QTableWidget):
    """卡片/二级展开共用的 6 列库位表：需求 + 每个匹配库位一行。"""

    slotChosen = Signal(int, int, int)
    candidateClicked = Signal(object, str)
    pendingClicked = Signal(object)
    locateRequested = Signal(int, int, int)
    slotHovered = Signal(object, QPoint)
    hoverLeft = Signal()
    collapseRequested = Signal()

    HEADERS = ("库位", "容值", "耐压", "封装", "精度", "库存")

    def __init__(
        self, parent: QWidget | None = None, *, auto_fit_columns: bool = False
    ):
        super().__init__(0, 6, parent)
        self._auto_fit_columns = auto_fit_columns
        self._columns_user_resized = False
        self._columns_key = "cols/card" if auto_fit_columns else "cols/inline"
        self._slots: list[StockSlot] = []
        self._pending_cells: dict[int, QWidget] = {}
        self._candidates: list[tuple[StockSlot, str]] = []
        self._alts: list[tuple[StockSlot, str]] = []
        self._candidate_rows: list[tuple[StockSlot, str, object]] = []
        self._red_rows: list[tuple[StockSlot, list[str]]] = []
        self._pending: list[dict] = []
        self._row_kinds: list[tuple[str, int]] = []
        self._slot_labels: dict[int, QLabel] = {}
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
        # 卡片可能被挤窄：宁可出现横向滚动条，也不能把后面的列挤出视图。
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setItemDelegate(_ActiveBarDelegate(self))
        header = self.horizontalHeader()
        header.setHighlightSections(False)
        header.setSectionsClickable(True)
        header.setMinimumSectionSize(60)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(False)
        self._settings = QSettings("stockloc", "weld")
        self._loading_cols = False
        self._default_cols = [200, 160, 70, 110, 70, 60]
        self._apply_slot_cols()
        header.sectionResized.connect(self._on_slot_section_resized)
        header.sectionHandleDoubleClicked.connect(self._autosize_slot_column)
        self.currentCellChanged.connect(
            lambda *_args: self._update_pending_selection()
        )
        self.cellClicked.connect(self._clicked)
        self.cellDoubleClicked.connect(self._double_clicked)

    def _row_height(self) -> int:
        return max(24, self.fontMetrics().height() + 8)

    def _apply_slot_cols(self) -> None:
        raw = self._settings.value(self._columns_key, None)
        widths = list(self._default_cols)
        if isinstance(raw, str):
            try:
                raw = [int(part) for part in raw.replace(";", ",").split(",") if part.strip()]
            except (TypeError, ValueError):
                raw = None
        if isinstance(raw, (list, tuple)) and len(raw) == 6:
            try:
                widths = [int(value) for value in raw]
                self._columns_user_resized = self._auto_fit_columns
            except (TypeError, ValueError):
                widths = list(self._default_cols)
        self._loading_cols = True
        try:
            for col, width in enumerate(widths):
                self.setColumnWidth(col, max(60, int(width)))
        finally:
            self._loading_cols = False

    def _on_slot_section_resized(self, index: int, _old: int, new: int) -> None:
        if self._loading_cols or not (0 <= index < 6):
            return
        if self._auto_fit_columns:
            self._columns_user_resized = True
        if new < 60:
            self._loading_cols = True
            try:
                self.setColumnWidth(index, 60)
            finally:
                self._loading_cols = False
        widths = [self.columnWidth(col) for col in range(6)]
        self._settings.setValue(self._columns_key, widths)

    def _autosize_slot_column(self, index: int) -> None:
        if not (0 <= index < 6):
            return
        self.resizeColumnToContents(index)
        if self.columnWidth(index) < 60:
            self._loading_cols = True
            try:
                self.setColumnWidth(index, 60)
            finally:
                self._loading_cols = False
        widths = [self.columnWidth(col) for col in range(6)]
        if self._auto_fit_columns:
            self._columns_user_resized = True
        self._settings.setValue(self._columns_key, widths)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._auto_fit_columns and not self._columns_user_resized:
            QTimer.singleShot(0, self._fit_auto_columns)

    def _fit_auto_columns(self) -> None:
        if not self._auto_fit_columns or self._columns_user_resized:
            return
        available = self.viewport().width()
        minimum = self.horizontalHeader().minimumSectionSize()
        count = self.columnCount()
        if available <= 0 or count == 0:
            return

        target = max(available, minimum * count)
        widths = [0.0] * count
        active = set(range(count))
        remaining = float(target)
        while active:
            weight_total = sum(self._default_cols[col] for col in active)
            narrow = [
                col
                for col in active
                if remaining * self._default_cols[col] / weight_total < minimum
            ]
            if not narrow:
                for col in active:
                    widths[col] = remaining * self._default_cols[col] / weight_total
                break
            for col in narrow:
                widths[col] = float(minimum)
                remaining -= minimum
                active.remove(col)

        fitted = [int(round(width)) for width in widths]
        fitted[NAME_COL] += target - sum(fitted)
        self._loading_cols = True
        try:
            for col, width in enumerate(fitted):
                self.setColumnWidth(col, width)
        finally:
            self._loading_cols = False

    def set_group(
        self,
        row: WeldRow,
        slots: list[StockSlot],
        active_key: tuple[int, int, int] | None,
        candidates: list[tuple[StockSlot, str]] | None = None,
        pending: list[dict] | None = None,
    ) -> None:
        self._row = row
        self._slots = list(slots)
        self._candidates = list(candidates or [])
        self._pending = list(pending or [])
        self._row_kinds = []
        self._slot_labels = {}
        self._pending_cells = {}
        self._active = active_key
        value_name = value_column(row)
        self.setHorizontalHeaderLabels(
            ("库位", value_name, "耐压", "封装", "精度", "库存")
        )
        active_slot = next(
            (
                slot
                for slot in self._slots
                if active_key == (slot.box_id, slot.row, slot.col)
            ),
            self._slots[0] if self._slots else None,
        )
        need = _need_fields(row, active_slot)
        need_voltage = need["voltage"]
        need_tolerance = need["tolerance"]
        need_spec = need["package"]

        # 先按 electrical_check 分档：绿替代料单独一组，其余（橙/红）保留候选行。
        self._alts = []
        self._candidate_rows = []
        self._red_rows = []
        for slot, why in self._candidates:
            result = check_candidate(need, _slot_fields(slot))
            if result.level == GREEN:
                self._alts.append((slot, "；".join(result.reasons)))
                continue
            self._candidate_rows.append((slot, why, result))
            if result.level == RED:
                self._red_rows.append((slot, _red_reasons(result.reasons)))
        # 橙在前、红在后，保证有问题的一档集中在表尾。
        self._candidate_rows.sort(key=lambda item: item[2].level == RED)

        self.setRowCount(0)
        self.setRowCount(
            1
            + len(self._slots)
            + len(self._alts)
            + len(self._candidate_rows)
            + len(self._pending)
        )
        demand = [
            "需求",
            _cell_text(row.value or row.model),
            _cell_text(need_voltage),
            _cell_text(need_spec),
            _cell_text(need_tolerance),
            f"{row.usage} 颗",
        ]
        self._set_line(0, demand, demand=True)

        for index, slot in enumerate(self._slots, start=1):
            values = [
                f"{slot.box} · {slot.label}",
                _cell_text(slot.pn or slot.name),
                _cell_text(slot.voltage or voltage_text(slot.pn, slot.name)),
                _cell_text(slot.spec),
                _cell_text(_slot_tolerance_text(slot)),
                "—" if slot.qty is None else fmt_qty(slot.qty),
            ]
            active = active_key == (slot.box_id, slot.row, slot.col)
            self._set_line(index, values, active=active, demand_values=demand)
            self._row_kinds.append(("slot", index - 1))

        for offset, (slot, why) in enumerate(self._alts):
            index = 1 + len(self._slots) + offset
            values = [
                f"{slot.box} · {slot.label}",
                _cell_text(slot.pn or slot.name),
                _cell_text(slot.voltage or voltage_text(slot.pn, slot.name)),
                _cell_text(slot.spec),
                _cell_text(_slot_tolerance_text(slot)),
                "—" if slot.qty is None else fmt_qty(slot.qty),
            ]
            self._set_line(
                index,
                values,
                demand_values=demand,
                alt=True,
                compare=False,
            )
            self._row_kinds.append(("alt", offset))
            self._set_candidate_cell(index, slot, why, level=GREEN)

        for offset, (slot, why, result) in enumerate(self._candidate_rows):
            index = 1 + len(self._slots) + len(self._alts) + offset
            values = [
                f"{slot.box} · {slot.label}",
                _cell_text(slot.pn or slot.name),
                _cell_text(slot.voltage or voltage_text(slot.pn, slot.name)),
                _cell_text(slot.spec),
                _cell_text(_slot_tolerance_text(slot)),
                "—" if slot.qty is None else fmt_qty(slot.qty),
            ]
            red = result.level == RED
            self._set_line(
                index,
                values,
                demand_values=demand,
                candidate=True,
                red=red,
            )
            self._row_kinds.append(("candidate", offset))
            reason = (
                "；".join(_red_reasons(result.reasons)) if red else why
            )
            self._set_candidate_cell(
                index, slot, reason, level=result.level
            )

        for offset, part in enumerate(self._pending):
            index = (
                1
                + len(self._slots)
                + len(self._alts)
                + len(self._candidate_rows)
                + offset
            )
            values = [
                str(part.get("pn") or ""),
                _cell_text(part.get("value") or part.get("pn") or ""),
                _cell_text(part.get("voltage") or ""),
                _cell_text(part.get("spec") or ""),
                _cell_text(part.get("tolerance") or ""),
                "—" if part.get("qty") is None else fmt_qty(part.get("qty")),
            ]
            self._set_line(index, values, demand_values=demand, pending=True)
            self._row_kinds.append(("pending", offset))
            self._set_pending_cell(index, part)

        # 默认把当前活动匹配库位设成选中行，确认按钮才有明确目标。
        active_row = -1
        if self._slots:
            active_slot = next(
                (
                    slot
                    for slot in self._slots
                    if active_key == (slot.box_id, slot.row, slot.col)
                ),
                self._slots[0],
            )
            active_row = 1 + self._slots.index(active_slot)
        elif self._alts:
            active_row = 1 + len(self._slots)
        elif self._pending:
            active_row = (
                1 + len(self._slots) + len(self._alts) + len(self._candidate_rows)
            )
        if active_row >= 0:
            self.setCurrentCell(active_row, 0)
        else:
            self.selectionModel().clearCurrentIndex()
        self._update_pending_selection()

        row_h = self._row_height()
        for index in range(self.rowCount()):
            self.setRowHeight(index, row_h)
        self.horizontalHeader().setFixedHeight(
            max(24, self.fontMetrics().height() + 6)
        )
        hbar = self.horizontalScrollBar().sizeHint().height()
        height = (
            self.horizontalHeader().height()
            + row_h * self.rowCount()
            + 2 * self.frameWidth()
            + 2
            + hbar
        )
        self.setFixedHeight(min(height, row_h * 9 + 30 + hbar))
        self.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
            if self.rowCount() > 9
            else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        if self._auto_fit_columns:
            self._fit_auto_columns()

    def _set_candidate_cell(
        self, row: int, slot: StockSlot, why: str, level: str = ORANGE
    ) -> None:
        cell = _ClickCell(self)
        cell.clicked.connect(lambda r=row: self._clicked(r, 0))
        green = level == GREEN
        red = level == RED
        cell.setObjectName("weldAltCell" if green else "weldCandidateCell")
        line = QHBoxLayout(cell)
        line.setContentsMargins(4, 0, 2, 0)
        line.setSpacing(5)
        label = QLabel(f"{slot.box} · {slot.label}", cell)
        label.setObjectName("weldSlotText")
        label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        line.addWidget(label, 0)
        tag = QLabel("替代料" if green else "候选", cell)
        tag.setObjectName("weldAltTag" if green else "weldCandidateTag")
        tag.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        if red:
            tag.setStyleSheet(
                "color:#c0392b;background:#fdecea;border-radius:3px;"
                "padding:0 4px;"
            )
        line.addWidget(tag, 0)
        if why:
            reason = QLabel(_alt_why_text(why, green), cell)
            reason.setObjectName(
                "weldAltWhy" if green else "weldCandidateWhy"
            )
            reason.setWordWrap(False)
            reason.setToolTip(why)
            reason.setAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
            )
            line.addWidget(reason, 1)
        else:
            line.addStretch(1)
        self.setCellWidget(row, 0, cell)
        self._slot_labels[row] = label

    def red_summary(self) -> tuple[str, str]:
        """红档汇总与逐条明细；没有红档时返回两个空串。"""
        if not self._red_rows:
            return "", ""
        categories: list[str] = []
        for _slot, reasons in self._red_rows:
            for reason in reasons:
                category = _reason_category(reason)
                if category and category not in categories:
                    categories.append(category)
        text = f"{len(self._red_rows)} 个库位不满足：{'、'.join(categories)}"
        detail = "\n".join(
            f"{slot.box} · {slot.label}：{'；'.join(reasons)}"
            for slot, reasons in self._red_rows
        )
        return text, detail

    def _set_pending_cell(self, row: int, part: dict) -> None:
        cell = _ClickCell(self)
        cell.clicked.connect(lambda r=row: self._clicked(r, 0))
        cell.setObjectName("weldPendingCell")
        line = QHBoxLayout(cell)
        line.setContentsMargins(4, 0, 2, 0)
        line.setSpacing(5)
        group = str(part.get("batch") or "").strip()
        tag_text = f"待入库 · {group}" if group else "待入库"
        tag = QLabel(tag_text, cell)
        tag.setObjectName("weldPendingTag")
        tag.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        tag.setToolTip(
            f"{tag_text}\n{part.get('pn') or ''}"
        )
        line.addWidget(tag, 0)
        line.addStretch(1)
        self.setCellWidget(row, 0, cell)
        self._pending_cells[row] = cell

    def _update_pending_selection(self) -> None:
        selected_row = self.currentRow()
        for row, cell in self._pending_cells.items():
            selected = row == selected_row
            if cell.property("selected") == selected:
                continue
            cell.setProperty("selected", selected)
            cell.style().unpolish(cell)
            cell.style().polish(cell)
            cell.update()

    def _set_line(
        self,
        index: int,
        values: list[str],
        *,
        demand: bool = False,
        active: bool = False,
        candidate: bool = False,
        alt: bool = False,
        red: bool = False,
        pending: bool = False,
        compare: bool = True,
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
            if col:
                item.setToolTip(text)
            if demand:
                item.setBackground(QColor("#f6f7f9"))
                item.setForeground(QColor("#7a8497"))
                font = item.font()
                font.setBold(True)
                item.setFont(font)
            elif active:
                item.setBackground(QColor("#eef4ff"))
            elif alt:
                item.setBackground(QColor("#e7f7ee"))
            elif red:
                item.setBackground(QColor("#fff6f6"))
            elif candidate:
                item.setBackground(QColor("#fafbfc"))
            elif pending:
                item.setBackground(QColor("#f5faff"))
            if active and col == 0:
                item.setData(Qt.ItemDataRole.UserRole, "active")
                item.setForeground(QColor("#2f6fed"))
                font = item.font()
                font.setBold(True)
                item.setFont(font)
            if alt and col == 0:
                item.setData(Qt.ItemDataRole.UserRole, "alt")
                item.setData(LEVEL_ROLE, GREEN)
                item.setForeground(QColor("#197a45"))
                font = item.font()
                font.setBold(True)
                item.setFont(font)
            if candidate and col == 0:
                item.setData(Qt.ItemDataRole.UserRole, "candidate")
                item.setData(LEVEL_ROLE, RED if red else ORANGE)
                item.setForeground(QColor("#c0392b" if red else "#7a8497"))
            if (
                compare
                and not demand
                and demand_values is not None
                and col in (1, 2, 3, 4)
            ):
                if not _same_spec(
                    name if col == 1 else self.HEADERS[col],
                    demand_values[col],
                    text,
                ):
                    item.setForeground(QColor("#d97706"))
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
            self.setItem(index, col, item)

    def _row_kind(self, row: int) -> tuple[str, int] | None:
        if row <= 0 or row - 1 >= len(self._row_kinds):
            return None
        return self._row_kinds[row - 1]

    def _slot_for_row(self, row: int) -> StockSlot | None:
        info = self._row_kind(row)
        if info is None:
            return None
        kind, index = info
        if kind == "slot" and index < len(self._slots):
            return self._slots[index]
        if kind == "alt" and index < len(self._alts):
            return self._alts[index][0]
        if kind == "candidate" and index < len(self._candidate_rows):
            return self._candidate_rows[index][0]
        return None

    def selected_kind(self) -> str:
        info = self._row_kind(self.currentRow())
        return info[0] if info is not None else ""

    def selected_slot(self) -> StockSlot | None:
        info = self._row_kind(self.currentRow())
        if info is None:
            return None
        kind, index = info
        if kind == "slot" and index < len(self._slots):
            return self._slots[index]
        if kind == "alt" and index < len(self._alts):
            return self._alts[index][0]
        if kind == "candidate" and index < len(self._candidate_rows):
            return self._candidate_rows[index][0]
        return None

    def selected_pending(self) -> dict | None:
        info = self._row_kind(self.currentRow())
        if info is None or info[0] != "pending" or info[1] >= len(self._pending):
            return None
        return self._pending[info[1]]

    def _clicked(self, row: int, _col: int) -> None:
        info = self._row_kind(row)
        if info is None:
            return
        self.setCurrentCell(row, 0)
        kind, index = info
        if kind == "slot" and index < len(self._slots):
            slot = self._slots[index]
            self.slotChosen.emit(slot.box_id, slot.row, slot.col)
        elif kind == "alt" and index < len(self._alts):
            # 替代料只选中，确认按钮再扣；点一下不直接改活动库位。
            self.setCurrentCell(row, 0)
        elif kind == "candidate" and index < len(self._candidate_rows):
            slot, why, result = self._candidate_rows[index]
            if result.level != RED:
                self.candidateClicked.emit(slot, why)
        elif kind == "pending" and index < len(self._pending):
            self.pendingClicked.emit(self._pending[index])

    def _double_clicked(self, row: int, _col: int) -> None:
        slot = self._slot_for_row(row)
        if slot is not None:
            self.locateRequested.emit(slot.box_id, slot.row, slot.col)

    def slot_text_rect(self, index) -> QRect:
        """库位格里的实际文字矩形（不是整格、不是整行）。"""
        if not index.isValid() or index.column() != 0:
            return QRect()
        label = self._slot_labels.get(index.row())
        if label is not None:
            pos = label.mapTo(self.viewport(), QPoint(0, 0))
            text = label.text() or ""
            width = min(
                label.width(),
                label.fontMetrics().horizontalAdvance(text),
            )
            return QRect(pos, QSize(width, label.height()))
        item = self.item(index.row(), index.column())
        rect = self.visualRect(index)
        if item is None or rect.isEmpty():
            return QRect()
        text = item.text() or ""
        width = min(
            max(0, rect.width() - 8),
            self.fontMetrics().horizontalAdvance(text),
        )
        height = min(max(1, rect.height() - 4), self.fontMetrics().height())
        y = rect.top() + (rect.height() - height) // 2
        return QRect(rect.left() + 4, y, width, height)

    def mouseMoveEvent(self, event) -> None:
        index = self.indexAt(event.position().toPoint())
        slot = (
            self._slot_for_row(index.row())
            if index.isValid() and index.column() == 0
            else None
        )
        if slot is not None:
            text_rect = self.slot_text_rect(index)
            hit = text_rect.adjusted(-2, -2, 2, 2)
            if not hit.isNull() and hit.contains(event.position().toPoint()):
                self.slotHovered.emit(slot, event.globalPosition().toPoint())
                super().mouseMoveEvent(event)
                return
        self.hoverLeft.emit()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        self.hoverLeft.emit()
        super().leaveEvent(event)


class _CardTitle(QLabel):
    """推荐卡标题：点一下弹最近 10 组。"""

    clicked = Signal()

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("点一下看最近 10 组")

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class _RecommendCard(QFrame):
    """推荐模式：一组一张卡。"""

    complete = Signal(str)
    prevRequested = Signal()
    nextRequested = Signal()
    titleClicked = Signal()
    slotChosen = Signal(str, int, int, int)
    candidatePicked = Signal(str, int, int, int)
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
        self._machine = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(5)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum
        )

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)
        self.value = _CardTitle("—")
        self.value.setObjectName("weldCardTitle")
        self.value.clicked.connect(self.titleClicked)
        self.count = QLabel("")
        self.count.setObjectName("weldCardCount")
        self.count.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.side = QLabel("")
        self.side.setObjectName("weldCardSide")
        title_row.addWidget(self.value)
        title_row.addStretch(1)
        title_row.addWidget(self.side)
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

        self.table = _SlotTable(self, auto_fit_columns=True)
        self.table.slotChosen.connect(
            lambda box, row, col: self.slotChosen.emit(self._token, box, row, col)
        )
        self.table.candidateClicked.connect(
            lambda slot, _why: self.candidatePicked.emit(
                self._token, slot.box_id, slot.row, slot.col
            )
        )
        self.table.locateRequested.connect(self.locateRequested)
        self.table.slotHovered.connect(self.slotHovered)
        self.table.hoverLeft.connect(self.hoverLeft)

        self.hint = QLabel("")
        self.hint.setObjectName("weldCardHint")
        self.hint.setWordWrap(True)
        self.hint.hide()

        self.feeder = QLabel("")
        self.feeder.setObjectName("weldCardHint")
        self.feeder.setWordWrap(True)
        self.feeder.hide()

        nav = QHBoxLayout()
        nav.setContentsMargins(0, 2, 0, 0)
        nav.setSpacing(8)
        self.prev_btn = QPushButton("‹ 上一组")
        self.prev_btn.setObjectName("weldCardNav")
        self.prev_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.prev_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.prev_btn.setToolTip("按推荐顺序看上一组未焊组")
        self.prev_btn.clicked.connect(self.prevRequested)
        self.next_btn = QPushButton("下一组 ›")
        self.next_btn.setObjectName("weldCardNav")
        self.next_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.next_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.next_btn.setToolTip("按推荐顺序看下一组未焊组")
        self.next_btn.clicked.connect(self.nextRequested)
        nav.addWidget(self.prev_btn)
        nav.addStretch(1)
        nav.addWidget(self.next_btn)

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
        buttons.addWidget(self.primary, 1)

        layout.addLayout(title_row)
        layout.addWidget(self.spec)
        layout.addLayout(refs_row)
        layout.addWidget(self.feeder)
        layout.addWidget(self.hint)
        layout.addSpacing(2)
        layout.addWidget(self.table)
        self.red_summary = _RedSummary(self)
        layout.addWidget(self.red_summary)
        layout.addLayout(buttons)
        layout.addLayout(nav)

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

    def set_nav(self, has_prev: bool, has_next: bool) -> None:
        self.prev_btn.setEnabled(has_prev)
        self.next_btn.setEnabled(has_next)

    def set_group(
        self,
        row: WeldRow,
        token: str,
        active_key,
        pending: list[dict] | None = None,
        readonly: bool = False,
        machine: bool = False,
        feeder: str = "",
    ) -> None:
        self._row = row
        self._token = token
        self._machine = machine
        self._refs_full = False
        self.value.setText(row.value.strip() or row.model.strip() or "（无位号）")
        self.count.setText(f"{row.usage} 颗")
        side = side_label(row)
        self.side.setText(side)
        self.side.setVisible(bool(side))
        self.spec.setText(spec_line(row) or "—")
        self._render_refs()
        self.feeder.setText(feeder or "")
        self.feeder.setVisible(bool(feeder and machine))
        self.table.set_group(
            row,
            row.slots,
            active_key,
            [(slot, why) for slot, _score, why in row.suggestions],
            pending,
        )
        # 没有匹配库位时，优先把第一个候选库位选中：卡片上的主按钮才有扣减目标。
        if not row.slots and not self.table._alts and self.table._candidate_rows:
            self.table.setCurrentCell(1, 0)
        self.red_summary.update_from(self.table)
        alt_count = len(self.table._alts)
        candidate_count = len(self.table._candidate_rows)
        pending_count = len(self.table._pending)
        has_choice = bool(row.slots) or bool(
            alt_count or candidate_count or pending_count
        )
        self.hint.setVisible(not row.slots)
        if not row.slots:
            if machine and not has_choice:
                self.hint.setText(
                    "这组由贴片机贴，库里没有匹配库位；点下面按钮只记「已贴」，不扣库存。"
                )
            elif machine and alt_count:
                self.hint.setText(
                    f"这组由贴片机贴；下面有 {alt_count} 个绿色替代料，"
                    "选中后点按钮从它扣库存并标记已贴。"
                )
            elif machine:
                self.hint.setText(
                    "这组由贴片机贴；下面有候选 / 待入库库位，"
                    "选中后点按钮从它扣库存并标记已贴。"
                )
            elif alt_count:
                self.hint.setText(
                    f"没有匹配库位，下面有 {alt_count} 个绿色替代料；"
                    "选中后点「确认焊接」扣库存。"
                )
            elif candidate_count:
                self.hint.setText(
                    f"没有匹配库位，下面有 {candidate_count} 个候选；"
                    "已选中第一个，点「确认焊接」就从它扣库存。"
                )
            elif pending_count:
                self.hint.setText(
                    f"没有匹配库位，下面有 {pending_count} 个待入库；"
                    "点「确认焊接」就从待入库扣。"
                )
            else:
                self.hint.setText(
                    "没有匹配库位，也没有候选；点下面按钮只记「已焊」，不扣库存。"
                )
        self.primary.setEnabled(True)
        if machine:
            self.primary.setText(
                f"扣 {row.usage} 个并标记这组已贴"
                if has_choice
                else "标记这组已贴（不扣库存）"
            )
            self.primary.setToolTip(
                "这组由贴片机贴：扣的是上料库位的库存"
                if has_choice
                else "找不到这个元件也能点：只记录这一组已贴，库存不变"
            )
        else:
            self.primary.setText(
                f"扣 {row.usage} 个并标记这组已焊"
                if has_choice
                else "标记这组已焊（不扣库存）"
            )
            self.primary.setToolTip(
                ""
                if has_choice
                else "找不到这个元件也能点：只记录这一组已焊，库存不变"
            )
        if readonly:
            self.hint.setVisible(True)
            self.hint.setText(
                "这组已经贴过，只能回来查看，不能重复扣库存。"
                if machine
                else "这组已经焊过，只能回来查看，不能重复扣库存。"
            )
            self.primary.setText("已贴（仅查看）" if machine else "已焊接（仅查看）")
            self.primary.setEnabled(False)
            self.primary.setToolTip(
                "已贴组不能重复扣库存；要取消请到搜索页"
                if machine
                else "已焊组不能重复扣库存；要取消请到搜索页"
            )


class _SideButton(QPushButton):
    """侧面选择按钮：悬停时让右边 3D 预览这一面。"""

    entered = Signal()
    left = Signal()

    def enterEvent(self, event) -> None:
        self.entered.emit()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.left.emit()
        super().leaveEvent(event)


class _RecommendNotice(QFrame):
    """推荐页顶部的换段提示：确认上一段焊完再继续，不弹窗。"""

    continueRequested = Signal()
    reviewRequested = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("weldNotice")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        self.title = QLabel("")
        self.title.setObjectName("weldNoticeTitle")
        self.text = QLabel("")
        self.text.setObjectName("weldNoticeText")
        self.text.setWordWrap(True)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 2, 0, 0)
        actions.setSpacing(8)
        self.review_btn = QPushButton("先核对")
        self.review_btn.setObjectName("weldNoticeGhost")
        self.review_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.review_btn.setMinimumHeight(32)
        self.review_btn.clicked.connect(self.reviewRequested)
        self.continue_btn = QPushButton("继续")
        self.continue_btn.setObjectName("weldNoticePrimary")
        self.continue_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.continue_btn.setMinimumHeight(32)
        self.continue_btn.clicked.connect(self.continueRequested)
        actions.addStretch(1)
        actions.addWidget(self.review_btn)
        actions.addWidget(self.continue_btn)

        layout.addWidget(self.title)
        layout.addWidget(self.text)
        layout.addLayout(actions)

    def show_phase(self, title: str, text: str, ok: str, review: str) -> None:
        self.title.setText(title)
        self.text.setText(text)
        self.continue_btn.setText(ok)
        self.review_btn.setText(review)
        self.show()


class _RecommendBoard(QFrame):
    """推荐页三选一：顶面 / 底面 / 直插，选一类按推荐顺序焊，焊完打勾。"""

    categoryPicked = Signal(str)
    categoryHovered = Signal(str)
    groupPicked = Signal(str)
    CATEGORIES = (("top", "顶面"), ("bottom", "底面"), ("through", "直插"))

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("weldBoard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum
        )
        self.buttons: dict[str, _SideButton] = {}
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._sig: tuple = ()
        self._row_index: dict[str, int] = {}
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(6)

        bar = QFrame()
        bar.setObjectName("weldCatBar")
        row = QHBoxLayout(bar)
        row.setContentsMargins(3, 3, 3, 3)
        row.setSpacing(3)
        for key, text in self.CATEGORIES:
            button = _SideButton(text)
            button.setObjectName("weldCatButton")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setMinimumHeight(34)
            button.clicked.connect(
                lambda _c=False, k=key: self.categoryPicked.emit(k)
            )
            button.entered.connect(
                lambda k=key: self.categoryHovered.emit(k)
            )
            button.left.connect(lambda: self.categoryHovered.emit(""))
            self._group.addButton(button)
            row.addWidget(button, 1)
            self.buttons[key] = button

        self.hint = QLabel("选一类开始推荐焊接：顶面、底面、直插。")
        self.hint.setObjectName("weldBoardHint")
        self.hint.setWordWrap(True)
        self._machine = False
        self._hint_text = ""

        # 复用主清单的 5 列表格：位号 / 参数 · 型号 / 封装 / 用量 / 状态。
        self.table = _WeldTable(0, 5)
        self.table.setObjectName("weldTable")
        self.table.setFrameShape(QFrame.Shape.NoFrame)
        self.table.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.table.setHorizontalHeaderLabels(
            ["位号", "参数 · 型号", "封装", "用量", "状态"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(ROW_HEIGHT)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setVerticalScrollMode(
            QAbstractItemView.ScrollMode.ScrollPerPixel
        )
        self.table.setHorizontalScrollMode(
            QAbstractItemView.ScrollMode.ScrollPerPixel
        )
        self.table.setMouseTracking(True)
        self.table.viewport().setMouseTracking(True)
        self.table.setItemDelegate(_WeldDelegate(self))
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        header = self.table.horizontalHeader()
        header.setHighlightSections(False)
        header.setSectionsClickable(False)
        header.setFixedHeight(30)
        header.setMinimumSectionSize(50)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(False)
        self.table.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self._settings = QSettings("stockloc", "weld")
        self._loading_columns = False
        self._columns_user_resized = False
        defaults = [120, 220, 84, 62, 72]
        widths = self._settings.value("cols/board", defaults)
        if isinstance(widths, str):
            try:
                widths = [
                    int(part)
                    for part in widths.replace(";", ",").split(",")
                    if part.strip()
                ]
            except ValueError:
                widths = defaults
        if isinstance(widths, (list, tuple)) and len(widths) == 5:
            try:
                widths = [int(width) for width in widths]
                self._columns_user_resized = widths != defaults
            except (TypeError, ValueError):
                widths = defaults
        else:
            widths = defaults
        for col, width in enumerate(widths):
            self.table.setColumnWidth(col, max(50, width))
        header.sectionResized.connect(self._on_section_resized)
        self.table.cellClicked.connect(self._cell_clicked)
        self.table.hide()

        self.footer = QLabel("")
        self.footer.setObjectName("weldBoardFooter")
        self.footer.setWordWrap(True)
        self.footer.hide()

        outer.addWidget(bar)
        outer.addWidget(self.hint)
        outer.addWidget(self.table)
        outer.addWidget(self.footer)

    def _cell_clicked(self, row_index: int, _column: int) -> None:
        item = self.table.item(row_index, REF_COL)
        if item is None:
            return
        token = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if token:
            self.groupPicked.emit(token)

    def set_mode(self, mode: str) -> None:
        """机贴只有顶面、底面；手贴保留直插。"""
        self._machine = mode == "machine"
        self.buttons["through"].setVisible(not self._machine)
        self._set_hint(
            "选一面开始机贴：顶面、底面。按坐标文件的顺序上料，贴完标记已贴。"
            if self._machine
            else "选一类开始推荐焊接：顶面、底面、直插。"
        )

    def _set_hint(self, text: str) -> None:
        self._hint_text = text
        self.hint.setText(text)

    def set_hint(self, text: str) -> None:
        """没选分类时的提示（没有机贴资料、这一类没有组…）。"""
        self._set_hint(text)
        self.hint.setVisible(True)

    def set_categories(
        self,
        counts: dict[str, tuple[int, int]],
        selected: str = "",
    ) -> None:
        """每类已完成/总数，选中哪一类。"""
        names = dict(self.CATEGORIES)
        for key, button in self.buttons.items():
            done, total = counts.get(key, (0, 0))
            if total:
                mark = "✓ " if done >= total else ""
                button.setText(f"{mark}{names[key]} {done}/{total}")
            else:
                button.setText(f"{names[key]} 0")
            button.setEnabled(total > 0)
            button.setChecked(key == selected)

    def set_groups(
        self,
        entries: list[tuple[WeldRow, str, bool]],
        selected: str = "",
        note: str = "",
    ) -> None:
        """当前分类的组：(行, token, 是否已完成)；已完成的状态列显示「已焊」。"""
        self.table.setVisible(bool(selected) and bool(entries))
        self.hint.setVisible(not selected or not entries)
        sig = tuple(
            (token, row.value, row.model, row.footprint, row.usage, done)
            for row, token, done in entries
        )
        if sig != self._sig:
            self._sig = sig
            scroll = self.table.verticalScrollBar().value()
            self.table.setRowCount(0)
            self.table.setRowCount(len(entries))
            self._row_index = {}
            for index, (row, token, done) in enumerate(entries):
                self._fill_row(index, row, token, done)
                self._row_index[token] = index
            self.table.verticalScrollBar().setValue(scroll)
        self._fit_table_height()
        QTimer.singleShot(0, self._fit_layout)
        self.footer.setText(note)
        self.footer.setVisible(bool(note))

    def _fill_row(self, trow: int, row: WeldRow, token: str, done: bool) -> None:
        value = plain(row.value)
        model = plain(row.model)
        if value and model.startswith(value):
            model = ""
        params = " · ".join(text for text in (value, model) if text) or "—"
        refs = ", ".join(row.refs) if row.refs else "—"

        refs_item = QTableWidgetItem(refs)
        refs_item.setData(Qt.ItemDataRole.UserRole, token)
        refs_item.setToolTip(refs)
        self.table.setItem(trow, REF_COL, refs_item)
        name_item = QTableWidgetItem(params)
        name_item.setToolTip(params)
        self.table.setItem(trow, NAME_COL, name_item)
        foot_text = row.footprint.strip() or "—"
        foot_item = QTableWidgetItem(foot_text)
        foot_item.setToolTip(foot_text)
        self.table.setItem(trow, FOOT_COL, foot_item)
        qty_text = f"{row.usage} 个"
        qty_item = QTableWidgetItem(qty_text)
        qty_item.setToolTip(qty_text)
        self.table.setItem(trow, QTY_COL, qty_item)
        status_text = _row_status(
            row, token, {token} if done else set(), "machine" if self._machine else ""
        )
        status = QTableWidgetItem(status_text)
        status.setToolTip(status_text)
        self.table.setItem(trow, STATUS_COL, status)
        self.table.setRowHeight(
            trow, max(28, self.table.fontMetrics().height() + 12)
        )

    def _on_section_resized(self, index: int, _old: int, _new: int) -> None:
        if self._loading_columns:
            return
        self._columns_user_resized = True
        self._settings.setValue(
            "cols/board",
            [self.table.columnWidth(col) for col in range(self.table.columnCount())],
        )

    def _fit_columns(self) -> None:
        if self._columns_user_resized:
            return
        available = self.table.viewport().width()
        if available <= 0:
            return
        widths = [120, 220, 84, 62, 72]
        fixed = sum(width for col, width in enumerate(widths) if col != NAME_COL)
        widths[NAME_COL] = max(MAIN_COL_MIN[NAME_COL], available - fixed)
        self._loading_columns = True
        try:
            for col, width in enumerate(widths):
                self.table.setColumnWidth(col, width)
        finally:
            self._loading_columns = False

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        QTimer.singleShot(0, self._fit_layout)

    def _fit_layout(self) -> None:
        self._fit_columns()
        self._fit_table_height()

    def _fit_table_height(self) -> None:
        """高度跟内容走：最多 5 行，再多用滚动条。"""
        if not self.table.isVisibleTo(self):
            self.table.setFixedHeight(0)
            return
        height = self.table.horizontalHeader().height()
        for row in range(self.table.rowCount()):
            height += self.table.rowHeight(row)
        header = self.table.horizontalHeader().height()
        hbar = (
            self.table.horizontalScrollBar().sizeHint().height()
            if self.table.horizontalScrollBar().maximum() > 0
            else 0
        )
        self.table.setFixedHeight(
            min(height + hbar, header + ROW_HEIGHT * 5 + hbar)
        )

    def set_current(self, token: str) -> None:
        self.table.clearSelection()
        if not token:
            return
        row = self._row_index.get(token)
        if row is None or row >= self.table.rowCount():
            return
        self.table.setCurrentCell(row, REF_COL)
        self.table.selectRow(row)
        item = self.table.item(row, REF_COL)
        if item is not None:
            self.table.scrollToItem(
                item, QAbstractItemView.ScrollHint.PositionAtCenter
            )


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
        self.show_count = 0
        self.hide_count = 0
        self.hide()

    def show(self) -> None:
        was = self.isVisibleTo(self.parentWidget())
        super().show()
        if not was:
            self.show_count += 1

    def hide(self) -> None:
        was = self.isVisibleTo(self.parentWidget())
        super().hide()
        if was:
            self.hide_count += 1

    def enterEvent(self, event) -> None:
        panel = self.parentWidget()
        if hasattr(panel, "_cancel_hide_hover"):
            panel._cancel_hide_hover()
        super().enterEvent(event)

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

    def place(
        self, panel: QWidget, target_global: QRect, fallback: QPoint
    ) -> None:
        """贴着库位文字的右侧或左侧放；放不下再夹紧到面板内。"""
        width, height = self.width(), self.height()
        if target_global.isNull():
            local = panel.mapFromGlobal(fallback)
            target = QRect(local, QSize(1, 1))
        else:
            target = QRect(
                panel.mapFromGlobal(target_global.topLeft()), target_global.size()
            )
        x = target.right() + 1
        if x + width > panel.width() - 6:
            x = target.left() - width
        y = target.top()
        if y + height > panel.height() - 6:
            y = panel.height() - height - 6
        x = max(6, min(x, max(6, panel.width() - width - 6)))
        y = max(6, min(y, max(6, panel.height() - height - 6)))
        self.move(x, y)

    def leaveEvent(self, event) -> None:
        panel = self.parentWidget()
        if hasattr(panel, "_schedule_hide_hover"):
            panel._schedule_hide_hover()
        else:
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
    clearFocusRequested = Signal()
    inlineConfirm = Signal(str, str, object)
    sidePreview = Signal(object)
    machineRequested = Signal()
    # 3D 里点到元件时，那一行闪一下的时长（测试里调短，免得被机器卡顿影响）
    FLASH_MS = 900


    def __init__(self, store: Store, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMinimumWidth(PANEL_WIDTH_MIN)
        self.store = store
        self.setObjectName("weldPanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._items: list[tuple[WeldRow, str]] = []
        self._solder_state: dict = {}
        self._welded: set[str] = set()
        self._machine_refs: set[str] = set()
        self._machine_source = ""
        self._machine_order: dict[str, int] = {}
        self._machine_feeders: list = []
        self._welded_at: dict[str, float] = {}
        self._active_slots: dict[str, tuple[int, int, int]] = {}
        self._pending_by_token: dict[str, list[dict]] = {}
        self._explicit_slots: set[str] = set()
        self._shown: list[tuple[WeldRow, str]] = []
        self._row_sigs: dict[int, tuple] = {}
        self._syncing = False
        self._flash_row = -1
        self._flash_token = 0
        self._flash_alpha = 0.0
        self._flash_anim: QVariantAnimation | None = None
        self._fade_token = ""
        self._fade_alpha = 0.0
        self._fade_anim: QVariantAnimation | None = None
        self._scroll_anim: QPropertyAnimation | None = None
        self._builds = 0
        self._mode = "recommend"
        self._expanded_token = ""
        self._expanded_shown = -1
        self._inline: QWidget | None = None
        self._inline_table: _SlotTable | None = None
        self._inline_confirm: QPushButton | None = None
        self._inline_red: _RedSummary | None = None
        self._inline_anim: QVariantAnimation | None = None
        self._click_token = ""
        self._recommend_token = ""
        self._recommend_last = ""
        self._recommend_viewing_welded = False
        self._category = ""
        self._first_side = SIDE_TOP
        self._confirmed_phase = -1
        self._phase_notice: tuple[int, str, str, str, str, str] | None = None
        self._recent_tokens: list[str] = []
        self._board_title = "焊接面板"
        self._settings = QSettings("stockloc", "weld")
        self._loading_cols = False
        try:
            self._scale = float(self._settings.value("ui_scale", 1.0))
        except (TypeError, ValueError):
            self._scale = 1.0
        if self._scale not in (0.9, 1.0, 1.1):
            self._scale = 1.0
        self._slotmap = _SlotMapTip(self)
        self._slotmap_slot: StockSlot | None = None
        self._last_global = QPoint()
        self._slotmap_target_rect = QRect()
        self._hover_hide_timer = QTimer(self)
        self._hover_hide_timer.setSingleShot(True)
        self._hover_hide_timer.setInterval(150)
        self._hover_hide_timer.timeout.connect(self._hide_hover_now)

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
        for index, text in enumerate(("全部", "未焊接", "未匹配", "已焊", "候选")):
            chip = QPushButton(text)
            chip.setObjectName("weldChip")
            chip.setCheckable(True)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.chip_group.addButton(chip, index)
            self.chips.append(chip)
        (
            self.chip_all,
            self.chip_unwelded,
            self.chip_unmatched,
            self.chip_welded,
            self.chip_candidate,
        ) = self.chips
        self.chip_all.setChecked(True)
        self.chip_group.idClicked.connect(lambda _id: self._filters_changed())

        self.segment = _Segmented(self)
        self.segment.changed.connect(self.set_mode)
        self.board_label = QLabel("焊接面板")
        self.board_label.setObjectName("weldBoard")
        # 板名可以很长（立创导出的文件名）；最多占 300px，窄了让位给统计
        self.board_label.setMaximumWidth(300)
        self.board_label.setMinimumWidth(0)
        self.library_btn = QPushButton("板子库…")
        self.library_btn.setObjectName("ghost")
        self.library_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.library_btn.setToolTip(
            "以前存过的板子都在这（焊接辅助读到的 + 备料导入的）：\n"
            "点一份就能不开立创页面直接看这块板要焊什么；备料页也能从这儿载入。"
        )
        self.machine_btn = QPushButton("机贴资料…")
        self.machine_btn.setObjectName("ghost")
        self.machine_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.machine_btn.setToolTip(
            "导入贴片机那边读的坐标文件（PickAndPlace / CPL / 坐标 CSV）：\n"
            "文件里有的位号进「机贴」模式，没有的留给「手贴」模式。\n"
            "装了 smtez 也可以直接读它当前板子的位号和飞达（只读）。"
        )
        self.machine_btn.clicked.connect(lambda: self.machineRequested.emit())
        self.scale = QComboBox()
        self.scale.setObjectName("weldScale")
        self.scale.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        for text, value in (("90%", 0.9), ("100%", 1.0), ("110%", 1.1)):
            self.scale.addItem(text, value)
        index = self.scale.findData(self._scale)
        self.scale.setCurrentIndex(index if index >= 0 else 1)
        self.scale.setToolTip("界面缩放（只影响焊接页，跟随系统 DPI）")
        self.scale.currentIndexChanged.connect(self._scale_changed)

        self.table = _WeldTable(0, 5)
        self.table.setObjectName("weldTable")
        self.table.setFrameShape(QFrame.Shape.NoFrame)
        self.table.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.table.setHorizontalHeaderLabels(
            ["位号", "参数 · 型号", "封装", "用量", "状态"]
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
        header.setSectionsClickable(True)
        header.setFixedHeight(30)
        header.setMinimumSectionSize(50)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.sectionResized.connect(self._on_main_section_resized)
        header.sectionHandleDoubleClicked.connect(self._autosize_main_column)
        self.table.cellClicked.connect(self._cell_clicked)
        self.table.verticalScrollBar().valueChanged.connect(self._on_scrolled)
        self.table.itemSelectionChanged.connect(self._repaint_rows)
        self.table.itemSelectionChanged.connect(lambda: self._clear_hover())
        self.table.viewport().installEventFilter(self)
        self.table.installEventFilter(self)

        self._empty_text = (
            "还没有读到 BOM。\n"
            "打开立创焊接 HTML（或「立创在线」）后，第二次点击行会展开需求与库位；"
            "在展开表的库位文字上悬停可以看这个盒子的库位图。"
        )
        self.empty = QLabel(self._empty_text)
        self.empty.setObjectName("weldEmpty")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setWordWrap(True)

        self.recommend = _RecommendCard(self)
        self.recommend.complete.connect(self._complete_group)
        self.recommend.prevRequested.connect(lambda: self._nav_recommend(-1))
        self.recommend.nextRequested.connect(lambda: self._nav_recommend(1))
        self.recommend.titleClicked.connect(self._show_recent_menu)
        self.recommend.slotChosen.connect(self._choose_slot)
        self.recommend.candidatePicked.connect(self._candidate_from_card)
        self.recommend.locateRequested.connect(self.locateRequested)
        self.recommend.table.slotHovered.connect(self._show_slotmap)
        self.recommend.table.hoverLeft.connect(self._maybe_hide_slotmap)

        self.notice = _RecommendNotice(self)
        self.notice.continueRequested.connect(self._confirm_phase_notice)
        self.notice.reviewRequested.connect(self._review_pending_phase)
        self.board = _RecommendBoard(self)
        self.board.categoryPicked.connect(self._select_category)
        self.board.categoryHovered.connect(self._preview_category)
        self.board.groupPicked.connect(self._pick_board_group)
        recommend_inner = QWidget()
        recommend_inner.setObjectName("weldRecommendContent")
        recommend_inner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        inner = QVBoxLayout(recommend_inner)
        inner.setContentsMargins(0, 0, 0, 0)
        inner.setSpacing(10)
        inner.addWidget(self.notice)
        inner.setAlignment(self.notice, Qt.AlignmentFlag.AlignTop)
        inner.addWidget(self.board)
        inner.setAlignment(self.board, Qt.AlignmentFlag.AlignTop)
        inner.addWidget(self.recommend, 1)
        inner.setAlignment(self.recommend, Qt.AlignmentFlag.AlignTop)
        self.notice.hide()
        self.board.hide()

        recommend_scroll = QScrollArea()
        recommend_scroll.setObjectName("weldRecommendScroll")
        recommend_scroll.setWidgetResizable(True)
        recommend_scroll.setFrameShape(QFrame.Shape.NoFrame)
        recommend_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        recommend_scroll.setWidget(recommend_inner)
        self.recommend_page = recommend_scroll

        self.stack = QStackedWidget()
        self.stack.addWidget(self.recommend_page)
        self.stack.addWidget(self.table)
        self.stack.addWidget(self.empty)
        self.stack.installEventFilter(self)

        head = QHBoxLayout()
        head.setSpacing(8)
        head.setContentsMargins(0, 0, 0, 0)
        head.addWidget(self.segment)
        head.addWidget(self.board_label)
        head.addWidget(self.library_btn)
        head.addWidget(self.machine_btn)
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
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)
        layout.addLayout(head)
        layout.addWidget(self.filters_widget)
        layout.addWidget(self.stack, 1)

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
            "#weldPanel{background:#ffffff;border:1px solid #edf0f3;border-radius:8px;}"
            "#weldPanel QLineEdit#weldSearch{background:#f7f8fa;border:1px solid #edf0f3;"
            "border-radius:6px;padding:5px 10px;}"
            "#weldPanel QLineEdit#weldSearch:focus{background:#ffffff;border-color:#cbdaf8;}"
            "#weldPanel QPushButton#weldChip{border:0;border-radius:6px;padding:4px 9px;"
            "color:#687386;background:#f6f7f9;}"
            "#weldPanel QPushButton#weldChip:hover{background:#eef1f5;}"
            "#weldPanel QPushButton#weldChip:checked{background:#eaf1fe;color:#2f6fed;"
            "font-weight:600;}"
            "#weldSegBox{background:#f5f6f8;border-radius:6px;}"
            "#weldSeg{border:0;border-radius:5px;padding:4px 11px;color:#687386;"
            "background:transparent;}"
            "#weldSeg:hover{background:#eef1f5;}"
            "#weldSeg:checked{background:#ffffff;color:#1b2331;font-weight:600;}"
            "#weldBoard{color:#1b2331;font-weight:600;}"
            "#weldScale{background:transparent;border:0;color:#8b95a7;padding:2px 4px;}"
            "#weldStats{color:#8b95a7;}"
            "#weldEmpty{color:#8b95a7;padding:24px;}"
            "#weldTable{background:#ffffff;border:0;outline:0;}"
            "#weldTable::item{border:0;padding:0 8px;}"
            "#weldTable QHeaderView::section{background:#ffffff;border:0;"
            "border-bottom:1px solid #edf0f3;color:#8993a3;"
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
            "#weldRecommendScroll{background:#ffffff;border:0;}"
            "#weldRecommendContent{background:#ffffff;}"
            "#weldCard{background:#ffffff;border:1px solid #edf0f3;border-radius:8px;}"
            "#weldCardTitle{color:#1b2331;font-weight:700;}"
            "#weldCardCount{color:#5b6577;}"
            "#weldCardSide{color:#2f6fed;background:#f2f6ff;border-radius:5px;"
            "padding:1px 7px;}"
            "#weldNotice{background:#f7f9fc;border:1px solid #edf0f3;"
            "border-radius:8px;}"
            "#weldNoticeTitle{color:#1b2331;font-weight:700;}"
            "#weldNoticeText{color:#5b6577;}"
            "#weldNoticePrimary{background:#2f6fed;color:#ffffff;border:0;"
            "border-radius:8px;padding:6px 18px;font-weight:600;}"
            "#weldNoticePrimary:hover{background:#255ec9;}"
            "#weldNoticeGhost{background:#ffffff;color:#2f6fed;"
            "border:1px solid #c9daf7;border-radius:8px;padding:6px 16px;}"
            "#weldNoticeGhost:hover{background:#e8f0ff;border-color:#2f6fed;}"
            "#weldBoard{background:transparent;border:0;}"
            "#weldCatBar{background:#f5f6f8;border-radius:6px;}"
            "#weldCatButton{border:0;border-radius:5px;padding:5px 8px;"
            "color:#5b6577;background:transparent;}"
            "#weldCatButton:hover{background:#eef1f5;}"
            "#weldCatButton:checked{background:#ffffff;color:#1b2331;"
            "font-weight:600;}"
            "#weldCatButton:disabled{color:#c2cad8;background:transparent;}"
            "#weldBoardHint{color:#8b95a7;padding:2px 4px;}"
            "#weldBoardFooter{color:#8b95a7;}"
            "#weldCardSpec{color:#7a8497;}"
            "#weldCardRefs{color:#3d4657;}"
            "#weldCardMore{color:#2f6fed;font-weight:600;background:transparent;}"
            "#weldCardHint{color:#96600e;background:#fff9ef;border-radius:5px;"
            "padding:5px 8px;}"
            "#weldCardPrimary{background:#2f6fed;color:#ffffff;border:0;"
            "border-radius:6px;padding:6px 10px;font-weight:600;}"
            "#weldCardPrimary:hover{background:#255ec9;}"
            "#weldCardPrimary:disabled{background:#c7d6f5;color:#ffffff;}"
            "#weldCardNav{background:transparent;border:0;color:#2f6fed;"
            "padding:2px 0;font-weight:600;}"
            "#weldCardNav:hover{color:#255ec9;}"
            "#weldCardNav:disabled{color:#b9c3d2;}"
            "#weldSlotTable{background:#ffffff;border:0;outline:0;}"
            "#weldSlotTable::item{border:0;padding:0 6px;}"
            "#weldSlotTable QHeaderView::section{background:#ffffff;border:0;"
            "border-bottom:1px solid #eef1f6;color:#98a1b2;padding:4px 6px;}"
            "#weldSlotTable QScrollBar:vertical{width:6px;background:transparent;}"
            "#weldSlotTable QScrollBar::handle:vertical{background:#d8dee9;"
            "border-radius:3px;min-height:20px;}"
            "#weldSlotTable QScrollBar::add-line,#weldSlotTable QScrollBar::sub-line{"
            "height:0;}"
            "#weldCandidateCell{background:#fafbfc;}"
            "#weldAltCell{background:#e7f7ee;}"
            "#weldSlotText{color:#55607a;background:transparent;}"
            "#weldCandidateTag{color:#7a8497;background:#eef1f6;border-radius:3px;"
            "padding:0 4px;}"
            "#weldAltTag{color:#197a45;background:#e7f7ee;border-radius:3px;"
            "padding:0 4px;}"
            "#weldCandidateWhy{color:#9aa3b2;background:transparent;}"
            "#weldAltWhy{color:#2e7d55;background:transparent;}"
            "#weldRedWhy{color:#9aa3b2;background:transparent;}"
            "#weldRedSummary{color:#c0392b;font-weight:600;background:transparent;}"
            "#weldRedDetail{color:#8b95a7;background:#fff6f6;border-radius:4px;"
            "padding:3px 6px;}"
            "#weldInline{background:#ffffff;border-left:2px solid #2f6fed;}"
            "#weldInlineIcon{background:transparent;border:0;color:#8b95a7;"
            "font-size:12px;padding:0;}"
            "#weldInlineIcon:hover{color:#2f6fed;background:#eef4ff;"
            "border-radius:4px;}"
            "#weldInlineConfirm{background:#2f6fed;color:#ffffff;border:0;"
            "border-radius:8px;font-weight:600;}"
            "#weldInlineConfirm:hover{background:#255ec9;}"
            "#weldInlineConfirm:disabled{background:#e4e9f2;color:#9aa3b2;}"
            "#weldPendingCell{background:#f5faff;}"
            '#weldPendingCell[selected="true"]{background:#eaf1fe;'
            "border-left:3px solid #2f6fed;}"
            "#weldPendingTag{color:#1d6fd6;background:#e6f2ff;"
            "border-radius:3px;padding:0 4px;}"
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

    def _load_cols(self, key: str, count: int, defaults: list[int]) -> list[int]:
        raw = self._settings.value(key, None)
        if isinstance(raw, str):
            try:
                raw = [int(part) for part in raw.replace(";", ",").split(",") if part.strip()]
            except (TypeError, ValueError):
                raw = None
        if isinstance(raw, (list, tuple)) and len(raw) == count:
            try:
                return [int(value) for value in raw]
            except (TypeError, ValueError):
                pass
        return list(defaults)

    def _save_cols(self, key: str, widths: list[int]) -> None:
        self._settings.setValue(key, [int(width) for width in widths])

    def _apply_columns(self) -> None:
        metrics = self.table.fontMetrics()
        defaults = [
            max(MAIN_COL_MIN[REF_COL], metrics.horizontalAdvance("R1, R2, R3") + 30),
            220,
            max(MAIN_COL_MIN[FOOT_COL], metrics.horizontalAdvance("SOT-89-3") + 24),
            max(MAIN_COL_MIN[QTY_COL], metrics.horizontalAdvance("999 个") + 18),
            80 if self.width() >= 600 else MAIN_COL_MIN[STATUS_COL],
        ]
        widths = self._load_cols("cols/main", 5, defaults)
        self._loading_cols = True
        try:
            for col, width in enumerate(widths):
                self.table.setColumnWidth(col, max(MAIN_COL_MIN[col], int(width)))
        finally:
            self._loading_cols = False
        self._status_icon_only = self.width() < 600

    def _on_main_section_resized(self, index: int, _old: int, new: int) -> None:
        if self._loading_cols or not (0 <= index < 5):
            return
        minimum = MAIN_COL_MIN[index]
        if new < minimum:
            self._loading_cols = True
            try:
                self.table.setColumnWidth(index, minimum)
            finally:
                self._loading_cols = False
        self._save_cols(
            "cols/main", [self.table.columnWidth(col) for col in range(5)]
        )

    def _autosize_main_column(self, index: int) -> None:
        if not (0 <= index < 5):
            return
        self.table.resizeColumnToContents(index)
        if self.table.columnWidth(index) < MAIN_COL_MIN[index]:
            self._loading_cols = True
            try:
                self.table.setColumnWidth(index, MAIN_COL_MIN[index])
            finally:
                self._loading_cols = False
        self._save_cols(
            "cols/main", [self.table.columnWidth(col) for col in range(5)]
        )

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

    def set_mode(self, mode: str) -> None:
        if mode not in ("machine", "recommend", "search"):
            return
        if self._mode == mode:
            return
        was_flow = self._mode in ("machine", "recommend")
        self._mode = mode
        self.segment.set_mode(mode)
        self._collapse_inline(animate=False)
        self._click_token = ""
        self._clear_hover()
        if was_flow and mode in ("machine", "recommend"):
            # 机贴 / 手贴是两拨完全不同的组：换模式就重新选分类、从头开始
            self._category = ""
            self._first_side = SIDE_TOP
            self._recommend_token = ""
            self._recommend_last = ""
            self._recommend_viewing_welded = False
            self._recommend_focused = ""
            self._phase_notice = None
        self.board.set_mode(mode)
        self.filters_widget.setVisible(mode == "search")
        if mode == "search":
            self._rebuild()
        else:
            self._update_recommend()
            self._sync_stack()
        if mode in ("machine", "recommend"):
            self._sync_recommend_focus()
        self._update_stats()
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
        if self._mode not in ("recommend", "machine"):
            return
        self._recommend_focused = token
        QTimer.singleShot(0, partial(self._emit_signal, "rowFocus", token))

    def _emit_signal(self, name: str, *args) -> None:
        """页面/面板已经销毁时，延后一拍的信号直接丢掉，别在测试收尾时报错。"""
        try:
            getattr(self, name).emit(*args)
        except RuntimeError:
            pass

    def _recommend_order_all(self) -> list[tuple[WeldRow, str]]:
        """按推荐顺序排列的全部组（含已焊，供「上一组/下一组」回看）。"""
        rows = recommend_sorted(
            [row for row, _token in self._items], self._first_side
        )
        by_id = {id(row): token for row, token in self._items}
        return [
            (row, by_id[id(row)]) for row in rows if id(row) in by_id
        ]

    def _machine_state(self, row: WeldRow) -> str:
        """这一组和机贴资料的关系；没有机贴资料时返回空串。"""
        if not self._machine_refs:
            return ""
        return coverage(row.refs, self._machine_refs)

    def has_machine(self) -> bool:
        return bool(self._machine_refs)

    def _machine_scope(self) -> list[tuple[WeldRow, str]]:
        """机贴模式管的组：整组位号都在坐标文件里。"""
        return [
            (row, token)
            for row, token in self._items
            if row.refs and row.usage > 0 and self._machine_state(row) == "machine"
        ]

    def _hand_scope(self, work_only: bool = False) -> list[tuple[WeldRow, str]]:
        """手贴模式管的组：坐标文件里没有的（只对上一部分的也算手贴）。

        `work_only` 只要真要动手的组；统计里的分母连「无需焊接」的组一起数，
        这样没机贴资料时和以前的「已定位 / 已焊」一个口径。
        """
        return [
            (row, token)
            for row, token in self._items
            if self._machine_state(row) != "machine"
            and (not work_only or (row.refs and row.usage > 0))
        ]

    def mode_scope(self) -> tuple[list[tuple[WeldRow, str]], str]:
        """当前模式自己那一拨组，和这一模式用的那个字（贴 / 焊）。

        机贴和手贴是两拨完全不重叠的组：统计、看板、当前组只算自己那拨，
        一方的进度不会跑到另一方去。搜索模式看全板。
        """
        if self._mode == "machine":
            return self._machine_scope(), "贴"
        if self._mode == "recommend":
            return self._hand_scope(), "焊"
        return list(self._items), "焊"

    def machine_groups(self) -> int:
        """机贴一组的数量（不算已贴）。"""
        return len(self._machine_scope())

    def machine_parts(self) -> int:
        """机贴一颗的总数。"""
        return sum(row.usage for row, _token in self._machine_scope())

    def hand_groups(self) -> int:
        """留给手贴 / 手焊的组数。"""
        return len(self._hand_scope(work_only=True))

    def _machine_index(self, row: WeldRow) -> int:
        """贴片机贴这一组的顺序；取组里最靠前的位号。"""
        best = 10**9
        for ref in row.refs:
            index = self._machine_order.get(ref)
            if index is not None and index < best:
                best = index
        return best

    def _machine_rows(self) -> list[tuple[WeldRow, str]]:
        rows = [
            (row, token)
            for row, token in self._recommend_order_all()
            if self._machine_state(row) == "machine"
        ]
        rows.sort(
            key=lambda pair: (
                self._machine_index(pair[0]),
                natural_key(pair[0].refs[0] if pair[0].refs else pair[0].value),
            )
        )
        return rows

    @staticmethod
    def _machine_categories(row: WeldRow) -> tuple[str, ...]:
        """机贴只分顶面、底面；分不出面的一律当顶面（贴片机不会贴直插）。"""
        keys: list[str] = []
        if row.top_refs:
            keys.append(SIDE_TOP)
        if row.bottom_refs:
            keys.append(SIDE_BOTTOM)
        return tuple(keys) or (SIDE_TOP,)

    def _category_order(self, category: str) -> list[tuple[WeldRow, str]]:
        """某一类（顶面 / 底面 / 直插）按推荐顺序排列的全部组。

        机贴模式只走坐标文件里有的组，顺序也按贴片机文件排；手贴模式反过来，
        把机贴的组剔掉，免得两组人抢同一颗料。
        """
        out: list[tuple[WeldRow, str]] = []
        if self._mode == "machine":
            if category == "through":
                return []
            for row, token in self._machine_rows():
                if category == SIDE_TOP and SIDE_TOP in self._machine_categories(row):
                    out.append((row, token))
                elif category == SIDE_BOTTOM and SIDE_BOTTOM in self._machine_categories(row):
                    out.append((row, token))
            return out
        for row, token in self._recommend_order_all():
            if self._machine_state(row) == "machine":
                continue
            if category == "through":
                if is_through_hole(row):
                    out.append((row, token))
            elif not is_through_hole(row):
                if category == SIDE_TOP and row.top_refs:
                    out.append((row, token))
                elif category == SIDE_BOTTOM and row.bottom_refs:
                    out.append((row, token))
        return out

    def _category_counts(self) -> dict[str, tuple[int, int]]:
        """每类 (已焊, 总数)；没有位号 / 0 用量的组不算。"""
        counts = {"top": [0, 0], "bottom": [0, 0], "through": [0, 0]}
        machine_mode = self._mode == "machine"
        for row, token in self._recommend_order_all():
            if not row.refs or row.usage <= 0:
                continue
            state = self._machine_state(row)
            if machine_mode:
                if state != "machine":
                    continue
                keys = self._machine_categories(row)
            else:
                if state == "machine":
                    continue
                keys = self._categories_of(row)
            done = token in self._welded
            for key in keys:
                counts[key][1] += 1
                if done:
                    counts[key][0] += 1
        return {key: (value[0], value[1]) for key, value in counts.items()}

    @staticmethod
    def _categories_of(row: WeldRow) -> tuple[str, ...]:
        """一组会出现在哪些分类里；正反都有的组顶面、底面都算。"""
        if is_through_hole(row):
            return ("through",)
        keys: list[str] = []
        if row.top_refs:
            keys.append("top")
        if row.bottom_refs:
            keys.append("bottom")
        return tuple(keys)

    def _no_need_names(self) -> list[str]:
        return [
            row.value.strip() or row.model.strip() or "（无位号）"
            for row, _token in self._recommend_order_all()
            if not row.refs or row.usage <= 0
        ]

    def _select_category(self, category: str) -> None:
        """三选一：顶面 / 底面 / 直插，按这一类的推荐顺序开始焊。"""
        if category not in ("top", "bottom", "through"):
            return
        if self._mode == "machine" and category == "through":
            return
        if category == self._category:
            return
        first = not self._category
        self._category = category
        if first and category in (SIDE_TOP, SIDE_BOTTOM):
            # 先点哪一面就从哪一面开始；正反都有的组排在第二面做。
            self._first_side = category
        self._recommend_token = ""
        self._recommend_last = ""
        self._phase_notice = None
        self.sidePreview.emit(())
        self._update_recommend(force_next=True)
        self._sync_stack()
        self._update_stats()

    def _preview_category(self, category: str) -> None:
        """悬停分类按钮时在 3D 里预览这一类要焊的位号。"""
        if category != "through":
            self._preview_side(category)
            return
        top: list[str] = []
        bottom: list[str] = []
        for row, _token in self._items:
            if not is_through_hole(row):
                continue
            if self._mode == "machine" and self._machine_state(row) != "machine":
                continue
            top.extend(row.top_refs)
            bottom.extend(row.bottom_refs)
        # 直插件正反面都在，不替用户转视角
        self.sidePreview.emit(
            {"top": tuple(top), "bottom": tuple(bottom), "side": ""}
        )

    def _preview_side(self, side: str) -> None:
        """悬停顶面 / 底面时在 3D 里预览这一面的位号。

        只把这一面的位号交给 3D，另一面留空：3D 里顶层染蓝、底层染橙，
        两类分开才不会混成同一种颜色。机贴 / 手贴各管各的，预览也不混。
        """
        top: list[str] = []
        bottom: list[str] = []
        for row, _token in self._items:
            if is_through_hole(row):
                continue
            if self._mode in ("machine", "recommend"):
                in_machine = self._machine_state(row) == "machine"
                if in_machine != (self._mode == "machine"):
                    continue
            if side == SIDE_TOP:
                top.extend(row.top_refs)
            elif side == SIDE_BOTTOM:
                bottom.extend(row.bottom_refs)
        # 点顶面就转到顶面看、点底面就转到背面看，3D 里正好对着这一面
        self.sidePreview.emit(
            {"top": tuple(top), "bottom": tuple(bottom), "side": side}
        )

    def group_mode(self, token: str) -> str:
        """这一组归哪一拨：「machine」机贴，「hand」手贴；查不到返回空串。"""
        row = next((item for item, tok in self._items if tok == token), None)
        if row is None:
            return ""
        return "machine" if self._machine_state(row) == "machine" else "hand"

    def in_mode_scope(self, token: str) -> bool:
        """这一组归当前模式管吗；搜索模式看全板，一律算管。"""
        if self._mode not in ("machine", "recommend"):
            return True
        owner = self.group_mode(token)
        return owner == ("machine" if self._mode == "machine" else "hand")

    def _pick_board_group(self, token: str) -> None:
        """点看板上的组：切到这一组的详情卡，并在 3D 里选中对应元件。"""
        if not token:
            return
        if not self.in_mode_scope(token):
            # 3D 里点的是另一拨的组：这组不在当前模式的清单里，别硬塞进来
            return
        if token in self._welded:
            self._set_recommend(token, allow_welded=True, force_focus=True)
        else:
            self._set_recommend(token, force_focus=True)
        self._update_stats()

    def follow_group(self, token: str) -> bool:
        """3D 里点了某一组里的元件：手贴 / 机贴页切到这一组。

        组在别的分类（顶面 / 底面 / 直插）时先切类，否则下一轮刷新会被当前
        分类的推荐顺序踢回去。返回是否真的换了组。
        """
        if self._mode not in ("recommend", "machine") or not token:
            return False
        row = next((item for item, tok in self._items if tok == token), None)
        if row is None or token == self._recommend_token:
            return False
        if not self.in_mode_scope(token):
            # 机贴的组别切到手贴页里（反过来也一样），免得拿错料
            return False
        cats = (
            self._machine_categories(row)
            if self._mode == "machine"
            else self._categories_of(row)
        )
        if cats and self._category not in cats:
            # 当前分类里没有这一组（或者还没选分类）：先切过去，否则下一轮
            # 刷新会被推荐顺序踢回原来的分类
            self._select_category(cats[0])
        self._pick_board_group(token)
        return True

    def _sync_board(self) -> None:
        """分类按钮显示进度；当前类的组打勾，焊完或无需焊接的都勾上。"""
        machine_mode = self._mode == "machine"
        if machine_mode and not self._machine_refs:
            self.board.set_categories(
                {"top": (0, 0), "bottom": (0, 0), "through": (0, 0)}, ""
            )
            self.board.set_groups([], "")
            self.board.set_hint(
                "还没有机贴资料。点上面的「机贴资料…」选贴片机读的坐标文件，"
                "或直接读 smtez 的板子；文件里有的位号就会进这里。"
            )
            self.board.set_current("")
            return
        counts = self._category_counts()
        entries: list[tuple[WeldRow, str, bool]] = []
        if self._category:
            for row, token in self._category_order(self._category):
                if not row.refs or row.usage <= 0:
                    continue
                entries.append((row, token, token in self._welded))
        notes: list[str] = []
        if not machine_mode:
            no_need = self._no_need_names()
            if no_need:
                line = f"✓ 无需焊接 {len(no_need)} 组：" + "、".join(no_need[:6])
                if len(no_need) > 6:
                    line += "…"
                notes.append(line)
        if self._category and entries and all(
            done for _row, _token, done in entries
        ):
            left = any(
                done < total
                for key, (done, total) in counts.items()
                if key != self._category
            )
            if machine_mode:
                notes.append(
                    "这一面都贴完了，"
                    + ("点另一面继续。" if left else "机贴的组都贴完了，可以切到手贴模式。")
                )
            else:
                notes.append(
                    "这一类的都焊完了，"
                    + ("点其他分类继续。" if left else "整块板都处理完了。")
                )
        if self._category and not entries:
            self.board.set_hint(
                "这一面没有机贴的组，点另一面看看。"
                if machine_mode
                else "这一类没有要处理的组，点其他分类看看。"
            )
        elif machine_mode:
            if self.machine_groups():
                self.board.set_hint(
                    "选一面开始机贴：顶面、底面。按坐标文件的顺序上料，贴完标记已贴。"
                )
            else:
                self.board.set_hint(
                    "坐标文件里没有整组对上的位号，都留在手贴模式；"
                    "确认一下导入的是不是这块板的坐标文件。"
                )
        else:
            self.board.set_hint("选一类开始推荐焊接：顶面、底面、直插。")
        self.board.set_categories(counts, self._category)
        self.board.set_groups(entries, self._category, "\n".join(notes))
        self.board.set_current(self._recommend_token)

    def _recommend_queue(self) -> list[tuple[WeldRow, str]]:
        """当前分类按推荐顺序排列的未焊组；没选分类时为空。"""
        if not self._category:
            return []
        return [
            (row, token)
            for row, token in self._category_order(self._category)
            if token not in self._welded
        ]

    def _full_recommend_order(self) -> list[str]:
        if not self._category:
            return []
        return [token for _row, token in self._category_order(self._category)]

    def _recommend_successor(self, last_token: str) -> str:
        order = self._full_recommend_order()
        if not order:
            return ""
        start = order.index(last_token) + 1 if last_token in order else 0
        for offset in range(len(order)):
            token = order[(start + offset) % len(order)]
            if token not in self._welded:
                return token
        return ""

    def _set_recommend(
        self,
        token: str,
        remember: bool = True,
        allow_welded: bool = False,
        force_focus: bool = False,
    ) -> None:
        if not token:
            return
        viewing_welded = token in self._welded
        if viewing_welded and not allow_welded:
            return
        row = next((item for item, _tok in self._items if _tok == token), None)
        if row is None:
            return
        phase = row_phase(row, self._first_side)
        if self._phase_notice is not None and (
            viewing_welded or self._phase_notice[0] != phase
        ):
            self._phase_notice = None
        if not viewing_welded and self._needs_phase_gate(row):
            # 换段确认放在推荐页顶部；先把新一段的组显示出来，不拦操作。
            self._confirmed_phase = phase
            self._phase_notice = self._phase_notice_payload(row, token)
        changed = token != self._recommend_token
        self._recommend_token = token
        self._recommend_last = token
        self._recommend_viewing_welded = viewing_welded
        self.recommend.show()
        machine = self._mode == "machine"
        self.recommend.set_group(
            row,
            token,
            self._active_slots.get(token),
            self._pending_by_token.get(token, []),
            readonly=viewing_welded,
            machine=machine,
            feeder=self._feeder_text(row) if machine else "",
        )
        self._update_recommend_nav()
        self._refresh_recommend_notice()
        self.board.set_current(token)
        if remember and not viewing_welded:
            self._remember_recommend(token)
        if self._mode in ("recommend", "machine"):
            self._sync_recommend_focus(force=changed or force_focus)

    def _has_smd(self) -> bool:
        return any(
            not is_through_hole(row) for row, _token in self._items
        )

    def _needs_phase_gate(self, row: WeldRow) -> bool:
        """进入新一段（翻面 / 直插）前确认上一段已经焊完。"""
        if self._mode != "recommend" or not self._has_smd():
            return False
        phase = row_phase(row, self._first_side)
        # 每切换一段只确认一次；第一段不用确认。
        return phase > 0 and phase > self._confirmed_phase

    def _phase_parts(self, phase: int) -> int:
        """某一段里还没焊的贴片有多少颗（按位号数）。"""
        return sum(
            len(row.top_refs) + len(row.bottom_refs)
            for row, token in self._items
            if token not in self._welded
            and self._machine_state(row) != "machine"
            and row_phase(row, self._first_side) == phase
        )

    @staticmethod
    def _left_text(left: int, what: str) -> str:
        if left <= 0:
            return f"{what}已经全部标记焊接完成。"
        return f"{what}还剩 {left} 颗没标记焊接。"

    def _phase_notice_payload(
        self, row: WeldRow, token: str
    ) -> tuple[int, str, str, str, str, str]:
        """换段提示条的内容：(段号, 标题, 说明, 继续按钮, 核对按钮, token)。"""
        phase = row_phase(row, self._first_side)
        if phase == PHASE_SECOND:
            first = "顶面" if self._first_side == SIDE_TOP else "底面"
            second = "底面" if self._first_side == SIDE_TOP else "顶面"
            title = f"接下来焊{second}贴片"
            text = (
                f"{self._left_text(self._phase_parts(PHASE_FIRST), first)}"
                f"想先检查就点右边「先核对{first}」，切到搜索逐项看。"
            )
            return (
                phase,
                title,
                text,
                f"继续焊{second}",
                f"先核对{first}",
                token,
            )
        left = sum(
            self._phase_parts(each)
            for each in (PHASE_FIRST, PHASE_SECOND)
        )
        title = "接下来焊直插 / 通孔件"
        text = (
            f"{self._left_text(left, '顶面 + 底面贴片')}"
            "想先检查就点右边「先核对贴片」，切到搜索逐项看。"
        )
        return phase, title, text, "继续焊直插", "先核对贴片", token

    def _confirm_phase_notice(self) -> None:
        self._phase_notice = None
        self._refresh_recommend_notice()

    def _review_pending_phase(self) -> None:
        notice = self._phase_notice
        self._phase_notice = None
        self._refresh_recommend_notice()
        if notice is None:
            return
        token = notice[5]
        row = next((item for item, tok in self._items if tok == token), None)
        if row is not None:
            self._search_for_pending_phase(row)

    def _refresh_recommend_notice(self) -> None:
        """提示条留在推荐页里：换段确认不弹窗。"""
        if self._mode == "search" or not self._items:
            self.notice.hide()
            self.board.hide()
            self.recommend.show()
            return
        self.board.show()
        self.recommend.setVisible(bool(self._recommend_token))
        if self._phase_notice is None:
            self.notice.hide()
            return
        _phase, title, text, ok, review, _token = self._phase_notice
        self.notice.show_phase(title, text, ok, review)

    def _search_for_pending_phase(self, row: WeldRow) -> None:
        """点「先核对」：切到搜索并选中上一段里还没焊的第一行。"""
        phase = row_phase(row, self._first_side)
        # 上一段其实已经全焊完：留在推荐页，别让用户无缘无故跳走。
        if not any(
            token not in self._welded
            and self._machine_state(item) != "machine"
            and row_phase(item, self._first_side) < phase
            for item, token in self._items
        ):
            return
        self.set_mode("search")
        pending = [
            (index, item, token)
            for index, (item, token) in enumerate(self._shown)
            if token not in self._welded
            and self._machine_state(item) != "machine"
            and row_phase(item, self._first_side) < phase
        ]
        if not pending:
            return
        # 先回到离当前最近的上一段（第二面 → 第一面），而不是一路退到更早。
        nearest = max(
            row_phase(item, self._first_side) for _index, item, _token in pending
        )
        for index, item, token in pending:
            if row_phase(item, self._first_side) != nearest:
                continue
            self._select_row(index)
            self._scroll_to_center(index)
            self.rowFocus.emit(token)
            break

    def reset_smd_confirmation(self) -> None:
        """换板 / 开始下一块板时，分类和换段确认重新来一次。"""
        self._confirmed_phase = -1
        self._phase_notice = None
        self._category = ""
        self._first_side = SIDE_TOP
        self.notice.hide()
        self.sidePreview.emit(())

    def _remember_recommend(self, token: str) -> None:
        if not token:
            return
        if token in self._recent_tokens:
            self._recent_tokens.remove(token)
        self._recent_tokens.insert(0, token)
        del self._recent_tokens[10:]

    def _update_recommend_nav(self) -> None:
        order = self._full_recommend_order()
        if self._recommend_token not in order:
            self.recommend.set_nav(False, False)
            return
        index = order.index(self._recommend_token)
        has_prev = index > 0
        has_next = any(
            token not in self._welded for token in order[index + 1:]
        )
        self.recommend.set_nav(has_prev, has_next)

    def _update_recommend(
        self, *, force_next: bool = False, last_token: str = ""
    ) -> None:
        # 只有一类要焊时不用让用户再点一下；多类时等用户三选一。
        if not self._category:
            available = [
                key
                for key, (_done, total) in self._category_counts().items()
                if total
            ]
            if len(available) == 1:
                self._category = available[0]
                if self._category in (SIDE_TOP, SIDE_BOTTOM):
                    self._first_side = self._category
        queue = self._recommend_queue()
        tokens = [token for _row, token in queue]
        # 用户点「上一组」回到已焊组查看时，刷新/轮询不要把他踢走。
        if not force_next and self._recommend_viewing_welded:
            if (
                self._recommend_token in self._welded
                and self._recommend_token in self._full_recommend_order()
            ):
                self._set_recommend(
                    self._recommend_token, allow_welded=True
                )
                self._sync_board()
                return
            self._recommend_viewing_welded = False
        if not tokens:
            self.recommend.hide()
            self._phase_notice = None
            self.notice.hide()
            self._recommend_token = ""
            self._recommend_last = ""
            self._recommend_focused = ""
            self._recommend_viewing_welded = False
            self._sync_board()
            return
        if not force_next and self._recommend_token in tokens:
            token = self._recommend_token
        else:
            anchor = last_token or self._recommend_token or self._recommend_last
            token = self._recommend_successor(anchor)
            if not token:
                token = tokens[0]
        self._set_recommend(token)
        self._sync_board()

    def _nav_recommend(self, delta: int) -> None:
        order = self._full_recommend_order()
        if not order:
            return
        if self._recommend_token in order:
            index = order.index(self._recommend_token)
        else:
            index = 0 if delta > 0 else len(order) - 1
        target = -1
        if delta > 0:
            # 向前只去没焊的组；已焊组只在往回看时出现。
            target = next(
                (
                    i
                    for i in range(index + 1, len(order))
                    if order[i] not in self._welded
                ),
                -1,
            )
        elif index > 0:
            target = index - 1
        if target < 0:
            self._update_recommend_nav()
            return
        token = order[target]
        if token in self._welded:
            self._set_recommend(token, allow_welded=True)
        else:
            self._set_recommend(token)
        self._update_stats()

    def _jump_recommend(self, token: str) -> None:
        tokens = [tok for _row, tok in self._recommend_queue()]
        if token not in tokens:
            return
        self._set_recommend(token)
        self._update_stats()

    def _build_recent_menu(self) -> QMenu:
        menu = QMenu(self)
        rows = {token: row for row, token in self._recommend_queue()}
        shown = 0
        for token in self._recent_tokens:
            row = rows.get(token)
            if row is None:
                continue
            label = (
                f"{row.value.strip() or row.model.strip()} · "
                f"{refs_summary(row, 4)} · {row.usage} 颗"
            )
            action = menu.addAction(label)
            if token == self._recommend_token:
                action.setCheckable(True)
                action.setChecked(True)
            action.triggered.connect(
                lambda _checked=False, t=token: self._jump_recommend(t)
            )
            shown += 1
            if shown >= 10:
                break
        if shown == 0:
            action = menu.addAction("还没有最近的组")
            action.setEnabled(False)
        return menu

    def _show_recent_menu(self) -> None:
        menu = self._build_recent_menu()
        menu.exec(
            self.recommend.value.mapToGlobal(
                QPoint(0, self.recommend.value.height())
            )
        )

    def _complete_group(self, token: str) -> None:
        if token in self._welded:
            return  # 回看已焊组时不能重复扣
        row = next((item for item, _tok in self._items if _tok == token), None)
        if row is None:
            return
        if self._phase_notice is not None:
            # 已经在这段里动手焊了，提示条就算看过。
            self._phase_notice = None
            self._refresh_recommend_notice()
        card_table = self.recommend.table
        kind = card_table.selected_kind()
        if kind in ("alt", "candidate"):
            alt = card_table.selected_slot()
            if alt is not None:
                self.inlineConfirm.emit(
                    token, "alt", (alt.box_id, alt.row, alt.col)
                )
                return
        if kind == "pending":
            part = card_table.selected_pending()
            if part is not None:
                self.inlineConfirm.emit(token, "pending", part.get("pn"))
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
        if slot is not None:
            self._queue_pick(token, slot, True)
            return
        # 库里完全找不到这个元件：不显示位置，但「焊接完成」只记已焊、不扣库存。
        self._queue_mark(token, True)

    # ---------------- 数据 ----------------
    def set_data(
        self,
        items: list[tuple[WeldRow, str]],
        solder_state: dict,
        welded: set[str],
        active_slots: dict[str, tuple[int, int, int]] | None = None,
        explicit_slots: set[str] | None = None,
        board_title: str = "",
        pending_by_token: dict[str, list[dict]] | None = None,
        welded_at: dict[str, float] | None = None,
        machine_refs=None,
        machine_source: str = "",
    ) -> None:
        machine_changed = self._take_machine(machine_refs, machine_source)
        self._items = list(items)
        self._solder_state = solder_state
        self._welded = set(welded)
        self._welded_at = {
            token: float(value)
            for token, value in (welded_at or {}).items()
            if token in welded
        }
        self._active_slots = dict(active_slots or {})
        self._explicit_slots = set(explicit_slots or set())
        self._pending_by_token = {
            token: list(parts)
            for token, parts in (pending_by_token or {}).items()
            if parts
        }
        if board_title:
            self._board_title = board_title
        rows = self._visible()
        if machine_changed or [token for _row, token in rows] != [
            token for _row, token in self._shown
        ]:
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
        self._sync_stack()

    def _take_machine(self, refs, source: str) -> bool:
        """换机贴资料：只改状态，不重建表格；返回是否真的换了。"""
        if refs is None:
            return False
        ordered = [str(ref).strip().upper() for ref in refs if str(ref).strip()]
        clean = set(ordered)
        source = str(source or "")
        if clean == self._machine_refs and source == self._machine_source:
            return False
        self._machine_refs = clean
        self._machine_source = source
        self._machine_order = {
            ref: index for index, ref in enumerate(dict.fromkeys(ordered))
        }
        # 分组归谁变了：分类和当前组作废
        self._category = ""
        self._first_side = SIDE_TOP
        self._recommend_token = ""
        self._recommend_last = ""
        self._recommend_focused = ""
        self._recommend_viewing_welded = False
        self._phase_notice = None
        return True

    def set_machine(self, refs, source: str = "") -> None:
        """页面导入 / 清除机贴资料后调这里；变了就整面板重画。"""
        if self._take_machine(refs, source):
            self._rebuild()

    def set_machine_feeders(self, feeders) -> None:
        """smtez 飞达快照：只用于在机贴卡片上提示这一组该上哪个飞达。"""
        self._machine_feeders = list(feeders or ())
        if self._items and self._mode == "machine":
            self._update_recommend()

    def _feeder_text(self, row: WeldRow) -> str:
        if not self._machine_feeders:
            return ""
        feeder = feeder_for(row.value or row.model, row.footprint, self._machine_feeders)
        if feeder is None:
            return ""
        used = f"（导入时已用 {feeder.used}）" if feeder.used else ""
        return f"smtez 上料：{feeder.label}{used}"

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
            self._machine_state(row),
            self._active_slots.get(token),
            token in self._explicit_slots,
            tuple(
                (
                    part.get("pn"),
                    part.get("qty"),
                    part.get("batch"),
                )
                for part in self._pending_by_token.get(token, [])
            ),
        )

    # ---------------- 过滤 ----------------
    def _visible(self) -> list[tuple[WeldRow, str]]:
        keyword = self.search.text().strip()
        chip = self.chip_group.checkedId()
        by_id = {id(row): token for row, token in self._items}
        ordered = [
            (row, by_id[id(row)])
            for row in recommend_sorted(
                [row for row, _token in self._items], self._first_side
            )
        ]
        out = []
        for row, token in ordered:
            welded = token in self._welded
            # 已焊和未焊同一张清单：「未焊接」只看没焊的，「已焊」只看焊过的。
            if chip == 1 and welded:
                continue
            if chip == 3 and not welded:
                continue
            if chip == 2 and row.slots:
                continue
            if chip == 4 and (row.slots or not row.suggestions):
                continue
            if keyword and not search_hit(row, keyword):
                continue
            out.append((row, token))
        return out

    def row_stays_after_weld(self, token: str) -> bool:
        """焊完后这一行还留在主清单里（「全部 / 已焊」且没被搜索过滤掉）。"""
        if self._mode != "search":
            return False
        if self.chip_group.checkedId() not in (0, 3):
            return False
        row = next((item for item, tok in self._items if tok == token), None)
        if row is None:
            return False
        keyword = self.search.text().strip()
        return not keyword or search_hit(row, keyword)

    def _sync_stack(self) -> None:
        self._refresh_recommend_notice()
        if not self._items:
            self.empty.setText(self._empty_text)
            self.stack.setCurrentWidget(self.empty)
        elif self._mode in ("recommend", "machine"):
            self.stack.setCurrentWidget(self.recommend_page)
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
        self._stop_inline_anim()
        token_at = self._selected_token()
        bar = self.table.verticalScrollBar()
        scroll = bar.value()
        self.table.clearSpans()
        self.table.setRowCount(0)
        self._row_sigs = {}
        self._inline = None
        self._inline_table = None
        self._inline_confirm = None
        self._inline_red = None
        rows = self._visible()
        self._shown = rows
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
        self._sync_stack()
        self._builds += 1

    def _fill_row(self, index: int, row: WeldRow, token: str) -> None:
        trow = self._table_row(index)
        value = plain(row.value)
        model = plain(row.model)
        if value and model.startswith(value):
            model = ""  # 立创「器件型号」常把参数再抄一遍（47uF 详情），别重复显示
        params = " · ".join(text for text in (value, model) if text) or "—"
        refs = ", ".join(row.refs) if row.refs else "—"

        refs_item = QTableWidgetItem(refs)
        refs_item.setData(Qt.ItemDataRole.UserRole, token)
        refs_item.setToolTip(refs)
        self.table.setItem(trow, REF_COL, refs_item)
        name_item = QTableWidgetItem(params)
        name_item.setToolTip(params)
        self.table.setItem(trow, NAME_COL, name_item)
        foot_text = row.footprint.strip() or "—"
        foot_item = QTableWidgetItem(foot_text)
        foot_item.setToolTip(foot_text)
        self.table.setItem(trow, FOOT_COL, foot_item)
        qty_text = f"{row.usage} 个"
        qty_item = QTableWidgetItem(qty_text)
        qty_item.setToolTip(qty_text)
        self.table.setItem(trow, QTY_COL, qty_item)

        status_text = _row_status(
            row, token, self._welded, self._machine_state(row)
        )
        status = QTableWidgetItem(status_text)
        status.setToolTip(status_text)
        self.table.setItem(trow, STATUS_COL, status)

        self.table.setRowHeight(trow, self._row_height())
        self._row_sigs[index] = self._row_signature(row, token)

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
        layout.setContentsMargins(6, 4, 6, 6)
        layout.setSpacing(4)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        close = QPushButton("⌃")
        close.setObjectName("weldInlineIcon")
        close.setFixedSize(18, 16)
        close.setFlat(True)
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        close.setToolTip("收起")
        close.clicked.connect(lambda: self._collapse_inline(animate=True))
        top.addStretch(1)
        top.addWidget(close, 0, Qt.AlignmentFlag.AlignTop)

        table = _SlotTable(widget)
        table.set_group(
            row,
            row.slots,
            self._active_slots.get(token),
            [(slot, why) for slot, _score, why in row.suggestions],
            self._pending_by_token.get(token, []),
        )
        table.slotChosen.connect(
            lambda box, r, c, t=token: self._choose_slot(t, box, r, c)
        )
        table.locateRequested.connect(self.locateRequested)
        table.slotHovered.connect(self._show_slotmap)
        table.hoverLeft.connect(self._maybe_hide_slotmap)
        table.currentCellChanged.connect(
            lambda *_args: self._update_inline_confirm(action_token=token)
        )
        table.pendingClicked.connect(
            lambda _part: self._update_inline_confirm(action_token=token)
        )
        red = _RedSummary(widget)
        red.update_from(table)

        confirm_row = QHBoxLayout()
        confirm_row.setContentsMargins(0, 0, 0, 0)
        confirm = QPushButton("确认焊接")
        confirm.setObjectName("weldInlineConfirm")
        confirm.setFixedSize(120, 30)
        confirm.setCursor(Qt.CursorShape.PointingHandCursor)
        confirm.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        confirm.clicked.connect(
            lambda: self._confirm_inline(token, table)
        )
        confirm_row.addStretch(1)
        confirm_row.addWidget(confirm, 0, Qt.AlignmentFlag.AlignRight)

        layout.addLayout(top)
        layout.addWidget(table)
        layout.addWidget(red)
        layout.addLayout(confirm_row)
        self.table.setSpan(trow, 0, 1, 5)
        self.table.setCellWidget(trow, 0, widget)
        target = max(80, widget.sizeHint().height())
        self.table.setRowHeight(trow, 0 if animate else target)
        self._inline = widget
        self._inline_table = table
        self._inline_confirm = confirm
        self._inline_red = red
        self._inline_target = target
        self._update_inline_confirm(action_token=token)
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
        self._inline_table.set_group(
            row,
            row.slots,
            self._active_slots.get(token),
            [(slot, why) for slot, _score, why in row.suggestions],
            self._pending_by_token.get(token, []),
        )
        if self._inline_red is not None:
            self._inline_red.update_from(self._inline_table)
        self._update_inline_confirm(action_token=token)
        target = max(80, self._inline.sizeHint().height())
        self._inline_target = target
        self.table.setRowHeight(shown + 1, target)

    def _update_inline_confirm(self, action_token: str) -> None:
        button = getattr(self, "_inline_confirm", None)
        table = getattr(self, "_inline_table", None)
        if button is None or table is None:
            return
        kind = table.selected_kind()
        welded = action_token in self._welded
        # 搜索页两种组混在一起：按钮用词跟着这一行自己的归属走
        word = "贴" if self.group_mode(action_token) == "machine" else "焊"
        if welded:
            restorable = kind == "pending" or any(
                key[0] == action_token for key in self._solder_state
            )
            button.setText(f"取消已{word}并恢复库存")
            button.setEnabled(restorable)
            button.setToolTip("" if restorable else "没有可恢复的扣减记录")
            return
        button.setText("确认焊接" if word == "焊" else "确认贴片")
        enabled = kind in ("slot", "alt", "pending")
        button.setEnabled(enabled)
        if enabled:
            button.setToolTip("")
        elif kind == "candidate":
            button.setToolTip("候选库位不能直接扣，请先确认")
        else:
            button.setToolTip("先选一个匹配库位、替代料或待入库行")

    def _confirm_inline(self, token: str, table: _SlotTable) -> None:
        if token in self._welded:
            self.inlineConfirm.emit(token, "restore", None)
            return
        kind = table.selected_kind()
        if kind in ("slot", "alt"):
            slot = table.selected_slot()
            if slot is not None:
                self.inlineConfirm.emit(
                    token, "alt" if kind == "alt" else "slot",
                    (slot.box_id, slot.row, slot.col),
                )
        elif kind == "pending":
            part = table.selected_pending()
            if part is not None:
                self.inlineConfirm.emit(token, "pending", part.get("pn"))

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
                self._inline_table = None
                self._inline_confirm = None
                self._inline_red = None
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
        self._inline_table = None
        self._inline_confirm = None
        self._inline_red = None
        self._table_remove_row(trow)

    def _table_remove_row(self, trow: int) -> None:
        if 0 <= trow < self.table.rowCount():
            self.table.removeRow(trow)

    def collapse_inline(self, animate: bool = True) -> None:
        self._collapse_inline(animate=animate)

    def recommend_token(self) -> str:
        return self._recommend_token

    def _choose_slot(self, token: str, box_id: int, row: int, col: int) -> None:
        if self._recommend_viewing_welded:
            return  # 回看已焊组：只查看，不改活动库位/库存
        row_obj = next((item for item, tok in self._items if tok == token), None)
        if row_obj is None:
            return
        slot = self._find_slot(row_obj, box_id, row, col)
        if slot is not None:
            self._queue_active(token, slot)

    def _candidate_from_card(
        self, token: str, box_id: int, row: int, col: int
    ) -> None:
        if self._recommend_viewing_welded:
            return
        # 点候选会重画推荐卡（格子里的控件正在发信号）：隔一拍再回写，避免删掉自己。
        QTimer.singleShot(
            0,
            partial(
                self._emit_signal,
                "candidatePicked",
                token,
                box_id,
                row,
                col,
            ),
        )

    @staticmethod
    def _find_slot(row: WeldRow, box_id: int, r: int, c: int):
        for slot in row.slots:
            if slot.box_id == box_id and slot.row == r and slot.col == c:
                return slot
        return None

    # ---------------- 库位图浮层 ----------------
    def _show_slotmap(self, slot: StockSlot, global_pos: QPoint) -> None:
        self._cancel_hide_hover()
        self._last_global = global_pos
        target = QRect()
        sender = self.sender()
        if isinstance(sender, _SlotTable):
            local = sender.viewport().mapFromGlobal(global_pos)
            index = sender.indexAt(local)
            if index.isValid():
                rect = sender.slot_text_rect(index)
                if not rect.isNull():
                    target = QRect(
                        sender.viewport().mapToGlobal(rect.topLeft()), rect.size()
                    )
        if not target.isNull():
            self._slotmap_target_rect = target
        same = (
            self._slotmap_slot is not None
            and self._slotmap.isVisibleTo(self)
            and self._slotmap_slot.box_id == slot.box_id
            and self._slotmap_slot.row == slot.row
            and self._slotmap_slot.col == slot.col
        )
        if not same:
            box = self.store.box(slot.box_id)
            cells = self.store.slots(slot.box_id)
            self._slotmap.set_slot(slot, box, cells)
            self._slotmap_slot = slot
        self._slotmap.place(self, self._slotmap_target_rect, global_pos)
        if not self._slotmap.isVisibleTo(self):
            self._slotmap.show()
        self._slotmap.raise_()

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
        if not isinstance(slot, StockSlot):
            raise TypeError(
                f"_queue_active 需要 StockSlot，收到 {type(slot).__name__}"
            )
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
        # 只在「同一行（token）+ 搜索模式」时切换展开/收起，不看时间戳/双击。
        # 3D 聚焦每次点击都要发：第二次点击既要重新聚焦，也要展开。
        same_row = self._mode == "search" and token == self._click_token
        self._click_token = token
        if self._expanded_token and self._expanded_token != token:
            self._collapse_inline(animate=False)
        self.rowFocus.emit(token)
        if same_row:
            if self._expanded_token == token:
                self._collapse_inline(animate=True)
            else:
                self._open_inline(shown)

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
            if row.key != key:
                continue
            if self._select_token(token) is None and self._has_filters():
                self.clear_filters()
                self._select_token(token)
            return

    def _select_token(self, token: str, scroll: bool = True) -> int | None:
        if not token:
            return None
        for index in range(self.table.rowCount()):
            item = self.table.item(index, REF_COL)
            if item is None or item.data(Qt.ItemDataRole.UserRole) != token:
                continue
            self.table.selectRow(index)
            if scroll:
                self.table.scrollToItem(item)
            return index
        return None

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
        """3D 点中的位号 → 选中并滚到对应 BOM 行。

        返回 found / cleared / missing / blank。
        """
        ref = (ref or "").strip()
        if not ref:
            self.clear_board_highlight()
            return "blank"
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
        token = self._shown[index][1]
        self._syncing = True
        try:
            # 展开区如果停在别的行，先收起；再按普通二次点击的同一路径展开目标行。
            if self._expanded_shown >= 0 and self._expanded_token != token:
                self._collapse_inline(animate=False)
                self._open_inline(index)
            self._select_row(index)
            self._scroll_to_center(index)
        finally:
            self._syncing = False
        self._start_flash(index)
        return "cleared" if cleared else "found"

    def _select_row(self, index: int) -> int:
        """按普通单击行的路径选中某一行；index 是 _shown 的下标。"""
        table_row = self._table_row(index)
        item = self.table.item(table_row, 0)
        if item is None:
            return -1
        self.table.setCurrentCell(table_row, NAME_COL)
        self.table.selectRow(table_row)
        return table_row

    def _scroll_to_center(self, index: int) -> None:
        """滚到可视区中间；scrollToItem 只调一次，随后 200ms 平滑到位。"""
        table_row = self._table_row(index)
        item = self.table.item(table_row, 0)
        if item is None:
            return
        bar = self.table.verticalScrollBar()
        start = bar.value()
        self.table.scrollToItem(
            item, QAbstractItemView.ScrollHint.PositionAtCenter
        )
        target = bar.value()
        bar.setValue(start)
        if self._scroll_anim is not None:
            self._scroll_anim.stop()
            self._scroll_anim.deleteLater()
            self._scroll_anim = None
        if start == target:
            return
        anim = QPropertyAnimation(bar, b"value", self)
        anim.setStartValue(start)
        anim.setEndValue(target)
        anim.setDuration(200)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._scroll_anim = anim
        anim.start()

    def _start_flash(self, index: int) -> None:
        self._flash_token += 1
        token = self._flash_token
        self._flash_row = index
        self._flash_alpha = 1.0
        if self._flash_anim is not None:
            self._flash_anim.stop()
            self._flash_anim.deleteLater()
            self._flash_anim = None
        anim = QVariantAnimation(self)
        anim.setStartValue(1.0)
        anim.setEndValue(0.0)
        anim.setDuration(self.FLASH_MS)
        anim.valueChanged.connect(
            lambda value: self._set_flash_alpha(float(value))
        )
        anim.finished.connect(lambda: self._end_flash(token))
        self._flash_anim = anim
        anim.start()
        self._repaint_rows()

    def fade_row(self, token: str) -> None:
        """确认焊接后先让这行淡出 120ms，再从主清单移除。"""
        if not token:
            return
        self._fade_token = token
        self._fade_alpha = 0.0
        if self._fade_anim is not None:
            self._fade_anim.stop()
            self._fade_anim.deleteLater()
            self._fade_anim = None
        anim = QVariantAnimation(self)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setDuration(120)
        anim.valueChanged.connect(self._set_fade_alpha)
        anim.finished.connect(self._end_fade)
        self._fade_anim = anim
        anim.start()
        self._repaint_rows()

    def _set_fade_alpha(self, value) -> None:
        self._fade_alpha = max(0.0, min(1.0, float(value)))
        self._repaint_rows()

    def _end_fade(self) -> None:
        self._fade_anim = None
        self._repaint_rows()

    def _set_flash_alpha(self, value: float) -> None:
        self._flash_alpha = max(0.0, min(1.0, value))
        self._repaint_rows()

    def _end_flash(self, token: int) -> None:
        if token != self._flash_token:
            return
        self._flash_row = -1
        self._flash_alpha = 0.0
        self._flash_anim = None
        self._repaint_rows()

    def clear_board_highlight(self) -> None:
        """页面点空白：只清淡蓝高亮，不动选中和滚动。"""
        self._flash_token += 1
        if self._flash_anim is not None:
            self._flash_anim.stop()
            self._flash_anim.deleteLater()
            self._flash_anim = None
        self._flash_row = -1
        self._flash_alpha = 0.0
        self._repaint_rows()

    def _update_stats(self) -> None:
        scope, word = self.mode_scope()
        total = len(scope)
        done = len({token for _row, token in scope if token in self._welded})
        if self._mode == "machine":
            # 机贴自己一套数：只说「已贴」，不把已焊 / 库位 / 候选混进来
            text = f"已贴 {done}/{total} 组"
            parts = self.machine_parts()
            if parts:
                text += f" · {parts} 颗"
        else:
            located = sum(1 for row, _token in scope if row.slots)
            candidates = sum(
                1 for row, _token in scope if not row.slots and row.suggestions
            )
            text = f"已定位 {located}/{total} · 已焊 {done}"
            if candidates:
                text += f" · 候选 {candidates}"
            if self._machine_refs and self.width() >= 860:
                # 手贴只做自己那拨；提一句机贴拿走多少组，免得以为漏了
                text += f" · 机贴 {self.machine_groups()} 组"
        self.stats.setText(text)
        self._set_board_label(f"{self._board_title} · 已{word} {done}/{total}")

    # ---------------- 行底色 / 悬停 ----------------
    def _repaint_rows(self, *_args) -> None:
        self.table.viewport().update()

    def _blank_clicked(self) -> None:
        self._click_token = ""
        if self._expanded_shown >= 0:
            self._collapse_inline(animate=False)
        self._clear_hover()
        self.clearFocusRequested.emit()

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
            obj is self.table or obj is self.table.viewport()
        ):
            if self._handle_key(event):
                return True
        if obj is self.table:
            if kind in (QEvent.Type.KeyPress, QEvent.Type.Wheel):
                self._clear_hover()
            return super().eventFilter(obj, event)
        if obj is self.table.viewport():
            if kind in (QEvent.Type.Leave, QEvent.Type.Hide):
                self._maybe_hide_slotmap()
                return False
            if kind == QEvent.Type.Wheel:
                self._clear_hover()
                return False
            if kind == QEvent.Type.MouseButtonRelease:
                pos = event.position().toPoint()
                if not self.table.indexAt(pos).isValid():
                    self._blank_clicked()
                    return False
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event) -> None:
        if self._handle_key(event):
            return
        super().keyPressEvent(event)

    def _slotmap_shown(self) -> bool:
        return self._slotmap.isVisibleTo(self)

    def _cursor_pos(self) -> QPoint:
        return QCursor.pos()

    def _pointer_global(self) -> QPoint:
        """真实窗口和测试都走 _cursor_pos（测试可替换它来模拟光标）。"""
        return self._cursor_pos()

    def _pointer_over_slotmap(self) -> bool:
        if not self._slotmap.isVisibleTo(self):
            return False
        local = self._slotmap.mapFromGlobal(self._pointer_global())
        return self._slotmap.rect().contains(local)

    def _cancel_hide_hover(self) -> None:
        self._hover_hide_timer.stop()

    def _schedule_hide_hover(self) -> None:
        if self._pointer_over_slotmap():
            self._cancel_hide_hover()
            return
        self._hover_hide_timer.start(150)

    def _hide_hover_now(self) -> None:
        if self._pointer_over_slotmap():
            self._cancel_hide_hover()
            return
        self._clear_hover()

    def _maybe_hide_slotmap(self) -> None:
        """离开库位文字：不在浮层里就立即收起。"""
        if not self._slotmap.isVisibleTo(self):
            self._clear_hover()
            return
        if self._pointer_over_slotmap():
            self._cancel_hide_hover()
            return
        self._hide_hover_now()

    def _hide_slotmap(self) -> None:
        self._hover_hide_timer.stop()
        self._slotmap_target_rect = QRect()
        self._slotmap.hide()
        self._slotmap_slot = None

    def _clear_hover(self) -> None:
        self._hide_slotmap()

    def _on_scrolled(self, *_args) -> None:
        self._clear_hover()

    def resizeEvent(self, event) -> None:
        # 面板大小变了：库位图还开着就重新贴边定位，不越出面板
        if self._slotmap.isVisibleTo(self):
            self._slotmap.place(
                self, self._slotmap_target_rect, self._last_global
            )
        self._fit_head_labels()
        super().resizeEvent(event)

    def _fit_head_labels(self) -> None:
        """窄面板把按钮文字收成两三个字，别把已焊统计挤没。"""
        if not hasattr(self, "machine_btn"):
            return
        compact = self.width() < 700
        self.machine_btn.setText("机贴…" if compact else "机贴资料…")

    def _set_board_label(self, text: str) -> None:
        self.board_label.setText(text)
        self.board_label.setToolTip(text)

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

    @Slot(str, float)
    def boardRef(self, ref: str, ts: float) -> None:
        self.page.on_board_ref(ref, ts)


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

PICTURE_BACKDROP = "#1b2226"
PICTURE_TEXT = "#9aa4b2"


class BoardPictureView(QWidget):
    """右边放档案里的板图（静态），用在「这份板子没有可打开的立创 HTML」时。

    3D 是立创页面自己画的，页面不在就没有 3D；但右边也不能继续显示上一块
    板的 3D —— 那比空白更容易让人焊错。所以这里按比例铺满这块板自己的
    板图，底下一行小字说清楚它是静态图。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pix = QPixmap()
        self._hint = ""
        self.setObjectName("weldPicture")

    def has_picture(self) -> bool:
        return not self._pix.isNull()

    def set_data(self, data: bytes, hint: str) -> bool:
        pix = QPixmap()
        if not data or not pix.loadFromData(data):
            self._pix = QPixmap()
            self._hint = hint
            self.update()
            return False
        self._pix = pix
        self._hint = hint
        self.update()
        return True

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(PICTURE_BACKDROP))
        if self._pix.isNull():
            painter.setPen(QColor(PICTURE_TEXT))
            painter.drawText(
                self.rect().adjusted(40, 40, -40, -40),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                self._hint,
            )
            return
        area = self.rect().adjusted(16, 16, -16, -44)
        if area.width() <= 0 or area.height() <= 0:
            return
        scaled = self._pix.scaled(
            area.size(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        painter.drawPixmap(
            area.x() + (area.width() - scaled.width()) // 2,
            area.y() + (area.height() - scaled.height()) // 2,
            scaled,
        )
        painter.setPen(QColor(PICTURE_TEXT))
        painter.drawText(
            self.rect().adjusted(16, 0, -16, -12),
            Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignHCenter,
            self._hint,
        )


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
        # 已焊位号整组注入：只在集合变化时发一次 JS，82 组全焊也不会逐位号调用。
        self._welded_refs_sent: tuple[str, ...] = ()
        self._welded_inject_last: tuple[str, ...] = ()
        self._welded_inject_count = 0
        # 焊完时间：分组按它倒序；只在本页/状态文件里有记录时用，旧记录按 BOM 顺序。
        self._welded_at: dict[str, float] = {}
        # 待入库确认过的行：token → 料号；取消已焊时按这个记录加回数量
        self._pending_welds: dict[str, str] = {}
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
        # 板子库：读到 BOM 自动存一份；从档案载入时用档案名当标题
        self._archived_board_id = 0
        self._archiving = False
        self._archive_label = ""
        # 档案模式：右边不是这块板的立创页面（只有板图），2 秒轮询要停掉，
        # 否则它会拿上一块板的 HTML 把刚载入的清单冲回去
        self._archive_mode = False
        # 这份档案当初是从哪个 HTML 读出来的（板子标识 → 本机路径，只存本机）
        self._html_store = HtmlSourceStore(html_path(store.path))
        # 从板子库挑了一板、正在等页面读到 BOM 来核对是不是这块板
        # （比的是档案来源里的标识前缀，不是整张 BOM 的哈希：档案行过了
        # plain()，重算出来的哈希和页面上的本来就不同）
        self._expect_board_prefix = ""
        self._expect_board_id = 0
        # 这次开着的程序里试过、但里面装的是别的板的 HTML：别再反复打开它
        self._bad_html: dict[int, str] = {}
        self._picture_view: BoardPictureView | None = None
        # 只有制版文件的档案：按 Gerber 画光板 3D（没有器件，但板形是真的）
        self._fab_view: FabBoardView | None = None
        # 板框 + 元件坐标都有时用这个：一比一模型，能转、能点选
        self._model_view: Board3DView | None = None
        self._syncFromBoard = False
        self._pending_board_ref: str | None = None
        self._last_board_ref = ""
        self._last_board_ref_at = 0.0
        self._last_focus_js = ""
        self._last_focus_result = None
        # 上一次按层分色点亮的组 token；点别的组时要把旧颜色清掉
        self._side_focus_token = ""
        self._weld_confirm_pending = False
        self._board_ref_timer = QTimer(self)
        self._board_ref_timer.setSingleShot(True)
        self._board_ref_timer.setInterval(30)
        self._board_ref_timer.timeout.connect(self._apply_board_ref)
        self._status_at = 0.0
        self._state = WeldState(state_path(store.path), store=store)
        # 机贴资料按板子存本地（不进同步记录：手机端会重写焊接记录）
        self._machine_store = MachineStore(machine_path(store.path))
        self._machine: dict = {}
        self._machine_feeders: list = []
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
        self._loading_cols = False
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

        # 板图（焊接辅助存的档案才有）：一次板子只抓一张，抓到就挂到档案上
        self._img_timer = QTimer(self)
        self._img_timer.setSingleShot(True)
        self._img_timer.timeout.connect(self._grab_board_image)
        self._img_token = 0
        self._img_tries = 0
        self._img_done = False
        self._pending_image = b""
        self._img_candidate = b""
        self._img_kicks = 0

        self.panel = WeldPanel(store)
        self.panel.setMinimumWidth(PANEL_WIDTH_MIN)
        self.panel.library_btn.clicked.connect(self.open_board_library)
        self.panel.rowFocus.connect(self._focus_group)
        self.panel.pickToggled.connect(self.set_slot_pick)
        self.panel.activePicked.connect(self.set_active_slot)
        self.panel.markToggled.connect(self.set_weld_mark)
        self.panel.candidatePicked.connect(self.use_suggested_slot)
        self.panel.locateRequested.connect(self.locateRequested)
        self.panel.clearFocusRequested.connect(self._on_panel_blank)
        self.panel.inlineConfirm.connect(self._confirm_inline_action)
        self.panel.sidePreview.connect(self._preview_side_3d)
        self.panel.machineRequested.connect(self.open_machine_dialog)

        self.open_btn = QPushButton("打开 Gerber / HTML…")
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
        self.panel_btn.setToolTip(keys("收起 / 展开左侧焊接清单（Ctrl+Alt+W）"))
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

        # 自己画的那块 3D 的视角切换：顶面 / 立体 / 底面（立创页面那边不用它们）
        self.top_btn = QPushButton("顶面")
        self.top_btn.setToolTip("查看制版文件顶层的铜箔、阻焊、焊盘与丝印")
        self.top_btn.clicked.connect(lambda: self._model_side("top"))
        self.iso_btn = QPushButton("立体")
        self.iso_btn.setToolTip("斜视查看板子与厚度")
        self.iso_btn.clicked.connect(lambda: self._model_side("iso"))
        self.bottom_btn = QPushButton("底面")
        self.bottom_btn.setToolTip("查看制版文件底层的铜箔、阻焊、焊盘与丝印")
        self.bottom_btn.clicked.connect(lambda: self._model_side("bottom"))
        self._side_btns = (self.top_btn, self.iso_btn, self.bottom_btn)
        self.fab_ref = QLineEdit()
        self.fab_ref.setPlaceholderText("查位号")
        self.fab_ref.setMaximumWidth(92)
        self.fab_ref.setToolTip("输入完整位号并回车，在板上定位")
        self.fab_ref.returnPressed.connect(self._find_fab_ref)
        self.fab_ref.hide()
        for button in self._side_btns:
            button.setVisible(False)

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(self.open_btn)
        top.addWidget(self.online_btn)
        top.addWidget(self.file_label)
        top.addWidget(self.reload_btn)
        top.addWidget(self.next_btn)
        top.addWidget(self.panel_btn)
        top.addWidget(self.view_btn)
        for button in self._side_btns:
            top.addWidget(button)
        top.addWidget(self.fab_ref)
        top.addStretch(1)
        top.addWidget(self.status)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._make_empty())
        self._picture_view = BoardPictureView()
        self.stack.addWidget(self._picture_view)
        self._fab_view = FabBoardView()
        self.stack.addWidget(self._fab_view)
        # 一比一的实体 3D（有板框 + 元件坐标时用它，能转、能点选）
        self._model_view = Board3DView()
        self._model_view.picked.connect(self._pick_in_3d)
        self.stack.addWidget(self._model_view)
        self._fab_view.placementPicked.connect(self._pick_in_fab)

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

        button = QPushButton("打开 Gerber / HTML…")
        button.clicked.connect(self.open_file)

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
            # 板图这时候才有地方画，跟着排上抓图（BOM 可能比 3D 先读到）
            self._schedule_board_image()
            # 3D 引擎的模型 ID 要等页面把 files 解析出来；补一次绿色注入
            QTimer.singleShot(400, lambda: self._sync_welded_refs(force=True))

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
        self._img_timer.stop()
        # 关掉之后没跑完的抓图回调直接作废（不再碰已删除的控件）
        self._img_token += 1
        self._img_done = True
        super().closeEvent(event)

    def open_file(self) -> None:
        start = str(Path(self._path).parent) if self._path else str(Path.home())
        path, _ = QFileDialog.getOpenFileName(
            self,
            "打开 Gerber 制版包或立创焊接 HTML",
            start,
            "制版包或焊接 HTML (*.zip *.html *.htm);;Gerber 制版包 (*.zip);;立创焊接 HTML (*.html *.htm);;所有文件 (*)",
        )
        if path:
            self.open_path(path)

    def open_path(self, path: str) -> None:
        file = Path(path)
        if not file.is_file():
            QMessageBox.warning(self, "无法打开", f"文件不存在：\n{file}")
            return
        if file.suffix.lower() == ".zip":
            self._open_fab_path(file)
            return
        if file.suffix.lower() not in {".html", ".htm"}:
            QMessageBox.warning(
                self, "文件类型不对", "请选择 Gerber 制版包（.zip）或离线焊接 HTML。"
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
        self._show_side_buttons(False)
        self._timer.start()
        url = self._load_via_http(file)
        if url is None:
            QMessageBox.warning(self, "无法打开", "本地预览服务启动失败。")
            return
        self._load_page(url)

    def _open_fab_path(self, path: Path) -> None:
        try:
            fab = gerber.load_fab(path) if zipfile.is_zipfile(path) else None
        except (OSError, ValueError, RuntimeError, zipfile.BadZipFile):
            fab = None
        if fab is None or fab.width <= 0 or fab.height <= 0:
            QMessageBox.warning(self, "不能生成 PCB 3D", "没有读到有效的 Gerber 几何。请检查 ZIP 中是否有板框及制造层。")
            return
        self._gen += 1
        self._loaded_once = True
        self._path = ""
        self._reset_board_state()
        self._archive_mode = True
        self._img_done = True
        self._timer.stop()
        self._3d_timer.stop()
        self.reload_btn.setEnabled(False)
        self.panel.set_board_title(path.stem)
        self.panel.empty.setText("当前是 Gerber 光板，没有 BOM 清单。")
        placements = placement_marks(fab.positions, fab)
        self._show_fab(fab, path.stem, placements)
        self.file_label.setText(self.file_label.fontMetrics().elidedText(
            path.name, Qt.TextElideMode.ElideMiddle, self.file_label.maximumWidth() - 8
        ))
        self.file_label.setToolTip(str(path))
        self._set_status(f"本地 PCB 3D · {fab.summary()} · {len(placements)} 个位置框")

    def _load_page(self, url: QUrl) -> None:
        if self._using_web2:
            self._web.load_url(url.toString())
        else:
            self._web.load(url)

    def reload(self) -> None:
        if self._archive_mode:
            # 档案模式右边是板图，没有可重载的页面
            return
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
        self._welded_at.clear()
        self._pending_welds.clear()
        self._manual.clear()
        self._active.clear()
        self._active_explicit.clear()
        self._active_reported.clear()
        self._native_ready = False
        self._restore_scheduled = False
        self._load_note = ""
        self._board_key = ""
        self._archived_board_id = 0
        self._archive_label = ""
        self._archive_mode = False
        self._expect_board_prefix = ""
        self._expect_board_id = 0
        self._scraping = False
        self._scrape_token += 1
        self._degraded = False
        self._saw_3d = False
        self._fit_bad = 0
        self._picked_t = 0.0
        self._active.clear()
        self._active_explicit.clear()
        self._active_reported.clear()
        self._welded_refs_sent = ()
        self._welded_inject_last = ()
        # 换板后旧的分层高亮 ID 属于上一块板，记得别再往回清
        self._side_focus_token = ""
        self._img_timer.stop()
        self._img_token += 1
        self._img_tries = 0
        self._img_done = False
        self._pending_image = b""
        self._img_candidate = b""
        self._img_kicks = 0
        self.view_btn.setEnabled(False)
        self.panel.reset_smd_confirmation()
        self._machine = {}
        self.panel.set_machine(set(), "")
        if self.panel.mode() == "machine":
            self.panel.set_mode("recommend")
        self.panel.set_data([], {}, set())
        self._sync_welded_refs(force=True)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._sizes_applied:
            QTimer.singleShot(0, self._apply_panel_sizes)
        # 页面藏起来的时候画布是停画的，重新露脸后接着补板图
        QTimer.singleShot(0, self._resume_board_image)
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
                js_apis={
                    "rowFocus": self._bridge.rowFocus,
                    "boardRef": self._bridge.boardRef,
                },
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
        if self._archive_mode:
            return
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
        if self._archive_mode:
            return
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
        if self._archive_mode:
            # 右边是档案板图、不是这块板的立创页面：继续轮询只会把刚载入的
            # BOM 用上一块板的页面内容盖回去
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
        # 反向联动改由页面点击事件通过 boardRef 主动回传；
        # 这里的 picked 只保留给旧版页面/调试，不再驱动清单。

        rows = rows_from_scraped(data.get("tables") or [])
        if not rows and isinstance(data.get("pcbdata"), dict):
            rows = rows_from_pcbdata(data["pcbdata"])
        if rows:
            # 一行里正反面都有位号的贴片行，按面拆开：点亮、已焊、扣料各认各的面
            rows = split_faces(rows)
        if not rows:
            if not self._rows:
                self.status.setText(
                    "没有读到 BOM 行；确认这是「焊接辅助工具 → 导出 → 离线 Html」的文件。"
                )
            return
        self._rows = rows
        self._match_rows()
        self._ensure_board()
        if self._expect_board_id:
            expect = self._expect_board_prefix
            self._expect_board_prefix = ""
            board_id = self._expect_board_id
            self._expect_board_id = 0
            board = self.store.bom_board(board_id) if board_id else None
            if not self._board_key.startswith(expect) and board is not None:
                # 打开的 HTML 里装的是别的板（同名文件被换过 / 猜错了）：
                # 不能把左边清单留在别的板上，退回这份档案的板图
                self._bad_html[board.id] = self._path
                self._show_archive_picture(
                    board,
                    rows_from_dicts(self.store.bom_board_items(board.id)),
                    why="打开的 HTML 里装的是另一块板",
                )
                return
            if board is not None:
                # 核对上了：这就是从板子库挑的那块板
                self._remember_html_source()
                self._load_note = (
                    f"已从板子库载入「{board.name}」· {board.created_at}"
                )
        self._refresh_panel()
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
            if self.panel.mode() in ("recommend", "machine"):
                return  # 推荐组高亮常亮，点空白不取消
            self.panel.collapse_inline(animate=True)
            self.panel._click_token = ""
            self._clear_page_focus()
            return
        # 手贴 / 机贴也跟 3D 点选：卡片切到这一组，同类整组在 3D 里点亮
        self._focus_ref_from_3d(ref)

    def _clear_page_focus(self) -> None:
        """搜索模式点空白：只清立创页面高亮，不碰推荐组。"""
        if self._web is not None:
            self._run_js(CLEAR_PANEL_FOCUS_JS)
        # 点空白也要把按层分色点亮的那一层颜色收回去
        if self._side_focus_token:
            self._side_focus_token = ""
            self._clear_side_highlight()

    def _on_panel_blank(self) -> None:
        if self.panel.mode() == "search":
            self._clear_page_focus()
        if self._fab_view is not None:
            self._fab_view.highlight(())

    def _focus_ref_from_3d(self, ref: str) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            result = self._locate_from_3d(ref)
        finally:
            self._syncing = False
        self._report_pick(ref, result)

    def _face_groups(self) -> list[tuple[str, list[WeldRow]]]:
        """拆成两面的跨面行：[(拼回整行时的 token, [各面的行…]), …]。

        `split_faces` 把「一行里正反面都有位号」拆成两面两行；算板子标识、
        认旧记录（旧记录里是整行一个 token）时，要能拼回原来那一行。
        """
        groups: dict[str, list[WeldRow]] = {}
        for row in self._rows:
            if not row.parent_key:
                continue
            groups.setdefault(row.parent_key, []).append(row)
        out: list[tuple[str, list[WeldRow]]] = []
        for rows in groups.values():
            sample = rows[0]
            top: list[str] = []
            bottom: list[str] = []
            for row in rows:
                if row.face == SIDE_BOTTOM:
                    bottom.extend(row.bottom_refs)
                else:
                    top.extend(row.top_refs)
            if not top and not bottom:
                top, bottom = list(sample.top_refs), list(sample.bottom_refs)
            token = "|".join(
                (
                    ",".join(top + bottom),
                    sample.value,
                    sample.model,
                    sample.footprint,
                )
            )
            out.append((token, rows))
        return out

    def _board_tokens(self) -> list[str]:
        """算板子标识用的行 token。

        跨正反面的行（C10+C8、R7+R62…）现在拆成两面两行；如果把两面的 token
        直接拿去算标识，同一块板就会算出跟以前不同的哈希，存好的进度、已焊、
        扣料记录全都对不上。这里把同一份拆开的行拼回原来那一行再算，老记录
        照样认得回来。
        """
        groups = self._face_groups()
        tokens = [
            self._row_token(row) for row in self._rows if not row.parent_key
        ]
        tokens.extend(token for token, _rows in groups)
        return tokens


    def _match_rows(self) -> None:
        if not self._index_loaded:
            self._index = InventoryIndex.from_store(self.store)
            self._enrich_index_slots()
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
            # 同值同封装也可能耐压/精度不达标，或者参数更好：
            # 前者必须降级成候选，后者作为绿色替代料，不能直接当成匹配库位。
            row.slots, moved = self._split_exact_matches(row, slots)
            row.match_note = note
            row.suggestions = list(moved)
            if not row.slots:
                row.suggestions.extend(self._index.suggest(row))
            extras = self._green_alternatives(row)
            if extras:
                row.suggestions.extend(extras)
            # 去重：同一库位可能同时出现在精确匹配和候选里
            seen: set[tuple[int, int, int]] = set()
            deduped: list[tuple[StockSlot, float, str]] = []
            for slot, score, why in row.suggestions:
                key = (slot.box_id, slot.row, slot.col)
                if key in seen:
                    continue
                seen.add(key)
                deduped.append((slot, score, why))
            row.suggestions = deduped
            if row.suggestions:
                row.match_note = f"候选 {len(row.suggestions)} 个（点一下确认）"
        self._resolve_active()

    def _enrich_slot(self, slot: StockSlot) -> StockSlot:
        """把 parts 表里由 jlc.py 拉到的参数并进 Slot；Slot 是 frozen，用 replace。"""
        info = self.store.part(slot.pn) or {}
        voltage = str(info.get("voltage") or "").strip()
        tolerance = str(info.get("tolerance") or "").strip()
        spec = str(info.get("spec") or "").strip()
        name = str(info.get("name") or "").strip()
        note = slot.note.strip()
        if tolerance and tolerance not in note:
            note = f"{tolerance} {note}".strip()
        return replace(
            slot,
            voltage=slot.voltage or voltage,
            spec=slot.spec or spec,
            name=slot.name or name,
            note=note,
        )

    def _enrich_index_slots(self) -> None:
        for entry in self._index.entries:
            entry.slots = [self._enrich_slot(slot) for slot in entry.slots]

    def _split_exact_matches(
        self, row: WeldRow, slots: list[StockSlot]
    ) -> tuple[list[StockSlot], list[tuple[StockSlot, float, str]]]:
        """把精确匹配按电气参数分档；绿/红进候选，缺参数的保留为普通匹配。"""
        if not slots:
            return [], []
        need = _need_fields(row)
        # 没有耐压/精度要求时，同值同封装就是普通匹配，不要因为封装写法
        # （R0603/0603）被 check_candidate 判绿而挪进替代料。
        if not (need.get("voltage") or need.get("tolerance")):
            return list(slots), []
        kept: list[StockSlot] = []
        moved: list[tuple[StockSlot, float, str]] = []
        for slot in slots:
            result = check_candidate(need, _slot_fields(slot))
            if result.level == GREEN:
                moved.append((slot, 0.90, "\uff1b".join(result.reasons)))
            elif result.level == RED:
                moved.append((slot, 0.45, "\uff1b".join(result.reasons)))
            else:
                kept.append(slot)
        return kept, moved

    def _green_alternatives(
        self, row: WeldRow
    ) -> list[tuple[StockSlot, float, str]]:
        """没匹配上的行：在库存里找参数满足或优于需求的绿色替代料。

        只做一次粗扫，最多补 12 条；判定全部交给 electrical_check。
        """
        if row.slots or not self._rows:
            return []
        need = _need_fields(row)
        existing = {
            (slot.box_id, slot.row, slot.col)
            for slot, _score, _why in row.suggestions
        }
        found: list[tuple[StockSlot, float, str]] = []
        for entry in self._index.entries:
            for slot in entry.slots:
                key = (slot.box_id, slot.row, slot.col)
                if key in existing:
                    continue
                if slot.qty is not None and slot.qty <= 0:
                    continue
                result = check_candidate(need, _slot_fields(slot))
                if result.level != GREEN:
                    continue
                existing.add(key)
                found.append((slot, 0.55, "；".join(result.reasons)))
                if len(found) >= 12:
                    return found
        return found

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
        if self._archive_label:
            return self._archive_label
        if not self._path:
            return "焊接面板"
        stem = Path(self._path).stem
        stem = re.sub(r"^(InteractiveBOM|iBOM)[_-]?", "", stem, flags=re.I)
        stem = re.sub(r"[_-]20\d{2}[-_]?\d{2}[-_]?\d{2}$", "", stem)
        return stem or "焊接面板"

    def _refresh_panel(self) -> None:
        items = [(row, self._row_token(row)) for row in self._rows]
        pending: dict[str, list[dict]] = {}
        for row in self._rows:
            matches = self._pending_matches(row)
            if matches:
                pending[self._row_token(row)] = matches
        self.panel.set_data(
            items,
            self._solder_state,
            self._welded,
            self._active,
            self._active_explicit,
            board_title=self._board_label(),
            pending_by_token=pending,
            welded_at=self._welded_at,
            machine_refs=list(self._machine.get("refs") or ()),
            machine_source=self._machine.get("file", ""),
        )
        self._sync_welded_refs()

    def _preview_side_3d(self, payload) -> None:
        """悬停顶面/底面/直插分类时在 3D 里高亮这一类的位号。

        payload 是 `{"top": (位号…), "bottom": (位号…)}`：顶层染蓝、底层染橙。
        兼容老写法：直接给一串位号时两层都查一遍。
        """
        # 悬停预览接管了 3D 的临时高亮，之前按组点亮的分色要作废
        self._side_focus_token = ""
        if isinstance(payload, dict):
            top = tuple(payload.get("top") or ())
            bottom = tuple(payload.get("bottom") or ())
            side = str(payload.get("side") or "")
            if not top and not bottom:
                self._clear_side_highlight()
                return
            self._run_js(apply_side_js(top, bottom, side))
            return
        refs = tuple(payload or ())
        if not refs:
            self._clear_side_highlight()
            return
        self._run_js(side_preview_js_refs(refs))

    def _clear_side_highlight(self) -> None:
        """清掉 3D 里的分层高亮（空 payload 就是清）。"""
        self._run_js(apply_side_js((), ()))

    def _welded_refs(self) -> tuple[str, ...]:
        """当前所有已处理组展开后的位号集合（去重排序，一次注入整组）。

        板面绿色是这块板自己的状态（机贴贴过、手焊焊过都算处理完），两种模式
        共用一份；面板上的「已贴 / 已焊」数字才各算各的。
        """
        refs: set[str] = set()
        for row in self._rows:
            if self._row_token(row) not in self._welded:
                continue
            for ref in row.refs:
                text = (ref or "").strip()
                if text:
                    refs.add(text)
        return tuple(sorted(refs))

    def _sync_welded_refs(self, force: bool = False) -> None:
        """同步已完成位号到 3D；立创页和本地 Gerber 预览共用同一状态。"""
        refs = self._welded_refs()
        if self._fab_view is not None and self.stack.currentWidget() is self._fab_view:
            self._fab_view.set_welded(refs)
        if not force and refs == self._welded_refs_sent:
            return
        if self._web is None:
            return
        if not hasattr(self._web, "page") and not hasattr(self._web, "evaluate_js"):
            return
        self._run_js(welded_refs_js(refs))
        self._welded_refs_sent = refs
        self._welded_inject_last = refs
        self._welded_inject_count += 1

    def _pending_matches(self, row: WeldRow) -> list[dict]:
        """待入库里和这一行值/型号、封装、耐压、精度都对得上的料。"""
        pending_pns = self.store.pending_parts()
        if not pending_pns:
            return []
        qtys = self.store.pending_qtys()
        result: list[dict] = []
        row_voltage = voltage_text(row.value, row.model)
        row_tolerance = tolerance_text(row.value, row.model)
        row_passive = parse_passive_text(row.value) or parse_passive_text(row.model)
        row_tokens = {
            token
            for token in (
                norm_token(row.value),
                norm_token(row.model),
            )
            if token
        }
        for pn in sorted(pending_pns):
            base, spec = split_spec(pn)
            if (
                spec
                and not (parse_passive_text(base) or passive_from_pn(base))
                and not pkg_key(spec)
            ):
                base, spec = pn, ""
            info = self.store.part(base) or {}
            name = str(info.get("name") or "").strip()
            pending_voltage = voltage_text(
                info.get("voltage"), info.get("spec"), pn
            )
            pending_tolerance = (
                str(info.get("tolerance") or "").strip()
                or tolerance_text(info.get("spec"), pn)
            )
            if row_voltage and pending_voltage and row_voltage != pending_voltage:
                continue
            if (
                row_tolerance
                and pending_tolerance
                and norm_token(row_tolerance) != norm_token(pending_tolerance)
            ):
                continue
            package = package_of(
                spec or str(info.get("spec") or "")
            )
            if row.footprint and package:
                if pkg_key(row.footprint) != pkg_key(package):
                    continue
            pending_passive = parse_passive_text(base) or passive_from_pn(base)
            value_ok = False
            if row_passive and pending_passive:
                value_ok = (
                    row_passive[0] == pending_passive[0]
                    and abs(row_passive[1] - pending_passive[1])
                    <= max(abs(row_passive[1]) * 5e-4, 1e-15)
                )
            if not value_ok:
                candidates = {
                    token
                    for token in (
                        norm_token(base),
                        norm_token(name),
                        norm_token(pn),
                    )
                    if token
                }
                value_ok = any(
                    token in other or other in token
                    for token in candidates
                    for other in row_tokens
                )
            if not value_ok:
                continue
            result.append(
                {
                    "pn": pn,
                    "value": base or name or pn,
                    "voltage": pending_voltage
                    or str(info.get("voltage") or "").strip(),
                    "spec": package or spec,
                    "tolerance": pending_tolerance,
                    "qty": qtys.get(pn),
                    "batch": self.store.pending_batch_name_for_pn(pn),
                }
            )
        return result

    def _confirm_inline_action(
        self, token: str, action: str, payload: object
    ) -> None:
        if action in ("slot", "alt", "pending"):
            if self._weld_confirm_pending:
                return
            self._weld_confirm_pending = True
            if not self.panel.row_stays_after_weld(token):
                self.panel.fade_row(token)
            QTimer.singleShot(
                120,
                partial(self._confirm_inline_apply, token, action, payload),
            )
            return
        self._confirm_inline_apply(token, action, payload)

    def _confirm_inline_apply(
        self, token: str, action: str, payload: object
    ) -> None:
        self._weld_confirm_pending = False
        row_obj = next(
            (item for item in self._rows if self._row_token(item) == token),
            None,
        )
        if row_obj is None:
            return
        need = float(row_obj.usage)
        if action == "restore":
            restored = 0.0
            for key in [key for key in self._solder_state if key[0] == token]:
                restored += self._restore_soldered(key)
            pending_pn = self._pending_welds.pop(token, "")
            if pending_pn and need > 0:
                self.store.adjust_pending(
                    pending_pn, need, action="焊接恢复"
                )
                restored += need
            self._welded.discard(token)
            self._welded_at.pop(token, None)
            self.stockChanged.emit()
            self._save_board()
            self._refresh_panel()
            self._apply_row_native(row_obj, False)
            self.panel.collapse_inline(animate=True)
            self._set_status(
                f"已取消焊接并恢复库存 {fmt_qty(restored)}"
                if restored
                else "已取消这一行的已焊标记"
            )
            return

        if action in ("slot", "alt") and isinstance(payload, tuple) and len(payload) == 3:
            box_id, r, c = (int(payload[0]), int(payload[1]), int(payload[2]))
            if action == "alt":
                slot = next(
                    (
                        item
                        for item, _score, _why in row_obj.suggestions
                        if (item.box_id, item.row, item.col) == (box_id, r, c)
                    ),
                    None,
                )
                if slot is None:
                    return
                self._manual[token] = slot
                row_obj.slots = [slot]
                row_obj.suggestions = []
                self._active[token] = (box_id, r, c)
                self._active_explicit.add(token)
            self.set_slot_pick(token, box_id, r, c, True, need)
            if token not in self._welded:
                return
            self._welded_at.setdefault(token, time.monotonic())
            self.panel.collapse_inline(animate=True)
            if self.panel.mode() in ("recommend", "machine"):
                self.panel._update_recommend(force_next=True, last_token=token)
            return

        if action == "pending" and isinstance(payload, str) and payload:
            self.store.adjust_pending(payload, -need, action="焊接扣减待入库")
            self._pending_welds[token] = payload
            self._welded.add(token)
            self._welded_at.setdefault(token, time.monotonic())
            self.stockChanged.emit()
            self._save_board()
            self._refresh_panel()
            self._apply_row_native(row_obj, True)
            self.panel.collapse_inline(animate=True)
            if self.panel.mode() in ("recommend", "machine"):
                self.panel._update_recommend(force_next=True, last_token=token)
            self._set_status(f"已从待入库 {payload} 扣 {fmt_qty(need)}")

    # ---------------- 板子勾选状态（落盘） ----------------
    def _ensure_board(self, key: str | None = "") -> None:
        """第一次读到 BOM 时定下板子标识，并把这块板上次的勾选装回来。

        ``key`` 是已知的板子标识（从板子库载入时，记录或来源里记着它）：
        按档案行重算出来的哈希和页面上的对不上（档案行过了 ``plain()``），
        进度是按页面上那个标识存的，所以能从档案认回来就用认回来的。
        传 ``None`` 表示「先别定」：页面正停在这块板的 Html 上，等它读到
        BOM 自己算出来的才是真的。
        """
        if key is None:
            return
        if self._board_key or not self._rows:
            return
        self._board_key = key or board_key(self._board_tokens())
        self.next_btn.setEnabled(True)
        if self._expect_board_id:
            # 档案可能只有绑定的 Html：页面首次读到位号不能另建一块板。
            self._archived_board_id = self._expect_board_id
        else:
            self._archive_current_board()
            self._remember_html_source()
        self._flush_pending_image()
        # 这块板的档案里已经有板图（上次就抓到了 / 从板子库载入的），别重复抓
        if self._board_picture_saved():
            self._img_done = True
        self._schedule_board_image()
        record = self._state.record(self._board_key)
        restored, skipped, welded = self._restore_board(record)
        for token, pn in (record.get("pending_welds") or {}).items():
            if token in self._welded and isinstance(pn, str) and pn:
                self._pending_welds[token] = pn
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
        self._restore_machine()

    # ---------------- 机贴资料（贴片机坐标文件） ----------------
    def _restore_machine(self) -> None:
        """换到一块板：把这块板上次导入的机贴资料装回面板。

        本地记录没有、但板子档案里带着坐标文件（板子库里传的 / 从云上补下来的）
        时，顺手按它建一份：换台电脑不用再导一次。
        """
        record = self._machine_store.get(self._board_key) if self._board_key else None
        if record is None:
            record = self._machine_from_board_file()
        self._machine = record or {}
        refs = list((record or {}).get("refs") or [])
        self._machine_feeders = [
            feeder
            for raw in (record or {}).get("feeders") or []
            if (feeder := SmtezFeeder.from_record(raw)) is not None
        ]
        self.panel.set_machine(refs, (record or {}).get("file", ""))
        self.panel.set_machine_feeders(self._machine_feeders)
        if refs:
            self.panel.set_mode("machine")
        elif self.panel.mode() == "machine":
            # 新板没有机贴资料：别停在一个空模式里，回到手贴
            self.panel.set_mode("recommend")

    def _machine_from_board_file(self) -> dict | None:
        """按档案里的坐标文件（CPL）建机贴记录；没有就 None。"""
        board_id = self._archived_board_id
        if not board_id or not self._board_key:
            return None
        board = self.store.bom_board(board_id)
        if board is None or not board.file(board_files.CPL):
            return None
        path = board_files.cpl_of(self.store, board)
        if path is None:
            return None
        try:
            data = parse_placements(read_text(path), path.name)
        except Exception:  # noqa: BLE001 - 坐标文件读坏了不该挡住载入
            return None
        if not data.refs:
            return None
        record = self._machine_store.set(
            self._board_key,
            list(data.refs),
            path.name,
            datetime.now().isoformat(timespec="seconds"),
        )
        return record

    def open_machine_dialog(self) -> None:
        """机贴资料…：选坐标文件 / 粘贴，解析后用到当前板。"""
        if not self._board_key:
            self._set_status("先打开一块板：机贴资料按板子记，换板要重新导入。")
            return
        current = self._machine or self._machine_store.get(self._board_key) or {}
        board_refs = {ref for row in self._rows for ref in row.refs}
        dialog = MachineDialog(
            self,
            board_title=self._board_label(),
            board_refs=board_refs,
            current=current,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if dialog.cleared:
            self.clear_machine()
            return
        refs = dialog.refs()
        if refs:
            self.apply_machine(
                refs,
                dialog.source(),
                feeders=dialog.feeders(),
            )

    def apply_machine(
        self,
        refs,
        source: str = "",
        imported_at: str = "",
        feeders=(),
    ) -> None:
        """把解析好的机贴位号用到当前板：存本地、刷面板、切到机贴模式。"""
        if not self._board_key:
            return
        stamp = imported_at or datetime.now().isoformat(timespec="seconds")
        record = self._machine_store.set(
            self._board_key,
            refs,
            source,
            stamp,
            feeders=feeders,
        )
        if not record:
            self._set_status("这份资料里没有可用的位号，没有保存。")
            return
        self._machine = record
        self._machine_feeders = list(feeders or ())
        self.panel.set_machine(record["refs"], record.get("file", ""))
        self.panel.set_machine_feeders(self._machine_feeders)
        self.panel.set_mode("machine")
        self._refresh_panel()
        groups = self.panel.machine_groups()
        parts = self.panel.machine_parts()
        hand = self.panel.hand_groups()
        name = record.get("file") or "粘贴的坐标表"
        if not groups:
            self.panel.set_mode("recommend")
            self._set_status(
                f"已保存机贴资料：{name}，但没有整组位号对上这块板；"
                "确认一下是不是这块板的坐标文件。"
            )
            return
        self._set_status(
            f"已应用机贴资料：{name} · 机贴 {groups} 组 / {parts} 颗 · 手贴 {hand} 组"
        )

    def clear_machine(self) -> None:
        """清除当前板的机贴资料：全部回到手贴推荐。"""
        if not self._board_key:
            return
        self._machine_store.clear(self._board_key)
        self._machine = {}
        self._machine_feeders = []
        self.panel.set_machine(set(), "")
        self.panel.set_machine_feeders([])
        if self.panel.mode() == "machine":
            self.panel.set_mode("recommend")
        self._refresh_panel()
        self._set_status("已清除这块板的机贴资料，全部按手贴推荐。")

    # ---------------- 板子库（焊接 / BOM 共用） ----------------
    def _board_source(self) -> str:
        return f"焊接辅助 · {self._board_key[:10]}" if self._board_key else "焊接辅助"

    def _remember_html_source(self) -> None:
        """记下这块板是从哪个 HTML 读出来的（顺带记档案 uid，云存档要用）。

        档案里只有 BOM 行和一张板图，没有 3D 模型；下次从板子库挑这份档案时，
        靠这条记录把当初的立创 HTML 重新打开，右边 3D 才会换成这块板。
        """
        if self._archive_mode or not self._board_key or not self._path:
            return
        if not self._html_store.set(self._board_key, self._path, self._board_uid(), automatic=True):
            return
        # 这块板确实能从这份 HTML 读出来：以前「对不上」的记录可以作废了
        if self._archived_board_id:
            self._bad_html.pop(self._archived_board_id, None)

    def _board_uid(self) -> str:
        """当前这块板的跨设备 uid（还没存档案时为空）。"""
        board_id = self._archived_board_id
        if board_id:
            board = self.store.bom_board(board_id)
            return str(getattr(board, "uid", "") or "") if board else ""
        source = self._board_source()
        for board in self.store.bom_boards(kind="weld"):
            if board.source == source:
                return str(board.uid or "")
        return ""

    def _archive_current_board(self) -> int:
        """读到一块新板就自动存一份档案；同一块板（标识相同）不重复存。"""
        if self._archiving or not self._rows:
            return 0
        source = self._board_source()
        try:
            for board in self.store.bom_boards(kind="weld"):
                if board.source == source:
                    self._archived_board_id = board.id
                    # 档案里的名字是用户认得的那个：重新打开 HTML 后别让标题
                    # 退回成文件名（板子库里挑的、起过名的都靠它）
                    if not self._archive_label:
                        self._archive_label = board.name
                    return board.id
            name = self._archive_label or self._board_label() or "焊接面板"
            items = []
            for row in self._rows:
                item = row_to_dict(row)
                item["parent"] = name
                items.append(item)
            board_id = self.store.add_bom_board(
                name, items, root=name, source=source, kind="weld"
            )
        except Exception:  # noqa: BLE001 - 存档案失败不该影响焊接
            return 0
        self._archived_board_id = board_id
        return board_id

    # ---------------- 板图（3D 画布截图） ----------------
    def _schedule_board_image(self) -> None:
        """等 3D 画布画出来再抓板图；同一块板抓成功一次就不再抓。"""
        if self._img_done or self._img_tries >= IMAGE_TRIES:
            return
        if self._web is None or not self._board_key:
            return
        if self._img_timer.isActive():
            return
        if not self.isVisible():
            # 页面没露脸时 WebView2 是停画的，这时候抓只会抓到空白帧，
            # 白白把 30 次预算烧掉；先攒着，等页面显出来再接着抓
            return
        self._img_timer.start(IMAGE_DELAY_MS)

    def _resume_board_image(self) -> None:
        """页面重新显示：画布又画了，把没抓到的板图接着抓（重试预算重置）。"""
        if self._img_done or not self._board_key or self._web is None:
            return
        if self._img_timer.isActive():
            return
        self._img_tries = 0
        self._img_candidate = b""
        self._img_kicks = 0
        # 页面藏起来的时候 WebGL 画布是停画的，回来时先催它重画一帧，
        # 不然抓到的还是藏起来之前那张（或者一片空白）
        self._apply_3d_only()
        self._run_js(RESIZE_JS)
        self._check_fit()
        self._schedule_board_image()

    def _board_picture_saved(self) -> bool:
        """这块板的档案是不是已经有板图了。"""
        if not self._archived_board_id:
            return False
        try:
            board = self.store.bom_board(self._archived_board_id)
        except Exception:  # noqa: BLE001 - 查不到就当没有
            return False
        return board is not None and board.has_image

    def _kick_canvas(self) -> None:
        """抓到的帧空白 / 只有巴掌大的小板子：让立创把相机按真实画布重新铺满。

        页面在「藏起来」的时候初始化，立创的 3D 相机会按一个很小的视口算，
        露脸后画布长大了，板子却还是缩在中间一小块（normalize 会判成废帧）。
        点它自己的「适应全部(K)」是唯一不改它内部状态又能把相机摆正的办法。
        """
        if self._img_kicks >= IMAGE_KICKS or self._web is None:
            return
        self._img_kicks += 1
        self._kick_board_view()

    def _kick_board_view(self) -> None:
        self._run_js(FIT_ALL_JS)

    def _grab_board_image(self) -> None:
        if self._img_done or self._img_tries >= IMAGE_TRIES or self._web is None:
            return
        if self.isHidden():
            # 切到别的标签页 / 窗口收起时 WebView2 是停画的：这时候抓到的
            # 是同一帧旧图，两帧比对会误判成「画完了」，还会白烧重试次数。
            # 等页面重新露脸后由 _resume_board_image 接着抓。
            return
        self._img_tries += 1
        token = self._img_token
        self._run_js(BOARD_IMAGE_JS, lambda result: self._on_board_image(token, result))
        # 页面忙的时候回调可能一直不来，别让板图就这么丢了
        QTimer.singleShot(IMAGE_LOST_MS, lambda: self._retry_board_image(token))

    def _retry_board_image(self, token: int) -> None:
        if token != self._img_token or self._img_done:
            return
        self._schedule_board_image()

    def _on_board_image(self, token: int, result) -> None:
        if token != self._img_token or self._img_done:
            return
        info = None
        if isinstance(result, str):
            try:
                info = json.loads(result)
            except (TypeError, ValueError):
                info = None
        elif isinstance(result, dict):
            info = result
        if not isinstance(info, dict) or not info.get("ok"):
            self._schedule_board_image()
            return
        raw = str(info.get("url") or "")
        blob = from_data_url(raw)
        data = normalize(blob)
        if not data:
            # 画布还是空白（3D 没画完），过一会再抓
            self._img_candidate = b""
            # 有画面、但板子小得反常：说明相机是按小视口摆的位，叫它重新铺满
            if stale(blob):
                self._kick_canvas()
            self._schedule_board_image()
            return
        previous = self._img_candidate
        self._img_candidate = data
        # 连抓两帧一样才算画完：3D 还在铺模型时抓到的板子会缺件、缺一半
        same = bool(previous) and abs(len(previous) - len(data)) <= max(
            128, len(previous) // 20
        )
        if not same and self._img_tries < IMAGE_TRIES:
            self._schedule_board_image()
            return
        self._img_done = True
        self._img_timer.stop()
        self._store_board_image(data)

    def _store_board_image(self, data: bytes) -> None:
        """板图挂到这块板的档案上；档案还没建就先攒着，等 _ensure_board 建好再挂。"""
        self._pending_image = data
        self._flush_pending_image()

    def _flush_pending_image(self) -> None:
        data = self._pending_image
        if not data or not self._archived_board_id:
            return
        board = self.store.bom_board(self._archived_board_id)
        # 只给这块 HTML 自己刚存的档案配图，别把库里别的板的图盖掉
        if board is None or board.source != self._board_source():
            return
        if board.has_image:
            self._pending_image = b""
            return
        try:
            self.store.set_bom_board_image(board.id, data)
        except Exception:  # noqa: BLE001 - 板图存不上不该影响焊接
            return
        self._pending_image = b""

    def open_board_library(self) -> None:
        from .bom_library import BomLibraryDialog

        dlg = BomLibraryDialog(
            self.store,
            current_id=self._archived_board_id,
            parent=self,
            title="板子库",
        )
        if dlg.exec() != BomLibraryDialog.Accepted or not dlg.chosen:
            return
        self.load_board(dlg.chosen)

    def load_board(self, board_id: int) -> bool:
        """从板子库读一块板，并让右边换成这块板。

        右边优先开这块板的立创离线 HTML（真 3D）；没有 HTML 但有制版文件
        （Gerber 包）就画光板 3D；两样都没有才退到档案里的板图 —— 总之不能
        继续留着上一块板的 3D，那比空白更容易让人焊错。

        找 HTML 不能拿档案行重算板子标识：档案行是过了 ``plain()`` 的
        （``10kΩ详情`` → ``10kΩ``），页面抓下来的行还带着「详情」，同一个
        板算出来的标识对不上。档案的来源里记着标识前缀（``焊接辅助 ·
        c7acca52ad``），按它 + 档案 uid 找才准。板子库里上传的 Html 记在
        同一个来源表里，所以这里一并认得。
        """
        board = self.store.bom_board(board_id)
        if board is None:
            return False
        items = self.store.bom_board_items(board_id)
        found = self._source_html(board)
        fab = self._board_fab(board) if not found else None
        probe_sides: dict[str, set[str]] = {}
        if fab is not None:
            for position in fab.positions:
                ref = str(position.ref or "").strip().upper()
                side = str(position.side or "").strip().lower()
                if ref and side in ("top", "bottom"):
                    probe_sides.setdefault(ref, set()).add(side)
        face_by_ref = {
            ref: next(iter(sides))
            for ref, sides in probe_sides.items()
            if len(sides) == 1
        }
        rows = split_faces(rows_from_dicts(items, face_by_ref=face_by_ref))
        prefix = self._source_key_prefix(board)
        key = found[0] if found else self._known_key(prefix)
        if not found and fab is not None:
            why = "未绑定 HTML，使用本地制版文件" if rows else "档案没有位号，显示 Gerber 光板"
            self._show_archive_picture(board, rows, why=why, key=key)
            return True
        if not rows and not found:
            QMessageBox.information(
                self,
                "这份档案在位号上没有记录",
                "备料存的档案只有父件/子件/用量，没有位号，\n"
                "在焊接页没法按位号点；去「备料」页载入它做齐套分析就行。",
            )
            return False
        html = found[1] if found else self._guess_html(board)
        if html is None:
            # 档案没记着 Html：按「位号 + 板形」去找同一块板的那份导出
            # （文件名是立创起的，按名字永远找不到）
            html = self._matched_html(board)
        if html is not None and self._bad_html.get(board.id) == str(html):
            # 这份 HTML 里装的是别的板：已经证明对不上，别再打开一次
            html = None
        if html is not None:
            # 页面上算出来的标识是认回这块板的凭据；没记过就只按名字猜，
            # 猜的那份不做核对（老档案只有名字可用，宁可给 3D 也不留空白）
            expect = prefix or (key[:10] if key else "")
            if self._web is not None and self._path and Path(self._path) == html:
                # 右边本来就是这块板的立创页面：不用重载，按档案把清单装回来。
                # 认不出标识时先别定，页面自己算出来的才是真的（勾选按它存）
                live = key or self._board_key
                self._apply_archive_rows(board, rows, key=live or None)
                if not live or not rows:
                    self._expect_board_prefix = expect
                    self._expect_board_id = board.id
                # 上一块板可能是「只有板图」的档案，右边还停在板图上
                self._use_web_pane(html)
                self._load_note = f"已从板子库载入「{board.name}」· {board.created_at}"
                self._set_status(self._load_note)
                return True
            self.open_path(str(html))
            if self._path and Path(self._path) == html:
                # 页面是异步读的：等它读到 BOM 时靠标识前缀认回这份档案
                # （不重复存）。要放在 open_path 之后再设，因为它会
                # _reset_board_state
                self._expect_board_prefix = expect
                self._expect_board_id = board.id
                self._load_note = f"已从板子库载入「{board.name}」· {board.created_at}"
                self._set_status(f"{self._load_note}，正在打开它的 3D…")
                return True
        self._show_archive_picture(board, rows, key=key)
        return True

    @staticmethod
    def _source_key_prefix(board) -> str:
        """档案来源里的板子标识前缀（``焊接辅助 · c7acca52ad`` → 那 10 位）。"""
        source = str(getattr(board, "source", "") or "")
        if "焊接辅助" not in source:
            return ""
        tail = source.rsplit("·", 1)[-1].strip().lower()
        return tail if len(tail) >= 8 else ""

    def _known_key(self, prefix: str) -> str:
        """按标识前缀在已有的焊接进度里找回完整标识（16 位）。

        老档案的来源里只记了前 10 位，而进度是按页面上算出来的完整标识存
        的。能对上就直接用它 —— 比按档案行重算一个页面根本不认的标识强。
        """
        text = str(prefix or "").strip().lower()
        if len(text) < 8:
            return ""
        try:
            keys = self.store.weld_records()
        except Exception:  # noqa: BLE001 - 读不到进度就当没有
            return ""
        for key in sorted(keys):
            if str(key).startswith(text):
                return str(key)
        return ""

    def _source_html(self, board) -> tuple[str, Path] | None:
        """这份档案当初读的那个 HTML：先按 uid，再按标识前缀。"""
        uid = str(getattr(board, "uid", "") or "")
        # 同步线程可能刚补下来一份：读之前先刷一遍记录
        self._html_store.reload()
        if uid:
            found = self._html_store.find_by_uid(uid)
            if found is not None:
                return found
        prefix = self._source_key_prefix(board)
        if prefix:
            return self._html_store.find(prefix, uid)
        return None

    def _html_deleted(self, board) -> bool:
        self._html_store.reload()
        return board.uid in self._html_store.deleted_uids()

    def _use_web_pane(self, html: Path) -> None:
        """右边换回这个 HTML 的立创页面（从「只有板图」的档案切回来）。"""
        web = self._web
        if web is None:
            return
        self.stack.setCurrentWidget(web)
        self._show_side_buttons(False)
        self.file_label.setText(
            self.file_label.fontMetrics().elidedText(
                html.name,
                Qt.TextElideMode.ElideMiddle,
                self.file_label.maximumWidth() - 8,
            )
        )
        self.file_label.setToolTip(str(html))
        self.reload_btn.setEnabled(True)
        self._timer.start()
        # 页面被板图挡住这段时间是停画的，露出来后补一次「只留 3D」和重算画布
        QTimer.singleShot(0, self._apply_3d_only)
        self._resize_web()

    def _guess_html(self, board) -> Path | None:
        """老档案没记着 HTML：按档案名去 exports 里找同名的那份。

        焊接档案的名字默认取的就是 HTML 文件名（``_board_label``），程序下载
        的离线 Html 也都落在 ``data/exports``，所以同名的多半就是它。只是猜
        的，读到的 BOM 万一是别的板，重新打开正确的那份 Html 就会改记过来。
        """
        name = str(board.name or "").strip()
        if not name or self._html_deleted(board):
            return None
        folders = [Path(self.store.path).parent / "exports"]
        if self._path:
            folders.append(Path(self._path).parent)
        for folder in folders:
            for suffix in (".html", ".htm"):
                file = folder / f"{name}{suffix}"
                if file.is_file():
                    return file
        return None

    def _apply_archive_rows(
        self, board, rows, *, archive_mode: bool = False, key: str | None = ""
    ) -> None:
        """把档案里的 BOM 行装进左边清单，档案名当标题（不动右边页面）。"""
        self._reset_board_state()
        self._archive_mode = archive_mode
        # 板子库载入的板用库里已有的图，不去抓当前页面的画布（那可能是别的板）
        self._img_timer.stop()
        self._img_done = True
        self._rows = rows
        self._archive_label = board.name
        self._archived_board_id = board.id
        self._archiving = True
        try:
            self._match_rows()
            self._ensure_board(key)
        finally:
            self._archiving = False
        self._refresh_panel()
        self.panel.set_board_title(board.name)

    def _show_archive_picture(
        self, board, rows, why: str = "", key: str = ""
    ) -> None:
        """右边换成这块板自己的 3D：真的一比一模型，而不是一张贴图。

        数据分两路凑：板框来自档案里的制版文件（Gerber 包），元件位置来自
        这块板的立创离线 Html（``html_model`` 读出来的真实坐标），没有 Html
        时退到坐标文件，两样都没有才是光板。渲染用 ``Board3DView``：能转视角、
        能点选，点中的那颗会在图上点亮 —— 清单里选中的一组也会同步点亮。
        """
        # 先作废还在路上的抓取回调，再换板子状态
        self._gen += 1
        self._apply_archive_rows(board, rows, archive_mode=True, key=key)
        # 右边还是上一块板的页面：2 秒轮询会拿它把清单冲回去，停掉
        self._timer.stop()
        self._3d_timer.stop()
        reason = why or "没有找到这块板的立创 HTML"
        fab = self._board_fab(board)
        if fab is not None and self._fab_view is not None:
            placements = self._placements_for_board(board, fab)
            caption = self._show_fab(fab, board.name, placements)
            if not rows:
                self.panel.empty.setText("当前是 Gerber 光板，没有 BOM 清单。")
            self._label_archive(board, caption)
            self._load_note = (
                f"已从板子库载入「{board.name}」· {board.created_at}；"
                f"{reason}，右边显示 Gerber 板面和 {len(placements)} 个元件位置框"
            )
            self._set_status(self._load_note)
            return
        loaded = self._board_scene(board)
        if loaded is not None and self._model_view is not None:
            # 标题只给档案名：尺寸、几颗元件、现在哪一面由 3D 自己拼（切面会变）
            self._model_view.set_scene(loaded.scene, board.name)
            # 这组位号等用户点清单里某一行时再点亮；一进来全点亮会糊成一片黄
            self._model_view.highlight(())
            self.stack.setCurrentWidget(self._model_view)
            self._show_side_buttons(True, "iso")
            self._load_note = (
                f"已从板子库载入「{board.name}」· {board.created_at}"
                f"；{reason}，右边是这块板的一比一 3D（{loaded.summary()}），"
                "顶栏「顶面 / 立体 / 底面」可以切视角"
            )
            self._label_archive(board, f"一比一 3D · {loaded.detail()}")
            self._set_status(self._load_note)
            return
        data = b""
        try:
            data = self.store.bom_board_image(board.id) or b""
        except Exception:  # noqa: BLE001 - 板图读不出来就当没有
            data = b""
        has_picture = False
        if self._picture_view is not None:
            hint = (
                f"{board.name} · 板子库里的板图\n"
                f"{reason}，3D 暂时出不来；"
                "点「打开立创焊接 HTML…」重新载入它的离线 Html 就能看到 3D，"
                "或者在板子库里给它传一份制版文件。"
                if data
                else f"这块板在板子库里没有板图，{reason}。\n"
                "点「打开立创焊接 HTML…」载入它的离线 Html，"
                "或者在板子库里给它传一份制版文件（Gerber 包），都能出 3D。"
            )
            has_picture = self._picture_view.set_data(data, hint)
            self.stack.setCurrentWidget(self._picture_view)
        self._show_side_buttons(False)
        # 顶栏别再挂着上一块板的 HTML 文件名，那会让人以为右边还是它
        self._label_archive(board, "板子库里的板图" if has_picture else "没有板图")
        self.reload_btn.setEnabled(False)
        self._load_note = (
            f"已从板子库载入「{board.name}」· {board.created_at}"
            + (
                f"；{reason}，右边只显示板图，点「打开立创焊接 HTML…」可重新载入 3D"
                if has_picture
                else f"；{reason}，也没有板图，点「打开立创焊接 HTML…」载入它的离线 Html"
            )
        )
        self._set_status(self._load_note)

    def _show_fab(self, fab, name, placements) -> str:
        caption = f"{name} · 本地 PCB 3D · 由制版文件生成 · {fab.summary()}"
        if placements:
            caption += f" · {len(placements)} 个位置框"
        bom: dict[str, set[str]] = {}
        for row in self._rows:
            fields = [f"{label} {plain(value)}" for label, value in (("值", row.value), ("型号", row.model), ("封装", row.footprint)) if plain(value)]
            for ref in row.refs:
                values = bom.setdefault(ref.strip().upper(), set())
                if fields:
                    values.add(" · ".join(fields))
        if bom:
            positioned = {mark.ref.upper() for mark in placements}
            caption += f" · BOM 位号匹配 {len(bom.keys() & positioned)}/{len(bom)}"
            enriched = []
            for mark in placements:
                values = bom.get(mark.ref.upper())
                if values:
                    text = next(iter(values)) if len(values) == 1 else "同一位号有不同物料，请核对"
                    mark = replace(mark, detail=" / ".join(filter(None, ("BOM：" + text, mark.detail))))
                enriched.append(mark)
            placements = enriched
        self._fab_view.set_fab(fab, caption)
        self._fab_view.set_placements(placements)
        self._fab_view.set_welded(self._welded_refs())
        self.stack.setCurrentWidget(self._fab_view)
        self._show_side_buttons(True, "iso")
        self.fab_ref.clear()
        self.fab_ref.setVisible(bool(placements))
        return caption

    def _find_fab_ref(self) -> None:
        ref = self.fab_ref.text().strip().upper()
        if not ref:
            return
        side = self._fab_view.ref_sides([ref]).get(ref)
        if side is None:
            self._fab_view.highlight(())
            self._set_status(f"{ref} 没有板上坐标")
            return
        self._model_side(side)
        self._pick_in_fab(ref)
        self._fab_view.highlight([ref])

    def _label_archive(self, board, what: str) -> None:
        """顶栏标签：档案名 + 右边这次显示的是什么。"""
        self.file_label.setText(
            self.file_label.fontMetrics().elidedText(
                board.name,
                Qt.TextElideMode.ElideMiddle,
                self.file_label.maximumWidth() - 8,
            )
        )
        self.file_label.setToolTip(
            f"板子库 · {board.name} · {board.created_at} · {what}"
        )

    def _model_side(self, side: str) -> None:
        """顶面 / 立体 / 底面：切换自己画的 3D 视角。"""
        if self._fab_view is not None and self.stack.currentWidget() is self._fab_view:
            self._fab_view.set_side(side)
            for button, code in zip(self._side_btns, ("top", "iso", "bottom")):
                button.setChecked(code == side)
            label = {"top": "顶面", "bottom": "底面"}.get(side, "立体")
            self._set_status(f"制版文件预览切到{label}")
            return
        if self._model_view is None:
            return
        self._model_view.show_side(side)
        for button, code in zip(self._side_btns, ("top", "iso", "bottom")):
            button.setChecked(code == side)
        label = {"top": "顶面", "bottom": "底面"}.get(side, "立体")
        self._set_status(f"3D 切到{label}视图")

    def _placements_for_board(self, board, fab):
        """优先用明确上传的 CPL，否则使用制版包附带的飞针元件坐标。"""
        try:
            path = board_files.cpl_of(self.store, board)
            if path is not None:
                marks = placement_marks(parse_placements(read_text(path), path.name).placements, fab)
                if marks:
                    return marks
        except (OSError, ValueError):
            pass
        return placement_marks(fab.positions, fab)

    def _show_side_buttons(self, visible: bool, side: str = "iso") -> None:
        """只有自己画的 3D 在台上时才显示「顶面 / 立体 / 底面」。"""
        self.fab_ref.hide()
        for button in self._side_btns:
            button.setVisible(visible)
            button.setCheckable(visible)
        if visible:
            for button, code in zip(self._side_btns, ("top", "iso", "bottom")):
                button.setChecked(code == side)
                button.setFlat(False)

    def _board_fab(self, board):
        """这份档案的制版文件（解析好的）；没有就 None。"""
        try:
            return board_files.fab(self.store, board)
        except Exception:  # noqa: BLE001 - 包坏了不该挡住载入
            return None

    def _board_scene(self, board):
        """这份档案的一比一 3D（板框 + 元件）；什么都凑不出来时 None。"""
        try:
            if self._html_deleted(board):
                loaded = board_scene.build(
                    board, fab=self._board_fab(board),
                    placements=board_scene._placements_of(self.store, board),
                )
            else:
                loaded = board_scene.load(self.store, board)
        except Exception:  # noqa: BLE001 - 数据坏了也不该挡住载入
            return None
        if loaded is None or not loaded.has_board():
            return None
        return loaded

    def _matched_html(self, board) -> Path | None:
        """按位号覆盖率找这块板的离线 Html（找不到返回 None）。

        档案里没记着 Html 时用。这里**不**核对板形：打开之后页面会读自己的 BOM，
        再用档案来源里的标识前缀核对是不是同一块板（`_scrape_done`），装错了会
        自动退回板图。板形核对留给自己画的那条路径（`board_scene`），那边没有
        「页面自己核对」这一步，只能靠尺寸认。
        """
        if self._html_deleted(board):
            return None
        try:
            refs = board_scene._refs_of(self.store, board)
        except Exception:  # noqa: BLE001 - 读不到位号就按名字猜
            return None
        if not refs:
            return None
        try:
            found = html_match.find(refs, html_match.candidates(self.store))
        except Exception:  # noqa: BLE001 - 找 Html 失败不该挡住载入
            return None
        return found[0] if found is not None else None

    def _restore_board(self, record: dict) -> tuple[int, int, int]:
        """把记录装进内存；库位没了或数量对不上的条目跳过，绝不写库存。"""
        by_token = {self._row_token(row): row for row in self._rows}
        # 老记录里跨正反面的行是整行一个 token；现在拆成两面两行，
        # 按拆之前的 token 也认得出这两面（已焊标记两面都恢复）
        alias: dict[str, list[WeldRow]] = {
            token: rows for token, rows in self._face_groups()
        }
        restored = 0
        skipped = 0
        for item in record.get("solder") or []:
            token = item.get("token")
            row = by_token.get(token)
            if row is None:
                group = alias.get(token) or []
                box_id, r, c = item["box"], item["row"], item["col"]
                row = next(
                    (
                        candidate
                        for candidate in group
                        if self._find_slot(candidate, box_id, r, c) is not None
                    ),
                    group[0] if group else None,
                )
                if row is not None:
                    token = self._row_token(row)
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
            targets: list[WeldRow] = []
            row = by_token.get(token)
            if row is not None:
                targets = [row]
            elif token in alias:
                targets = list(alias[token])
            if not targets:
                continue
            for target in targets:
                self._welded.add(self._row_token(target))
                welded += 1
        raw_welded_at = record.get("welded_at")
        if isinstance(raw_welded_at, dict):
            for token, value in raw_welded_at.items():
                targets = []
                if token in by_token:
                    targets = [by_token[token]]
                elif token in alias:
                    targets = list(alias[token])
                try:
                    stamp = float(value)
                except (TypeError, ValueError):
                    continue
                for target in targets:
                    self._welded_at[self._row_token(target)] = stamp
        raw_active = record.get("active_slot")
        if isinstance(raw_active, dict):
            for token, pos in raw_active.items():
                if token not in by_token and token not in alias:
                    continue
                if not isinstance(pos, (list, tuple)) or len(pos) != 3:
                    continue
                try:
                    key = (int(pos[0]), int(pos[1]), int(pos[2]))
                except (TypeError, ValueError):
                    continue
                targets = (
                    [by_token[token]] if token in by_token else list(alias[token])
                )
                for target in targets:
                    self._active[self._row_token(target)] = key
                    self._active_explicit.add(self._row_token(target))
        self._sync_welded()
        return restored, skipped, len(self._welded)

    def _sync_welded(self) -> None:
        """匹配行的「已焊接」跟着库位勾选走；待入库确认过的行单独保留。"""
        picked = {key[0] for key in self._solder_state}
        matched = {self._row_token(row) for row in self._rows if row.slots}
        pending = set(self._pending_welds) & self._welded
        self._welded = (self._welded - matched) | picked | pending
        for token in list(self._welded_at):
            if token not in self._welded:
                self._welded_at.pop(token, None)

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
            "welded_at": {
                token: float(self._welded_at[token])
                for token in self._welded
                if token in self._welded_at
            },
            "pending_welds": dict(self._pending_welds),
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
            self._welded_at.setdefault(token, time.monotonic())
        else:
            self._welded.discard(token)
            self._welded_at.pop(token, None)
        self._save_board()
        self._refresh_panel()
        self._apply_row_native(row, checked)
        # 用词跟着这一行自己的归属走：机贴的组说「已贴」，手贴的说「已焊」，
        # 在搜索模式里也不混。
        word = "贴" if self.panel.group_mode(token) == "machine" else "焊"
        self._set_status(
            f"已记录这一行{word}了（没有库位，未扣库存）"
            if checked
            else f"已取消这一行的已{word}标记"
        )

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
        self._welded_at.clear()
        self._pending_welds.clear()
        self._active.clear()
        self._active_explicit.clear()
        self._active_reported.clear()
        self._load_note = ""
        self._state.drop(self._board_key)
        self.panel.reset_smd_confirmation()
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
    def on_board_ref(self, ref: str, _ts: float = 0.0) -> None:
        """页面点击元件后主动回传 ref；30ms 内只处理最后一个。"""
        ref = str(ref or "").strip()
        now = time.monotonic()
        if (
            ref
            and ref == self._last_board_ref
            and now - self._last_board_ref_at < 0.3
        ):
            return
        self._pending_board_ref = ref
        self._board_ref_timer.start(30)

    def _apply_board_ref(self) -> None:
        ref = self._pending_board_ref
        self._pending_board_ref = None
        if ref is None:
            return
        if not ref:
            # 页面点空白：只清反向联动的高亮，不动选中和滚动。
            self.panel.clear_board_highlight()
            if self.panel.mode() == "search":
                # 顺手把按组点亮的分层配色收回（手贴 / 机贴的当前组常亮，别动）
                self._clear_page_focus()
            return
        self._last_board_ref = ref
        self._last_board_ref_at = time.monotonic()
        result = self._locate_from_3d(ref)
        self._report_pick(ref, result)

    def _end_board_sync(self) -> None:
        """反向联动放开：给 `_sync_recommend_focus` 排的那一拍留出空档。"""
        self._syncFromBoard = False

    def _locate_from_3d(self, ref: str) -> str:
        """3D 里点了某个位号：左侧选中这一组，3D 里同一面的同类一起点亮。

        搜索页选中 / 展开对应那行；手贴、机贴页把详情卡切到这一组。
        点元件时立创自己只亮被点的那一颗，同一面的其他同类由 `_light_group` 补。
        """
        row = self._row_for_ref(ref)
        self._syncFromBoard = True
        delayed = False
        try:
            result = self.panel.focus_ref(ref)
            if row is not None:
                # 3D 点过来的这一组不用再点回立创那一行：那会把刚点亮的分层配色冲掉
                delayed = self.panel.follow_group(self._row_token(row))
                self._light_group(row, ref)
        finally:
            if delayed:
                # 卡片切组会排一拍 rowFocus 回去；等它过去再放开反向联动
                QTimer.singleShot(0, self._end_board_sync)
            else:
                self._syncFromBoard = False
        return result

    def _report_pick(self, ref: str, result: str) -> None:
        if result == "missing":
            self._set_status(f"3D 里点的是 {ref}，BOM 里没有这一项")
        elif result == "cleared":
            self._set_status(f"已清除筛选以显示 {ref}")
        elif self.panel.mode() in ("recommend", "machine"):
            row = self._row_for_ref(ref)
            token = self._row_token(row) if row is not None else ""
            if token and not self.panel.in_mode_scope(token):
                other = "手贴" if self.panel.mode() == "machine" else "机贴"
                self._set_status(
                    f"3D 里点的是 {ref}，这一组归「{other}」模式管，切过去看"
                )
                return
            self._set_status(f"3D 里点了 {ref}，已切到这一组")
        else:
            self._set_status(f"3D 里点了 {ref}，已定位到 BOM 行")

    def _row_for_ref(self, ref: str) -> WeldRow | None:
        """位号 → BOM 行；大小写 / 空格不一样时也认。"""
        text = str(ref or "").strip()
        if not text:
            return None
        for row in self._rows:
            if text in row.refs:
                return row
        upper = text.upper()
        for row in self._rows:
            if any(str(item).strip().upper() == upper for item in row.refs):
                return row
        return None

    def _light_group(self, row: WeldRow, ref: str) -> None:
        """点亮和 row 同类型、且和这次点的是同一面的那些位号。

        立创点元件只亮被点的那一颗；这一面的其他同类（同值同封装，包括被
        立创拆成分外一行的）由这里补上。点顶层就只染顶层那些蓝色，底面的
        同值元件不动，反过来也一样——不然相机一转过去，另一面还会亮一片
        不相干的颜色。直插件同一个位号两面都是它自己，两面都亮。
        """
        if self._web is None:
            return
        self._side_focus_token = self._row_token(row)
        top, bottom = same_type_refs(self._rows, row)
        upper = str(ref or "").strip().upper()
        on_top = any(item.upper() == upper for item in top)
        on_bottom = any(item.upper() == upper for item in bottom)
        if on_top and not on_bottom:
            bottom = []
        elif on_bottom and not on_top:
            top = []
        self._run_js(apply_side_js(top, bottom))

    def _focus_group(self, token: str) -> None:
        """面板点行 → 3D 聚焦；反向联动期间必须短路，避免自激。"""
        if self._syncing or self._syncFromBoard:
            return
        row = next(
            (item for item in self._rows if self._row_token(item) == token), None
        )
        if self._fab_view is not None and self.stack.currentWidget() is self._fab_view:
            refs = row.refs if row is not None else []
            found = self._fab_view.ref_sides(refs)
            sides = set(found.values())
            if len(sides) == 1:
                side = next(iter(sides))
                if side != self._fab_view.side() and not (side == "top" and self._fab_view.side() == "iso"):
                    self._model_side(side)
            self._fab_view.highlight(found)
            self._set_status("板面已定位：" + "、".join(found) if found else "这组 BOM 位号没有板上坐标")
            return
        # 自己画的一比一 3D：把这一组的位号点亮（立创那边也照常点一遍）
        if self._model_view is not None and row is not None:
            refs = [ref for ref in row.refs if ref]
            self._model_view.highlight(refs)
            if refs:
                names = "、".join(refs[:6]) + ("…" if len(refs) > 6 else "")
                self._set_status(f"3D 里点亮 {len(refs)} 颗：{names}")
        split = row is not None and bool(row.top_refs) and bool(row.bottom_refs)
        if not split:
            # 单面组交给立创自己点行点亮（青色）：先把上一次的分层配色收回，
            # 否则「清空高亮」会把立创刚点上的青色一起关掉。
            self._focus_group_side(token)
        self._focus_page_row(token)
        if split:
            # 正反面都有：等立创点完行再补分层配色，不然会被它自己的青色盖掉
            self._focus_group_side(token)

    def _pick_in_3d(self, ref: str) -> None:
        """在自己画的 3D 里点了一颗元件：把左边清单跳到那一组。"""
        key = str(ref or "").upper()
        if not key:
            return
        for row in self._rows:
            if key in {item.upper() for item in row.refs}:
                token = self._row_token(row)
                self._syncing = True
                try:
                    self.panel._select_token(token)
                finally:
                    self._syncing = False
                self._set_status(f"3D 里选中的 {key} → 清单已跳到这一组")
                return
        self._set_status(
            f"3D 里选中的 {key} 不在这份 BOM 里（可能是测试点 / 不贴的）"
        )

    def _pick_in_fab(self, ref: str) -> None:
        """Gerber 板面点了位置框：同步选中清单并高亮同组位号。"""
        key = str(ref or "").strip().upper()
        if not key:
            return
        row = self._row_for_ref(key)
        detail = self._fab_view.ref_detail(key) or "未提供元件值"
        if row is not None:
            self.panel.focus_ref(next(ref for ref in row.refs if ref.strip().upper() == key))
            self._fab_view.highlight(row.refs)
            self.panel.follow_group(self._row_token(row))
            self._set_status(f"{key} · {detail} · 已定位 BOM 行")
        else:
            self._fab_view.highlight((key,))
            self._set_status(f"{key} · {detail}" + (" · 不在这份 BOM 里" if self._rows else ""))

    def _focus_group_side(self, token: str) -> None:
        """这一组顶层、底层都有位号时，按层分色点亮：顶层蓝、底层橙。

        立创自己是按位号查 UniqueID、正反面用同一种青色，分不出哪颗在顶面、
        哪颗在底面；这里再补一次分层高亮，正反面同时出现时也能一眼分开。
        """
        if self._web is None:
            return
        row = next(
            (item for item in self._rows if self._row_token(item) == token), None
        )
        top = tuple(row.top_refs) if row is not None else ()
        bottom = tuple(row.bottom_refs) if row is not None else ()
        split = bool(top) and bool(bottom)
        if not split and not self._side_focus_token:
            return  # 单面组：立创自己的青色就够，别多跑一次 JS
        if split:
            self._side_focus_token = token
            self._run_js(apply_side_js(top, bottom))
            return
        self._side_focus_token = ""
        self._clear_side_highlight()

    def _focus_page_row(self, token: str) -> None:
        if self._syncing or self._syncFromBoard:
            return  # 3D 自己带过来的选中，不要再点回去
        row = next((item for item in self._rows if self._row_token(item) == token), None)
        if row is None or not row.key or self._web is None:
            return
        js = FOCUS_ROW_JS.replace("__KEY__", json.dumps(row.key))
        self._last_focus_js = js
        self._last_focus_result = None
        self._run_js(js, lambda result: self._focus_row_result(result))

    def _focus_row_result(self, result) -> None:
        self._last_focus_result = result
        if result is False:
            self._set_status("3D 页面里没有找到这一行，未高亮")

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
            left = current - need
            self.store.set_slot_qtys(
                [(box_id, row, col, left)], action="焊接扣减"
            )
            self._solder_state[key] = (original, need)
            self._active[token] = (int(box_id), int(row), int(col))
            self._active_explicit.add(token)
            self.status.setText(
                f"已从 {self._slot_text(row_obj, box_id, row, col)} 扣库存 "
                f"{fmt_qty(need)}"
                + (f"（并恢复 {fmt_qty(restored)}）" if restored else "")
                # 库位本来就比用量少：照扣（对账要留痕），但当场说清楚，
                # 不然库存悄悄变成负数，备料页里看着就像算错了。
                + (
                    f"；这个库位只剩 {fmt_qty(current)}，已扣成 {fmt_qty(left)}，"
                    "记得补入库"
                    if left < 0
                    else ""
                )
            )
            self.stockChanged.emit()
            self._save_board()
            if token in self._welded:
                self._welded_at.setdefault(token, time.monotonic())
            self._refresh_panel()
            self._apply_row_native(row_obj, True)
            return

        amount = self._restore_soldered(key)
        if not amount:
            self._refresh_panel()
            return
        self._sync_welded()
        if token not in self._welded:
            self._welded_at.pop(token, None)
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
            self._set_status(f"活动库位已改为 {slot.box} {slot.label}")
            return
        if old_pick is None:
            self._active[token] = new_key
            self._active_explicit.add(token)
            self._save_board()
            self._refresh_panel()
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
            self._enrich_index_slots()
            self._index_loaded = True
            self._refresh_from_store()
            return
        self._index_loaded = False
        self._match_rows()
        self._refresh_from_store()
        self._refresh_panel()

    def _refresh_from_store(self) -> None:
        """同步拉回了别的设备的焊接进度：本机还没勾选时才接过来。

        规则保守：**本机这块板已经有勾选/已焊记录就不动它**（用户正在焊，不能被
        后台同步把进度换掉）；本机是空的才接对方的进度。扣减记录要求
        「当前数量 == 扣前值 − 已扣量」才认，与打开板子时的校验同一条（
        `_restore_board`），对不上就跳过，绝不再扣一次库存。
        """
        if not self._board_key:
            return
        if self._solder_state or self._welded:
            return
        try:
            self._state.refresh()
            record = self._state.record(self._board_key)
        except Exception:  # noqa: BLE001 - 同步/读库失败不该影响焊接页
            return
        if not record:
            return
        restored, skipped, welded = self._restore_board(record)
        if not restored and not welded and not skipped:
            return
        parts = []
        if restored:
            parts.append(f"已接上 {restored} 项库位勾选（库存没有再扣）")
        if welded:
            parts.append(f"已接上 {welded} 项「已焊接」")
        if skipped:
            parts.append(f"{skipped} 项记录与当前库存对不上，已跳过")
        self._load_note = "（来自同步）" + "；".join(parts)
        self._set_status(self._load_note)
        self._sync_welded_refs()
        self._restore_welded()
