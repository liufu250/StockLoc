"""焊接页：嵌入嘉立创焊接辅助 HTML，并把本机库位注入它的 BOM 表。"""

from __future__ import annotations

import http.server
import json
import sys
import threading
import time
from datetime import datetime
from functools import partial
from pathlib import Path
from urllib.parse import quote, urlparse

from PySide6.QtCore import QFile, QIODevice, QObject, QSettings, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..box_thumb import ThumbService, parse_thumb_query
from ..store import Slot as StockSlot
from ..store import Store, fmt_qty
from ..weld import (
    InventoryIndex,
    WeldRow,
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

SCRAPE_JS = r"""
(function () {
  function clean(s) { return (s || "").replace(/\s+/g, " ").trim(); }
  function ours(c) { return !!(c && c.classList && c.classList.contains("stockloc-loc")); }
  function cellText(c) {
    var clone = c.cloneNode(true);
    var badges = clone.querySelectorAll(".stockloc-loc,.stockloc-qty");
    for (var bi = 0; bi < badges.length; bi++) {
      if (badges[bi].parentNode) badges[bi].parentNode.removeChild(badges[bi]);
    }
    return clean(clone.innerText || clone.textContent);
  }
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
  function nativeTableFrom(doc) {
    var body = doc.getElementById("founded");
    if (!body) return null;
    var head = doc.getElementById("resizeTable");
    var headers = [];
    if (head) {
      headers = Array.prototype.filter.call(
        head.querySelectorAll("thead th"),
        function (c) { return !ours(c); }
      ).map(function (c) { return cellText(c); });
    }
    if (!headers.length) return null;
    var rows = [];
    var trs = body.querySelectorAll("tr");
    for (var j = 0; j < trs.length && rows.length < 800; j++) {
      var tr = trs[j];
      var cells = Array.prototype.filter.call(tr.children, function (c) { return !ours(c); })
        .map(function (c) { return cellText(c); });
      if (!cells.length) continue;
      var cb = tr.querySelector("input[type=checkbox]:not(.stockloc-pick)");
      rows.push({
        key: cells.join("\u0001"),
        cells: cells,
        checked: !!(cb && cb.checked),
        has_check: !!cb
      });
    }
    return { headers: headers, rows: rows };
  }

  function tableFrom(doc) {
    var native = nativeTableFrom(doc);
    if (native) return native;
    var tables = doc.querySelectorAll("table");
    var best = null, bestScore = -1;
    for (var i = 0; i < tables.length; i++) {
      var t = tables[i];
      var text = t.innerText || t.textContent || "";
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
      ? Array.prototype.filter.call(headerRow.children, function (c) { return !ours(c); })
          .map(function (c) { return cellText(c); })
      : [];
    var body = best.querySelectorAll("tbody tr");
    var rows = body.length
      ? Array.prototype.slice.call(body)
      : Array.prototype.slice.call(best.querySelectorAll("tr"), 1);
    var out = [];
    for (var j = 0; j < rows.length && out.length < 800; j++) {
      var tr = rows[j];
      var cells = Array.prototype.filter.call(tr.children, function (c) { return !ours(c); })
        .map(function (c) { return cellText(c); });
      if (!cells.length) continue;
      var cb = tr.querySelector("input[type=checkbox]:not(.stockloc-pick)");
      out.push({
        key: cells.join("\u0001"),
        cells: cells,
        checked: !!(cb && cb.checked),
        has_check: !!cb
      });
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
      var table = tableFrom(windows[i].document);
      if (table) tables.push(table);
    } catch (e) {}
  }
  return JSON.stringify({ pcbdata: pcbdata, tables: tables });
})()
"""

INJECT_JS = r"""
(function (entries) {
  var COLW = __COLW__ || 260;  // 「元件位置」列宽，PC 端存在 QSettings 的 col_width
  function clean(s) { return (s || "").replace(/\s+/g, " ").trim(); }
  function ours(c) { return !!(c && c.classList && c.classList.contains("stockloc-loc")); }
  function text(c) { return clean(c.innerText || c.textContent); }
  function cellText(c) {
    var clone = c.cloneNode(true);
    var badges = clone.querySelectorAll(".stockloc-loc,.stockloc-qty");
    for (var bi = 0; bi < badges.length; bi++) {
      if (badges[bi].parentNode) badges[bi].parentNode.removeChild(badges[bi]);
    }
    return clean(clone.innerText || clone.textContent);
  }
  function bindLocate(el, data) {
    el.ondblclick = function (event) {
      event.preventDefault();
      event.stopPropagation();
      var tries = 0;
      (function go() {
        var api = null;
        try { api = window.stockloc || (window.top && window.top.stockloc); } catch (e) {}
        if (api) { api.locate(data.box, data.row, data.col); return; }
        if (++tries < 10) setTimeout(go, 200);
      })();
    };
  }
  function nativeBox(tr) {
    // 立创原生「已焊接」勾选框；我们注入的两种框都不算
    return tr ? tr.querySelector(
      "input[type=checkbox]:not(.stockloc-pick):not(.stockloc-weld)"
    ) : null;
  }
  function setNative(tr, want) {
    // 单向驱动：我们的框去点立创原生框，立创页面才会跟着切换它的
    // 「隐藏已焊接 / 仅显示已焊接」模式和 3D 高亮。原生框自己的事件不回写我们的状态。
    var cb = nativeBox(tr);
    if (!cb || !!cb.checked === !!want) return;
    cb.click();
  }
  function pickList(pick) {
    // 勾选框 → 条目 span → 列表 div（一行一个列表）
    return pick && pick.parentNode ? pick.parentNode.parentNode : null;
  }
  function bindPick(pick, token, slot) {
    // 勾选框只负责选库位；双击和点击都不冒泡去触发定位/缩略图
    pick.onclick = function (event) { event.stopPropagation(); };
    pick.ondblclick = function (event) {
      event.preventDefault();
      event.stopPropagation();
    };
    pick.onchange = function () {
      var checked = !!pick.checked;
      var tr = pick.closest ? pick.closest("tr") : null;
      var list = pickList(pick);
      if (checked && list) {
        // 同一行只留一个勾选，避免同一行重复扣库存
        var others = list.querySelectorAll("input.stockloc-pick");
        for (var i = 0; i < others.length; i++) {
          if (others[i] !== pick) others[i].checked = false;
        }
      }
      // 库位框同时就是「已焊接」指示：这一行还有任何一个库位勾着就算已焊
      setNative(tr, checked || !!(list && list.querySelector("input.stockloc-pick:checked")));
      var qty = parseFloat(tr ? (tr.getAttribute("data-stockloc-qty") || "0") : "0");
      if (!(qty > 0) && tr) {
        qty = parseFloat(tr.getAttribute("data-stockloc-need") || "0");
      }
      var api = null;
      try { api = window.stockloc || (window.top && window.top.stockloc); } catch (e) {}
      if (api && api.weldPick) {
        api.weldPick(token, slot.box, slot.row, slot.col, checked, qty > 0 ? qty : 0);
      }
    };
  }
  function bindWeld(mark, token) {
    // 没有库位的行：只表示「这一颗焊了」，不扣库存
    mark.onclick = function (event) { event.stopPropagation(); };
    mark.ondblclick = function (event) {
      event.preventDefault();
      event.stopPropagation();
    };
    mark.onchange = function () {
      var tr = mark.closest ? mark.closest("tr") : null;
      setNative(tr, !!mark.checked);
      var api = null;
      try { api = window.stockloc || (window.top && window.top.stockloc); } catch (e) {}
      if (api && api.weldMark) {
        api.weldMark(token, !!mark.checked);
      }
    };
  }
  function bindUse(el, doc, token, sug) {
    // 点候选 = 用户确认用这个库位；只改这一行认哪个库位，不扣库存
    el.onclick = function (event) {
      event.preventDefault();
      event.stopPropagation();
      // 点完这一行会重画，先把提示收掉：别让旧候选的详情跟着鼠标留在原地
      thumbHide(doc);
      var api = null;
      try { api = window.stockloc || (window.top && window.top.stockloc); } catch (e) {}
      if (api && api.weldUse) {
        api.weldUse(token, sug.box, sug.row, sug.col);
      }
    };
    el.ondblclick = function (event) {
      event.preventDefault();
      event.stopPropagation();
    };
  }
  function slotThumb(slot, tip, hint) {
    // 一个库位一张缩略图 + 一段说明。说明就是原来挂在 title 上的那些行，
    // 现在只走我们自己的提示框：挂了缩略图的元素一律不再设原生 title，否则会出两个框。
    return function () {
      if (!slot) return null;
      return {
        box: slot.box,
        cells: [slot.row + "," + slot.col],
        caption: (tip ? tip + "\n" : "") + (hint || "双击跳到库位图")
      };
    };
  }
  // 说明里过长的一行/一个 URL 会把提示撑出屏幕：URL 保留可读前缀截断，
  // 剩下的靠 caption 的 overflow-wrap 换行（一行一条，保留原来的字段排版）。
  var CAP_URL = 96;
  var CAP_LINE = 220;
  function captionLine(line) {
    var out = line.replace(/https?:\/\/\S+/g, function (url) {
      return url.length <= CAP_URL ? url : url.slice(0, CAP_URL - 1) + "…";
    });
    if (out.length > CAP_LINE) out = out.slice(0, CAP_LINE - 1) + "…";
    return out;
  }
  function captionText(text) {
    var parts = String(text || "").split("\n");
    var lines = [];
    for (var i = 0; i < parts.length; i++) {
      var line = parts[i].replace(/\s+$/, "");
      if (line) lines.push(captionLine(line));
    }
    return lines.join("\n");
  }
  function clearTitle(el) {
    // 留空字符串也算有 title：浏览器会顺着祖先找最近的非空 title 再弹一个原生框，
    // 所以有缩略图的地方直接把属性删掉。
    if (el && el.removeAttribute) el.removeAttribute("title");
  }
  function thumbTip(doc) {
    var tip = doc.getElementById("stockloc-thumb");
    if (!tip) {
      tip = doc.createElement("div");
      tip.id = "stockloc-thumb";
      tip.style.cssText = "position:fixed;z-index:2147483000;display:none;pointer-events:none;" +
        "background:#fff;border:1px solid #c9d2e3;border-radius:8px;padding:6px;" +
        "box-shadow:0 8px 22px rgba(20,35,70,.22);font:12px/1.45 sans-serif;color:#2b3550;";
      (doc.body || doc.documentElement).appendChild(tip);
      thumbGuard(doc);
    }
    return tip;
  }
  function thumbGuard(doc) {
    // 提示是 position:fixed，只在 mousemove 时跟手；页面自己滚动/重画后它就不对着
    // 原来那一格了，而 mouseleave 不会再来。这里统一收尾。
    var view = doc.defaultView || window;
    if (!view || doc.__stocklocThumbGuard) return;
    doc.__stocklocThumbGuard = true;
    var hide = function () { thumbHide(doc); };
    view.addEventListener("scroll", hide, true);   // 整表横向滚动、格子里的列表滚动
    view.addEventListener("resize", hide);
    view.addEventListener("blur", hide);
    view.addEventListener("mousemove", function (event) {
      var tip = doc.getElementById("stockloc-thumb");
      if (!tip || tip.style.display !== "block") return;
      var owner = tip.__stocklocOwner;
      // 指针已经不在原来那个条目上了（立创重画把它换掉了），旧详情不能留着
      if (owner && owner.isConnected && owner.contains(event.target)) return;
      thumbHide(doc);
    }, true);
  }
  function thumbShow(doc, event, target, owner) {
    if (!target || !target.box || !target.cells.length) return;
    if (owner && !owner.isConnected) return;
    var tip = thumbTip(doc);
    while (tip.firstChild) tip.removeChild(tip.firstChild);
    var img = doc.createElement("img");
    img.src = "/stockloc/thumb?box=" + encodeURIComponent(target.box) +
      "&cells=" + target.cells.join(";");
    img.style.cssText = "display:block;max-width:316px;max-height:240px;";
    tip.appendChild(img);
    if (target.caption) {
      var cap = doc.createElement("div");
      cap.textContent = captionText(target.caption);
      cap.style.cssText = "margin-top:4px;max-width:316px;white-space:pre-wrap;" +
        "overflow-wrap:anywhere;word-break:break-word;" +
        "font-size:11px;line-height:1.5;color:#4a5468;";
      tip.appendChild(cap);
    }
    tip.__stocklocOwner = owner || null;
    tip.style.display = "block";
    thumbMove(doc, event);
  }
  function thumbMove(doc, event) {
    var tip = doc.getElementById("stockloc-thumb");
    if (!tip || tip.style.display !== "block") return;
    var view = doc.defaultView || window;
    var x = (event.clientX || 0) + 16;
    var y = (event.clientY || 0) + 16;
    var w = tip.offsetWidth || 320;
    var h = tip.offsetHeight || 240;
    if (x + w > (view.innerWidth || 1024) - 8) x = (event.clientX || 0) - w - 16;
    if (y + h > (view.innerHeight || 768) - 8) y = (event.clientY || 0) - h - 16;
    tip.style.left = (x < 4 ? 4 : x) + "px";
    tip.style.top = (y < 4 ? 4 : y) + "px";
  }
  function thumbHide(doc) {
    var tip = doc.getElementById("stockloc-thumb");
    if (!tip) return;
    tip.style.display = "none";
    tip.__stocklocOwner = null;
  }
  function thumbHideInside(doc, root) {
    // 这个格子马上整个重画：旧条目的 mouseleave 不会再来，先把提示收掉
    var tip = doc.getElementById("stockloc-thumb");
    if (!tip || tip.style.display !== "block") return;
    var owner = tip.__stocklocOwner;
    if (!root || !owner || !owner.isConnected || root.contains(owner)) thumbHide(doc);
  }
  function bindThumb(el, doc, targetFn, hideOnLeave) {
    el.onmouseenter = function (event) {
      var target = null;
      try { target = targetFn(); } catch (e) {}
      thumbShow(doc, event, target, el);
    };
    el.onmousemove = function (event) { thumbMove(doc, event); };
    if (hideOnLeave) {
      el.onmouseleave = function () { thumbHide(doc); };
    }
  }
  function unbindThumb(el) {
    el.onmouseenter = null;
    el.onmousemove = null;
    el.onmouseleave = null;
  }
  function frames() {
    var list = [window];
    var nodes = document.querySelectorAll("iframe");
    for (var i = 0; i < nodes.length; i++) {
      try { if (nodes[i].contentWindow) list.push(nodes[i].contentWindow); } catch (e) {}
    }
    return list;
  }
  function findTable(doc) {
    var tables = doc.querySelectorAll("table");
    var best = null, bestScore = -1;
    for (var i = 0; i < tables.length; i++) {
      var t = tables[i];
      var txt = t.innerText || t.textContent || "";
      var score = 0;
      if (/位号|designator|reference/i.test(txt)) score += 4;
      if (/封装|footprint|package/i.test(txt)) score += 2;
      if (t.querySelector("input[type=checkbox]")) score += 2;
      if (t.querySelectorAll("tr").length > 2) score += 1;
      if (score > bestScore) { bestScore = score; best = t; }
    }
    return best;
  }
  function hideNativeWeld(doc, body) {
    // 立创原生「已焊接」列只藏起来，DOM 和 input 都留着：
    // 它的「隐藏已焊接 / 仅显示已焊接」模式和 3D 高亮都还依赖这个勾选框。
    var trs = body.querySelectorAll("tr");
    if (!trs.length) return;
    var first = null;
    for (var i = 0; i < trs.length; i++) {
      var cb = nativeBox(trs[i]);
      var td = cb && cb.closest ? cb.closest("td") : null;
      if (!td) continue;
      if (!first) first = td;
      if (!td.classList.contains("stockloc-native-weld")) {
        td.classList.add("stockloc-native-weld");
      }
    }
    if (!first) return;
    var col = Array.prototype.indexOf.call(first.parentNode.children, first);
    if (col < 0) return;
    var head = doc.getElementById("resizeTable");
    if (head) {
      var hrow = head.querySelector("thead tr") || head.querySelector("tr");
      var hcell = hrow && hrow.children[col];
      if (hcell && !hcell.classList.contains("stockloc-native-weld")) {
        hcell.classList.add("stockloc-native-weld");
      }
    }
    // 结构规则兜底：React 重渲染会换掉节点，class 丢了列也不该闪一下。
    // 这里用 visibility 而不是 display:none：display:none 的单元格不参与固定布局的
    // 列分配，后面每一列都会左移一格，和 <colgroup> 对不上。
    var style = doc.getElementById("stockloc-hide-weld");
    var css = "#resizeTable tr>*:nth-child(" + (col + 1) + ")," +
      "#founded tr>*:nth-child(" + (col + 1) + "){" +
      "visibility:hidden!important;width:0!important;min-width:0!important;" +
      "max-width:0!important;padding:0!important;border:0!important;" +
      "overflow:hidden!important;line-height:0!important;}";
    if (!style) {
      style = doc.createElement("style");
      style.id = "stockloc-hide-weld";
      (doc.head || doc.documentElement).appendChild(style);
    }
    if (style.textContent !== css) style.textContent = css;
  }

  // ---------------- 列宽接管 ----------------
  // 立创的 BOM 表是 table-layout:fixed + 自己的 <colgroup>，列宽由它算；
  // 我们是运行时插一列，不写 <col> 就等于让 N+1 个单元格去分 N 个 <col>：
  // 每一列都错位一格，最后一列被挤出表外。所以这里自己写满显式 px 的 <col>，
  // 表头表 #resizeTable 和表体表 #founded 用同一份宽度，拖动只改我们那列。
  var FAIL_LIMIT = 3;      // 连续纠正失败这么多次就降级，不再折腾表格
  var GRIP_MAX = 720;      // 手柄拖动上限，和 Python 端夹取范围一致

  function num(v) {
    var n = parseFloat(v);
    return isFinite(n) ? n : 0;
  }
  function nativeCols(table) {
    var group = table ? table.querySelector("colgroup") : null;
    if (!group) return [];
    return Array.prototype.filter.call(group.children, function (c) {
      return c.tagName === "COL" && !(c.classList && c.classList.contains("stockloc-col"));
    });
  }
  function nativeWidths(table) {
    var cols = nativeCols(table);
    if (!cols.length) return null;
    return cols.map(function (c) {
      var w = num(c.getAttribute("width"));
      if (!(w > 0)) w = num(c.style.width);
      if (!(w > 0)) w = c.getBoundingClientRect().width;
      return Math.max(0, Math.round(w));
    });
  }
  function weldIndex(doc) {
    // 原生「已焊接」列在第几列：表体和表头都是它开头，藏起来时宽度记 0
    var body = doc.getElementById("founded");
    var trs = body ? body.querySelectorAll("tr") : [];
    for (var i = 0; i < trs.length; i++) {
      var cb = nativeBox(trs[i]);
      var td = cb && cb.parentNode;
      if (!td) continue;
      var idx = Array.prototype.indexOf.call(td.parentNode.children, td);
      if (idx >= 0) return idx;
    }
    return 0;
  }
  function setCol(col, px) {
    var v = px + "px";
    if (col.style.width !== v) col.style.width = v;
    if (col.getAttribute("width") !== String(px)) col.setAttribute("width", String(px));
  }
  function applyTable(doc, table, st) {
    var group = table.querySelector("colgroup");
    if (!group) {
      group = doc.createElement("colgroup");
      table.insertBefore(group, table.firstChild);
    }
    // 我们的列永远紧跟被藏起来的「已焊接」列
    var ours = group.querySelector("col.stockloc-col");
    if (!ours) {
      ours = doc.createElement("col");
      ours.className = "stockloc-col";
    }
    if (group.children[1] !== ours) {
      group.insertBefore(ours, group.children[1] || null);
    }
    var cols = nativeCols(table);
    for (var i = 0; i < cols.length; i++) {
      setCol(cols[i], i === st.weld ? 0 : (st.base[i] || 0));
    }
    setCol(ours, st.width);
    var total = st.width;
    for (var j = 0; j < st.base.length; j++) {
      if (j !== st.weld) total += st.base[j] || 0;
    }
    // 显式写表宽：table-layout:fixed 下宽度大于列和会把多出来的空间再摊回各列，
    // 两张表的容器宽又不一样，写死才能保证表头表体逐列对齐
    var want = total + "px";
    if (table.style.width !== want) table.style.width = want;
    table.style.setProperty("table-layout", "fixed", "important");
  }
  function fixLayout(doc, st) {
    if (st.degraded || st.applying) return;
    // 立创自己（用户拖它的列头）改了原生列宽：跟着它走，我们只补自己那列
    var seen = nativeWidths(st.head) || nativeWidths(st.body);
    if (seen && seen.length === st.base.length) st.base = seen;
    st.applying = true;   // 自己改 DOM 时不响应自己的 mutation
    try {
      applyTable(doc, st.head, st);
      if (st.body) applyTable(doc, st.body, st);
    } finally {
      st.applying = false;
    }
    st.fixAt = Date.now();
    if (st.obs) st.obs.takeRecords();
    scheduleCheck(doc, st);
  }
  function scheduleCheck(doc, st) {
    var view = doc.defaultView || window;
    if (st.timer) view.clearTimeout(st.timer);
    st.timer = view.setTimeout(function () { verifyLayout(doc, st); }, 120);
  }
  function colStripOk(st) {
    var tables = [st.head, st.body];
    for (var i = 0; i < tables.length; i++) {
      var t = tables[i];
      if (!t) continue;
      var group = t.querySelector("colgroup");
      var ours = group && group.querySelector("col.stockloc-col");
      if (!ours || group.children[1] !== ours) return false;
    }
    return true;
  }
  function strike(doc, st) {
    // 只有「刚改完就又被盖掉」才算抢不过；隔了很久才丢的（用户点勾选让 React
    // 重渲染整张表）重新计数，不然正常用着用着就被降级了
    var now = Date.now();
    if (now - (st.fixAt || 0) > 600) st.fails = 0;
    st.fails += 1;
    if (st.fails < FAIL_LIMIT) return false;
    degradeLayout(doc, st);
    return true;
  }
  function verifyLayout(doc, st) {
    st.timer = 0;
    if (st.degraded || st.applying) return;
    var bad = 0;
    if (!colStripOk(st)) bad++;
    if (!bad) {
      var group = st.head.querySelector("colgroup");
      var ours = group && group.querySelector("col.stockloc-col");
      if (!ours || Math.abs(num(ours.style.width) - st.width) > 0.5) bad++;
    }
    if (!bad) {
      if (Date.now() - (st.fixAt || 0) > 600) st.fails = 0;
      return;
    }
    if (strike(doc, st)) return;
    fixLayout(doc, st);
  }
  function watchLayout(doc, st) {
    var view = doc.defaultView || window;
    if (!view.MutationObserver || st.obs) return;
    st.obs = new view.MutationObserver(function () {
      if (st.applying || st.degraded || st.pending) return;
      st.pending = true;
      view.requestAnimationFrame(function () {
        st.pending = false;
        if (st.applying || st.degraded) return;
        if (!colStripOk(st) && strike(doc, st)) return;
        fixLayout(doc, st);
      });
    });
    var opts = { childList: true, subtree: true, attributes: true, attributeFilter: ["width", "style"] };
    st.obs.observe(st.head, opts);
    if (st.body) st.obs.observe(st.body, opts);
  }
  function colLayout(doc, width) {
    var head = doc.getElementById("resizeTable");
    var body = doc.getElementById("founded");
    if (!head || !body) return null;
    var st = doc.__stocklocCols;
    if (!st) {
      st = {
        head: head, body: body, base: nativeWidths(head) || nativeWidths(body) || [],
        weld: weldIndex(doc), width: width, fails: 0, fixAt: 0, applying: false,
        degraded: !!doc.__stocklocInline, obs: null, pending: false, timer: 0
      };
      doc.__stocklocCols = st;
      watchLayout(doc, st);
    }
    if (st.head !== head || st.body !== body) {
      st.head = head;
      st.body = body;
      st.base = nativeWidths(head) || nativeWidths(body) || st.base;
    }
    if (width > 0) st.width = width;
    if (!st.degraded && st.base.length) fixLayout(doc, st);
    return st;
  }
  function headIndexByName(doc, name) {
    var row = doc.querySelector("#resizeTable thead tr") || doc.querySelector("#resizeTable tr");
    if (!row) return -1;
    for (var i = 0; i < row.children.length; i++) {
      if (clean(row.children[i].innerText || row.children[i].textContent) === name) return i;
    }
    return -1;
  }
  function degradeLayout(doc, st) {
    // 连续纠正失败：不再和立创抢表格，把库位信息挪到「参数」列的第二行小字
    if (st.degraded) return;
    st.degraded = true;
    doc.__stocklocInline = true;
    if (st.obs) { st.obs.disconnect(); st.obs = null; }
    if (st.timer) (doc.defaultView || window).clearTimeout(st.timer);
    var param = headIndexByName(doc, "参数");
    var rows = st.body.querySelectorAll("tr");
    for (var i = 0; i < rows.length; i++) {
      var tr = rows[i];
      var cell = tr.querySelector("td.stockloc-loc");
      if (!cell) continue;
      var target = param >= 0 ? tr.children[param] : null;
      if (target) {
        var span = doc.createElement("span");
        span.className = "stockloc-loc stockloc-inline";
        span.setAttribute("data-stockloc-sig", cell.getAttribute("data-stockloc-sig") || "");
        while (cell.firstChild) span.appendChild(cell.firstChild);
        target.appendChild(span);
      }
      if (cell.parentNode) cell.parentNode.removeChild(cell);
    }
    var head = st.head;
    var nhead = head.querySelector("th.stockloc-loc");
    if (nhead && nhead.parentNode) nhead.parentNode.removeChild(nhead);
    var oursCols = doc.querySelectorAll("col.stockloc-col");
    for (var j = 0; j < oursCols.length; j++) {
      if (oursCols[j].parentNode) oursCols[j].parentNode.removeChild(oursCols[j]);
    }
    var tables = [st.head, st.body];
    for (var k = 0; k < tables.length; k++) {
      var t = tables[k];
      if (!t) continue;
      t.style.removeProperty("width");
      t.style.removeProperty("table-layout");
      var cols = nativeCols(t);
      for (var m = 0; m < cols.length; m++) {
        setCol(cols[m], m === st.weld ? 0 : (st.base[m] || 0));
      }
    }
  }
  function bindGrip(doc, th, st) {
    if (!th || !st) return;
    var grip = th.querySelector(".stockloc-grip");
    if (!grip) {
      grip = doc.createElement("div");
      grip.className = "stockloc-grip";
      grip.title = "拖动调整「元件位置」列宽，双击恢复默认";
      th.appendChild(grip);
    }
    function persist() {
      var api = null;
      try { api = window.stockloc || (window.top && window.top.stockloc); } catch (e) {}
      if (api && api.colWidth) api.colWidth(st.width);
    }
    grip.onmousedown = function (event) {
      if (event.button !== 0) return;
      event.preventDefault();
      event.stopPropagation();
      var view = doc.defaultView || window;
      var startX = event.clientX;
      var startW = st.width;
      var moved = false;
      grip.classList.add("stockloc-grip-drag");
      if (doc.body) doc.body.style.cursor = "col-resize";
      function onMove(e) {
        var w = Math.round(startW + (e.clientX - startX));
        if (w < 120) w = 120;
        if (w > GRIP_MAX) w = GRIP_MAX;
        if (w !== st.width) {
          st.width = w;      // 拖动时只改内存里的宽度，松手才写盘
          moved = true;
          fixLayout(doc, st);
        }
      }
      function onUp() {
        view.removeEventListener("mousemove", onMove, true);
        view.removeEventListener("mouseup", onUp, true);
        grip.classList.remove("stockloc-grip-drag");
        if (doc.body) doc.body.style.cursor = "";
        if (moved) persist();
      }
      view.addEventListener("mousemove", onMove, true);
      view.addEventListener("mouseup", onUp, true);
    };
    grip.ondblclick = function (event) {
      event.preventDefault();
      event.stopPropagation();
      st.width = 260;
      fixLayout(doc, st);
      persist();
    };
  }
  function renderLoc(doc, cell, tr, info, slots, picked, qty) {
    var previousList = cell.querySelector(".stockloc-loc-list");
    var previousScroll = previousList ? previousList.scrollTop : 0;
    // 这个格子下面马上整个重建：旧条目的 mouseleave 不会再来，先把提示收掉
    thumbHideInside(doc, cell);
    while (cell.firstChild) cell.removeChild(cell.firstChild);

    var list = doc.createElement("div");
    list.className = "stockloc-loc-list";
    if (slots.length) {
      for (var si = 0; si < slots.length; si++) {
        var slot = slots[si];
        var item = doc.createElement("span");
        item.className = "stockloc-loc-item";
        if (info.matched) {
          var pick = doc.createElement("input");
          pick.type = "checkbox";
          pick.className = "stockloc-pick";
          pick.checked = !!picked && picked[0] === slot.box &&
            picked[1] === slot.row && picked[2] === slot.col;
          pick.title = "已焊接：勾选就从该库位扣这一行的用量，取消勾选恢复";
          bindPick(pick, info.token, slot);
          item.appendChild(pick);
        }
        var itemText = doc.createElement("span");
        itemText.className = "stockloc-loc-text";
        itemText.textContent = slot.text;
        itemText.style.color = info.matched ? "#2f6fed" : "#c62828";
        itemText.style.cursor = info.matched ? "pointer" : "default";
        if (info.matched) {
          bindLocate(itemText, slot);
          bindThumb(itemText, doc, slotThumb(slot, slot.tip), true);
        }
        item.appendChild(itemText);
        list.appendChild(item);
      }
      // 有缩略图的格子和行都不留 title：浏览器会顺着祖先找到最近的非空 title 再弹一个原生框
      clearTitle(tr);
      clearTitle(cell);
    } else {
      var markItem = doc.createElement("span");
      markItem.className = "stockloc-loc-item";
      if (info && info.token) {
        // 元件库没有对应元件：留一个自己的框，只表示「这颗焊了」，不碰库存
        var mark = doc.createElement("input");
        mark.type = "checkbox";
        mark.className = "stockloc-weld";
        mark.checked = !!info.welded;
        mark.title = "已焊接：元件库没有对应元件，勾选只标记这一行焊了，不扣库存";
        bindWeld(mark, info.token);
        markItem.appendChild(mark);
      }
      var sugg = (info && info.suggestions) ? info.suggestions : [];
      if (sugg.length) {
        // 没匹配上但有相近库存：列出来给用户点，点了才算这一行用这个库位
        var sugHead = doc.createElement("span");
        sugHead.className = "stockloc-loc-text";
        sugHead.textContent = "候选：";
        sugHead.style.color = "#8b6b1f";
        markItem.appendChild(sugHead);
        list.appendChild(markItem);
        for (var gi = 0; gi < sugg.length; gi++) {
          var sug = sugg[gi];
          var sugItem = doc.createElement("span");
          sugItem.className = "stockloc-loc-item stockloc-sug";
          var sugLink = doc.createElement("span");
          sugLink.className = "stockloc-loc-text";
          sugLink.textContent = sug.text;
          sugLink.style.color = "#a86400";
          sugLink.style.cursor = "pointer";
          // 原来这些都挂在原生 title 上，和缩略图提示同时出现就是两个框；现在并进 caption
          bindUse(sugLink, doc, info.token, sug);
          bindThumb(sugLink, doc, slotThumb(
            sug, sug.tip,
            (sug.why ? sug.why + "\n" : "") +
            "点一下＝这一行就用这个库位（不扣库存，勾选才扣）"
          ), true);
          sugItem.appendChild(sugLink);
          list.appendChild(sugItem);
        }
        var sugNote = doc.createElement("span");
        sugNote.className = "stockloc-sug-note";
        sugNote.textContent = "仅供参考，点一下确认";
        list.appendChild(sugNote);
        // 候选条目有缩略图提示：td 是它的祖先，留着 title 浏览器还会顺着祖先再弹一个；
        // 「仅供参考」已经写在 sugNote 和说明的最后一行里
        clearTitle(cell);
        clearTitle(tr);
        unbindThumb(cell);
      } else {
        var none = doc.createElement("span");
        none.className = "stockloc-loc-text";
        none.textContent = "—";
        none.style.color = "#8b95a7";
        markItem.appendChild(none);
        list.appendChild(markItem);
        // 这一格没有缩略图提示，原生 title 独占一个框，不会双弹
        cell.title = "没有匹配到本机库位";
        clearTitle(tr);
        unbindThumb(cell);
      }
    }
    cell.appendChild(list);
    if (previousScroll) list.scrollTop = previousScroll;

    if (qty) {
      var qtyLine = doc.createElement("span");
      qtyLine.className = "stockloc-qty";
      qtyLine.textContent = "用量 " + qty;
      cell.appendChild(qtyLine);
    }
  }
  var byKey = {};
  var byRef = {};
  for (var i = 0; i < entries.length; i++) {
    var entry = entries[i];
    if (entry.key) byKey[entry.key] = entry;
    for (var j = 0; j < (entry.refs || []).length; j++) {
      var ref = String(entry.refs[j] || "").toUpperCase();
      if (ref && !(ref in byRef)) byRef[ref] = entry;
    }
  }
  var wins = frames();
  for (var wi = 0; wi < wins.length; wi++) {
    var w = wins[wi], doc;
    try { doc = w.document; } catch (e) { continue; }
    var nativeBody = doc.getElementById("founded");
    if (nativeBody) {
      var nstyle = doc.getElementById("stockloc-native-style");
      if (!nstyle) {
        nstyle = doc.createElement("style");
        nstyle.id = "stockloc-native-style";
        (doc.head || doc.documentElement).appendChild(nstyle);
      }
      // 列宽由 colLayout() 写满 <col> 接管（见上面「列宽接管」），这里只管
      // 单元格的溢出、粘性首列和行高对齐。别写 width:100%：它会把表撑成容器宽，
      // 再和固定列宽打架。
      var nativeCss =
          "#resizeTable,#founded{min-width:0!important;}" +
          "#resizeTable th,#founded td{min-width:0!important;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}" +
          // 首列固定：横向滚动时「元件位置」一直贴在左边；背景要写死，不然下面几列的字会透上来
          "th.stockloc-loc{position:sticky!important;left:0;z-index:5;background:#f2f2f2!important;" +
          "box-sizing:border-box;height:22px;line-height:22px;padding:0 10px!important;" +
          "font-weight:600;color:#333;white-space:nowrap!important;overflow:hidden!important;" +
          "text-overflow:ellipsis!important;box-shadow:1px 0 0 #dfe4ee;}" +
          "td.stockloc-loc{position:sticky!important;left:0;z-index:4;background:#fff!important;" +
          "box-sizing:border-box;padding:0 10px!important;font-size:10px;vertical-align:middle;" +
          "white-space:normal!important;overflow:hidden!important;overflow-wrap:anywhere;" +
          "box-shadow:1px 0 0 #eef1f6;}" +
          ".stockloc-grip{position:absolute;top:0;right:0;width:6px;height:100%;" +
          "cursor:col-resize;z-index:6;}" +
          ".stockloc-grip::after{content:'';position:absolute;top:6px;bottom:6px;right:1px;" +
          "width:1px;background:#c9d2e3;}" +
          ".stockloc-grip:hover::after,.stockloc-grip-drag::after{background:#2f6fed;width:2px;}" +
          // 行高不跟着库位条数涨：列表在格子里自己滚
          ".stockloc-loc-list{max-height:52px;overflow-y:auto;overflow-x:hidden;}" +
          ".stockloc-loc-item{display:flex;align-items:flex-start;gap:4px;max-width:100%;" +
          "white-space:normal;overflow-wrap:anywhere;word-break:break-word;line-height:1.3;" +
          "font-size:10px;font-weight:600;}" +
          ".stockloc-loc-item:hover{text-decoration:underline;}" +
          ".stockloc-loc-text{flex:1 1 auto;min-width:0;overflow-wrap:anywhere;word-break:break-word;}" +
          // 有库位：绿色＝已焊接并从这个库位扣用量
          "input.stockloc-pick{flex:0 0 auto;appearance:none;-webkit-appearance:none;box-sizing:border-box;" +
          "width:11px;height:11px;margin:1px 0 0 0;padding:0;border:1px solid #939db0;" +
          "border-radius:2px;background:#fff;cursor:pointer;position:relative;}" +
          "input.stockloc-pick:hover{border-color:#2f6fed;}" +
          "input.stockloc-pick:checked{background:#00b84f;border-color:#00b84f;}" +
          "input.stockloc-pick:checked::after{content:'';position:absolute;left:2.5px;top:0.5px;" +
          "width:3px;height:6px;border:solid #fff;border-width:0 1.5px 1.5px 0;" +
          "transform:rotate(45deg);}" +
          // 没有库位：琥珀色＝只表示已焊接，不扣库存
          "input.stockloc-weld{flex:0 0 auto;appearance:none;-webkit-appearance:none;box-sizing:border-box;" +
          "width:11px;height:11px;margin:1px 0 0 0;padding:0;border:1px solid #d08a00;" +
          "border-radius:2px;background:#fff;cursor:pointer;position:relative;}" +
          "input.stockloc-weld:hover{border-color:#b06f00;}" +
          "input.stockloc-weld:checked{background:#f0a000;border-color:#f0a000;}" +
          "input.stockloc-weld:checked::after{content:'';position:absolute;left:2.5px;top:0.5px;" +
          "width:3px;height:6px;border:solid #fff;border-width:0 1.5px 1.5px 0;" +
          "transform:rotate(45deg);}" +
          "span.stockloc-qty{display:block;max-width:100%;margin-top:2px;font-size:9px;line-height:1.2;" +
          "color:#7a8497;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}" +
          // 候选库位：没匹配上时给相近库存，点一下才认，不计入已定位
          ".stockloc-sug .stockloc-loc-text{font-weight:600;}" +
          ".stockloc-sug-note{display:block;max-width:100%;margin-top:1px;font-size:9px;" +
          "line-height:1.25;color:#b08a3e;white-space:normal;}" +
          // 降级：库位信息塞进「参数」列第二行的小字
          ".stockloc-inline{display:block;margin-top:2px;font-size:9px;line-height:1.25;" +
          "color:#55607a;white-space:normal;overflow-wrap:anywhere;word-break:break-word;" +
          "max-height:40px;overflow:hidden;}" +
          ".stockloc-inline .stockloc-loc-list{max-height:26px;}" +
          ".stockloc-inline .stockloc-loc-item{font-size:9px;font-weight:500;line-height:1.25;}" +
          "td.stockloc-loc{font-weight:600;}";
      if (nstyle.textContent !== nativeCss) nstyle.textContent = nativeCss;
      // 接管列宽：表头表 #resizeTable 和表体表 #founded 写同一份 <col>
      var layout = colLayout(doc, COLW);
      var inlineMode = !!(layout && layout.degraded);
      var inlineParam = inlineMode ? headIndexByName(doc, "参数") : -1;
      var nativeHeads = [];
      var qtyIndex = -1;
      var topIndex = -1;
      var bottomIndex = -1;
      var nativeTables = doc.querySelectorAll("table");
      for (var hi = 0; hi < nativeTables.length; hi++) {
        var ht = nativeTables[hi];
        var hths = ht.querySelectorAll("thead th");
        if (ht.id === "resizeTable" || hths.length === 8) {
          var htxt = ht.innerText || ht.textContent || "";
          if (ht.id === "resizeTable" || htxt.indexOf("顶层位号") >= 0) nativeHeads.push(ht);
        }
      }
      for (var hh = 0; hh < nativeHeads.length; hh++) {
        var hrow = nativeHeads[hh].querySelector("thead tr") || nativeHeads[hh].querySelector("tr");
        if (!hrow) continue;
        qtyIndex = hrow.children.length - 1;
        for (var hci = 0; hci < hrow.children.length; hci++) {
          if (clean(hrow.children[hci].innerText || hrow.children[hci].textContent) === "用量") {
            qtyIndex = hci;
            hrow.children[hci].classList.add("stockloc-native-qty");
            break;
          }
        }
        var nhead = inlineMode ? null : hrow.querySelector("th.stockloc-loc");
        if (!inlineMode && !nhead) {
          nhead = doc.createElement("th");
          nhead.className = "stockloc-loc";
          nhead.textContent = "元件位置";
          nhead.title = "本机元件位置和盒子；双击跳到库位图";
          hrow.insertBefore(nhead, hrow.children[1] || null);
        }
        if (nhead) bindGrip(doc, nhead, layout);
        topIndex = -1;
        bottomIndex = -1;
        for (var hci2 = 0; hci2 < hrow.children.length; hci2++) {
          var hname = clean(hrow.children[hci2].innerText || hrow.children[hci2].textContent);
          if (hname === "顶层位号") topIndex = hci2;
          if (hname === "底层位号") bottomIndex = hci2;
        }
        var topHead = topIndex >= 0 ? hrow.children[topIndex] : null;
        var bottomHead = bottomIndex >= 0 ? hrow.children[bottomIndex] : null;
        var headCount = hrow.children.length;
        var headsAtEnd = topHead && bottomHead &&
          hrow.children[headCount - 2] === topHead &&
          hrow.children[headCount - 1] === bottomHead;
        if (!headsAtEnd) {
          if (topHead) hrow.appendChild(topHead);
          if (bottomHead) hrow.appendChild(bottomHead);
        }
      }
      var nrows = nativeBody.querySelectorAll("tr");
      for (var nri = 0; nri < nrows.length; nri++) {
        var ntr = nrows[nri];
        var ncells = Array.prototype.filter.call(ntr.children, function (c) { return !ours(c); });
        if (!ncells.length) continue;
        var nkey = ncells.map(cellText).join("\u0001");
        var ninfo = byKey[nkey];
        if (!ninfo) {
          var njoined = " " + ncells.map(cellText).join(" ").toUpperCase() + " ";
          for (var nref in byRef) {
            var nsafe = nref.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
            var nre = new RegExp("(^|[^A-Z0-9])" + nsafe + "($|[^A-Z0-9])");
            if (nre.test(njoined)) { ninfo = byRef[nref]; break; }
          }
        }
        var qtyCell = qtyIndex >= 0 ? ntr.children[qtyIndex] : null;
        var qtyRaw = qtyCell ? cellText(qtyCell) : "";
        var qtyMatch = qtyRaw.match(/(\d+)/);
        if (qtyCell && !qtyCell.classList.contains("stockloc-native-qty")) {
          qtyCell.classList.add("stockloc-native-qty");
        }

        var rowToken = ninfo ? (ninfo.token || "") : "";
        if (ntr.getAttribute("data-stockloc-token") !== rowToken) {
          ntr.setAttribute("data-stockloc-token", rowToken);
        }
        var rowNeed = ninfo ? String(ninfo.need || 0) : "";
        if (ntr.getAttribute("data-stockloc-need") !== rowNeed) {
          ntr.setAttribute("data-stockloc-need", rowNeed);
        }
        var rowQty = qtyMatch ? qtyMatch[1] : "";
        if (ntr.getAttribute("data-stockloc-qty") !== rowQty) {
          ntr.setAttribute("data-stockloc-qty", rowQty);
        }

        var locCell = inlineMode ? null : ntr.querySelector("td.stockloc-loc");
        if (!inlineMode && !locCell) {
          locCell = doc.createElement("td");
          locCell.className = "stockloc-loc";
          ntr.insertBefore(locCell, ntr.children[1] || null);
        }
        var inlineCell = null;
        if (inlineMode) {
          // 降级：库位信息写进「参数」列的第二行小字
          inlineCell = ntr.querySelector("span.stockloc-inline");
          if (!inlineCell) {
            var paramCell = inlineParam >= 0 ? ntr.children[inlineParam] : null;
            if (paramCell) {
              inlineCell = doc.createElement("span");
              inlineCell.className = "stockloc-loc stockloc-inline";
              paramCell.appendChild(inlineCell);
            }
          }
        }
        var cell = locCell || inlineCell;

        var topCell = topIndex >= 0 ? ntr.children[topIndex] : null;
        var bottomCell = bottomIndex >= 0 ? ntr.children[bottomIndex] : null;
        var rowCount = ntr.children.length;
        var rowAtEnd = topCell && bottomCell &&
          ntr.children[rowCount - 2] === topCell &&
          ntr.children[rowCount - 1] === bottomCell;
        if (!rowAtEnd) {
          if (topCell) ntr.appendChild(topCell);
          if (bottomCell) ntr.appendChild(bottomCell);
        }

        var slots = (ninfo && ninfo.slots) ? ninfo.slots : [];
        var suggestions = (ninfo && ninfo.suggestions) ? ninfo.suggestions : [];
        var picked = (ninfo && ninfo.picked && ninfo.picked.length === 3)
          ? ninfo.picked : null;
        var pickSig = picked ? picked.join(",") : "";
        var slotSig = "";
        for (var ssi = 0; ssi < slots.length; ssi++) {
          slotSig += (ssi ? "\u001f" : "") + (slots[ssi].text || "") +
            "|" + (slots[ssi].box || 0) + "|" + (slots[ssi].row || 0) +
            "|" + (slots[ssi].col || 0);
        }
        var sugSig = "";
        for (var sgi = 0; sgi < suggestions.length; sgi++) {
          sugSig += (sgi ? "\u001f" : "") + (suggestions[sgi].text || "") +
            "|" + (suggestions[sgi].box || 0) + "|" + (suggestions[sgi].row || 0) +
            "|" + (suggestions[sgi].col || 0) + "|" + (suggestions[sgi].why || "");
        }
        var locSig = slotSig + "\u001e" + (qtyMatch ? qtyMatch[1] : "") + "\u001e" +
          (ninfo && ninfo.matched ? "1" : "0") + "\u001e" + pickSig + "\u001e" +
          (ninfo && ninfo.welded ? "1" : "0") + "\u001e" + sugSig;
        if (cell && cell.getAttribute("data-stockloc-sig") !== locSig) {
          renderLoc(doc, cell, ntr, ninfo || { token: rowToken }, slots, picked,
            qtyMatch ? qtyMatch[1] : "");
          cell.setAttribute("data-stockloc-sig", locSig);
        }
      }
      hideNativeWeld(doc, nativeBody);
      return doc.__stocklocInline ? "inline" : true;
    }
    var table = findTable(doc);
    if (!table) continue;
    table.classList.add("stockloc-target");
    if (!doc.getElementById("stockloc-style")) {
      var style = doc.createElement("style");
      style.id = "stockloc-style";
      style.textContent =
        "table.stockloc-target .stockloc-loc{min-width:150px;max-width:240px;" +
        "white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-size:12px;}" +
        "table.stockloc-target th.stockloc-loc{color:#55607a;font-weight:600;}";
      (doc.head || doc.documentElement).appendChild(style);
    }
    var headerRow = table.querySelector("thead tr") || table.querySelector("tr");
    if (!headerRow) continue;
    var locHead = headerRow.querySelector(".stockloc-loc");
    if (!locHead) {
      locHead = doc.createElement(
        headerRow.children[0] && headerRow.children[0].tagName === "TH" ? "th" : "td"
      );
      locHead.className = "stockloc-loc";
      locHead.textContent = "元件位置";
      locHead.title = "本机元件位置；双击跳到库位图";
      headerRow.appendChild(locHead);
    }
    var body = table.querySelectorAll("tbody tr");
    var rows = body.length
      ? Array.prototype.slice.call(body)
      : Array.prototype.slice.call(table.querySelectorAll("tr"));
    for (var ri = 0; ri < rows.length; ri++) {
      var tr = rows[ri];
      if (tr === headerRow) continue;
      var cells = Array.prototype.filter.call(tr.children, function (c) { return !ours(c); });
      if (!cells.length) continue;
      var key = cells.map(text).join("\u0001");
      var info = byKey[key];
      if (!info) {
        var joined = " " + cells.map(text).join(" ").toUpperCase() + " ";
        for (var ref in byRef) {
          var safe = ref.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
          var re = new RegExp("(^|[^A-Z0-9])" + safe + "($|[^A-Z0-9])");
          if (re.test(joined)) { info = byRef[ref]; break; }
        }
      }
      var td = tr.querySelector(".stockloc-loc");
      if (!td) {
        td = doc.createElement("td");
        td.className = "stockloc-loc";
        tr.appendChild(td);
      }
      if (info) {
        if (!info.matched && info.suggestions && info.suggestions.length) {
          // 没匹配上但有候选：顺手把候选列在这格里，点一下才算认了这个库位
          while (td.firstChild) td.removeChild(td.firstChild);
          var sugHead = doc.createElement("span");
          sugHead.textContent = "候选：";
          sugHead.style.color = "#8b6b1f";
          td.appendChild(sugHead);
          for (var gi = 0; gi < info.suggestions.length; gi++) {
            var sug = info.suggestions[gi];
            var sugLink = doc.createElement("span");
            sugLink.textContent = " " + sug.text;
            sugLink.style.color = "#a86400";
            sugLink.style.cursor = "pointer";
            // 这条降级路径没有缩略图提示，原生 title 独占一个框，不会双弹
            sugLink.title = (sug.tip ? sug.tip + "\n" : "") +
              (sug.why ? sug.why + "\n" : "") +
              "点一下＝这一行就用这个库位（不扣库存，勾选才扣）";
            bindUse(sugLink, doc, info.token, sug);
            td.appendChild(sugLink);
          }
          var sugNote = doc.createElement("span");
          sugNote.textContent = "（仅供参考）";
          sugNote.style.color = "#b08a3e";
          td.appendChild(sugNote);
          // 候选条目自己没有缩略图，这一格的原生 title 不会和谁抢
          td.title = "没有匹配到本机库位；候选仅供参考";
          td.style.color = "#c62828";
          td.style.cursor = "default";
          td.ondblclick = null;
          unbindThumb(td);
          continue;
        }
        td.textContent = info.text;
        td.style.color = info.matched ? "#2f6fed" : "#c62828";
        td.style.cursor = info.matched ? "pointer" : "default";
        if (info.matched) {
          // 这一格挂了缩略图提示：原生 title 必须删掉，不然两个框一起弹
          clearTitle(td);
          bindThumb(td, doc, slotThumb(info.slots[0], info.tip), true);
          td.ondblclick = (function (data) {
            return function (event) {
              event.preventDefault();
              event.stopPropagation();
              var tries = 0;
              (function go() {
                var api = null;
                try {
                  api = window.stockloc || (window.top && window.top.stockloc);
                } catch (e) {}
                if (api) { api.locate(data.box, data.row, data.col); return; }
                if (++tries < 10) setTimeout(go, 200);
              })();
            };
          })(info);
        } else {
          td.title = info.tip + "\n双击跳到库位图";
          unbindThumb(td);
          td.ondblclick = null;
        }
      } else {
        td.textContent = "—";
        td.title = "没有匹配到本机库位";
        td.style.color = "#8b95a7";
        td.style.cursor = "default";
        td.ondblclick = null;
        unbindThumb(td);
      }
    }
    return true;
  }
  return false;
})(__ENTRIES__)
"""

WELDED_JS = r"""
(function (payload) {
  function clean(s) { return (s || "").replace(/\s+/g, " ").trim(); }
  function ours(c) { return !!(c && c.classList && c.classList.contains("stockloc-loc")); }
  function cellText(c) {
    var clone = c.cloneNode(true);
    var badges = clone.querySelectorAll(".stockloc-loc,.stockloc-qty");
    for (var bi = 0; bi < badges.length; bi++) {
      if (badges[bi].parentNode) badges[bi].parentNode.removeChild(badges[bi]);
    }
    return clean(clone.innerText || clone.textContent);
  }
  function docs() {
    var list = [document];
    var nodes = document.querySelectorAll("iframe");
    for (var i = 0; i < nodes.length; i++) {
      try { if (nodes[i].contentDocument) list.push(nodes[i].contentDocument); } catch (e) {}
    }
    return list;
  }
  var wanted = {};
  for (var i = 0; i < payload.keys.length; i++) {
    if (payload.keys[i]) wanted[payload.keys[i]] = true;
  }
  var want = !!payload.checked;
  var all = docs();
  for (var di = 0; di < all.length; di++) {
    var body = all[di].getElementById("founded");
    if (!body) continue;
    var trs = body.querySelectorAll("tr");
    for (var ri = 0; ri < trs.length; ri++) {
      var tr = trs[ri];
      var cells = Array.prototype.filter.call(tr.children, function (c) { return !ours(c); });
      if (!cells.length) continue;
      var key = cells.map(cellText).join("\u0001");
      if (!wanted[key]) continue;
      var cb = tr.querySelector(
        "input[type=checkbox]:not(.stockloc-pick):not(.stockloc-weld)"
      );
      if (!cb || !!cb.checked === want) continue;
      // React 受控勾选框点一次就同步重渲染，一次只点一个，由 Python 隔一拍再点下一个
      cb.click();
      return key;
    }
  }
  return "";
})(__PAYLOAD__)
"""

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
    locate: function (box, row, col) {
      window.qtwebview2.api.locate(box, row, col);
    },
    weldPick: function (token, box, row, col, checked, qty) {
      window.qtwebview2.api.weldPick(token, box, row, col, checked, qty);
    },
    weldMark: function (token, checked) {
      window.qtwebview2.api.weldMark(token, checked);
    },
    weldUse: function (token, box, row, col) {
      window.qtwebview2.api.weldUse(token, box, row, col);
    },
    colWidth: function (width) {
      window.qtwebview2.api.colWidth(width);
    }
  };
  return true;
})()
"""

AUTO_3D_JS = r"""
(function () {
  var all = Array.prototype.slice.call(document.querySelectorAll("div,button,a,span"));
  var button = all.find(function (el) {
    return (el.innerText || "").trim() === "3D" && el.offsetParent !== null;
  });
  if (button) {
    button.click();
    return true;
  }
  return false;
})()
"""


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, _format, *_args):
        return


class _PageHandler(_QuietHandler):
    """静态文件加 /stockloc/thumb 盒子缩略图。"""

    def __init__(self, *args, thumbs=None, **kwargs):
        self._thumbs = thumbs
        super().__init__(*args, **kwargs)

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/stockloc/thumb":
            self._serve_thumb(parsed.query)
            return
        super().do_GET()

    def _serve_thumb(self, query: str) -> None:
        hit = parse_thumb_query(query)
        data = self._thumbs(*hit) if hit and self._thumbs is not None else None
        if data:
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        else:
            self.send_error(404)


NEXT_CONFIRM_TEXT = (
    "将清空本板所有勾选记录；已扣减的库存保留（视为已用掉）。"
    "如需退回库存，请先取消勾选，或在「变动记录」页撤销"
)

FOOTER_TEXT = (
    "每行最前面的框＝已焊接；有库位的框同时从该库位扣用量；没有库位的行只有已焊标记、不扣库存。"
    "同一行只认一个库位，取消勾选恢复（库存可为负）。"
    "没匹配上的行，「元件位置」里会列出 1~3 个相近库存当候选（标「仅供参考」），"
    "点一下才认这个库位，只改去哪拿料、不扣库存；勾选「已焊接」才扣。"
    "候选不会因为名字像就自动用，同系列不同电流/电压/封装的货仍需自己确认。"
    "立创原生的「已焊接」列已经藏起来，它的「隐藏已焊接 / 仅显示已焊接」和 3D 高亮都跟着我们的框走。"
    "双击库位跳到库位图；鼠标停在某个库位上才会浮出盒子缩略图，只高亮这一个格位，"
    "图下显示它的详情（名称、封装、耐压、立创编号等），多个库位各自独立。"
    "「元件位置」列宽可以拖表头右缘改，双击那一小条恢复默认，宽度会记住。"
    "勾选进度按板子记在数据库同目录的 weld_state.json 里，重开程序或重载后自动恢复，"
    "不会重复扣库存；「开始下一块板」清空本板勾选，已扣的库存保留。"
    "3D 绘图默认走 GPU。"
)

EMPTY_TEXT = (
    "在「立创在线」页里用嘉立创网页编辑器扫码登录、打开 PCB，"
    "再打开它的焊接辅助工具，点「导出 → 离线 Html」；"
    "程序会自动接收下载的 HTML，在焊接页的「已焊接」旁显示「元件位置」列后打开。\n\n"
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

# 「元件位置」列宽：默认 260，用户拖表头手柄时改，存在 QSettings("stockloc","weld")/col_width
COL_WIDTH_DEFAULT = 260
COL_WIDTH_MIN = 120
COL_WIDTH_MAX = 720

INLINE_FOOTER_TEXT = (
    "立创表格的列宽改不动（它每次重渲染都盖回来），已把库位信息改放到「参数」列第二行的小字里；"
    "勾选框和「用量」照旧可用。"
)


def clamp_col_width(value) -> int:
    """列宽夹到可用范围；读不出数字时回默认值。"""
    try:
        width = int(round(float(value)))
    except (TypeError, ValueError):
        return COL_WIDTH_DEFAULT
    return max(COL_WIDTH_MIN, min(COL_WIDTH_MAX, width))


def col_width_plan(native, width, weld_index: int = 0) -> list[int]:
    """立创原生列宽 → 注入后的完整列宽表（顺序与 DOM 一致）。

    立创的 BOM 表是 table-layout:fixed + 自己的 <colgroup>；我们插了一列就必须
    自己写满 <col>，否则 N+1 个单元格去分 N 个 <col>：整排左移一格、最后一列被挤出表外。
    规则（注入的 JS 里是同一份）：被藏起来的原生「已焊接」列宽 0，我们的列紧跟
    其后，其余原生列沿用原宽度。列数恒为 len(native)+1，宽度和就是表宽。
    """
    widths = [max(0, int(w)) for w in native]
    if not widths:
        return [clamp_col_width(width)]
    plan = list(widths)
    plan[weld_index] = 0
    plan.insert(weld_index + 1, clamp_col_width(width))
    return plan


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


class WeldBridge(QObject):
    def __init__(self, page: "WeldPage"):
        super().__init__(page)
        self.page = page

    @Slot(int, int, int)
    def locate(self, box_id: int, row: int, col: int) -> None:
        self.page.locateRequested.emit(int(box_id), int(row), int(col))

    @Slot(str, int, int, int, bool, float)
    def weldPick(
        self, token: str, box_id: int, row: int, col: int, checked: bool, qty: float
    ) -> None:
        self.page.set_slot_pick(
            token, int(box_id), int(row), int(col), bool(checked), float(qty)
        )

    @Slot(str, bool)
    def weldMark(self, token: str, checked: bool) -> None:
        self.page.set_weld_mark(token, bool(checked))

    @Slot(str, int, int, int)
    def weldUse(self, token: str, box_id: int, row: int, col: int) -> None:
        self.page.use_suggested_slot(token, int(box_id), int(row), int(col))

    @Slot(int)
    def colWidth(self, width: int) -> None:
        """焊接页拖「元件位置」表头手柄后，把列宽存到 PC 端设置里。"""
        self.page.set_col_width(int(width))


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
        self._loaded_once = False
        self._inject_fail = 0
        self._settings = QSettings("stockloc", "weld")
        self._last_path = self._settings.value("html", "", str)
        self._col_width = clamp_col_width(self._settings.value("col_width", COL_WIDTH_DEFAULT))
        self._httpd: http.server.ThreadingHTTPServer | None = None
        self._http_thread: threading.Thread | None = None
        self._thumbs: ThumbService | None = None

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

        self.summary = QLabel("还没有读取 BOM")
        self.summary.setObjectName("summary")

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
        top.addStretch(1)
        top.addWidget(self.summary)
        top.addWidget(self.status)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._make_empty())

        self.footer = QLabel(FOOTER_TEXT)
        self.footer.setObjectName("hint")
        self.footer.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)
        layout.addLayout(top)
        layout.addWidget(self.stack, 1)
        layout.addWidget(self.footer)

        self._timer = QTimer(self)
        self._timer.setInterval(2000)
        self._timer.timeout.connect(self._scrape)

        self._3d_timer = QTimer(self)
        self._3d_timer.setInterval(2000)
        self._3d_timer.timeout.connect(self._try_3d)
        self._3d_tries = 0

        self.refresh_stock()

    # ---------------- 空状态 ----------------
    def _make_empty(self) -> QWidget:
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(30, 30, 30, 30)
        layout.setSpacing(14)
        layout.addStretch(1)

        title = QLabel("焊接辅助")
        title.setObjectName("section")
        title.setAlignment(Qt.AlignCenter)

        self.empty_hint = QLabel(NO_WEB_TEXT if not HAVE_WEBVIEW else EMPTY_TEXT)
        self.empty_hint.setObjectName("hint")
        self.empty_hint.setWordWrap(True)
        self.empty_hint.setAlignment(Qt.AlignCenter)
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
        layout.addWidget(self.empty_hint, 0, Qt.AlignHCenter)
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
        if self._thumbs is not None:
            self._thumbs.close()
            self._thumbs = None

    def _load_via_http(self, file: Path) -> QUrl | None:
        """用本机临时 HTTP 服务加载 HTML；file:// 会阻止页面 fetch，3D 预览会黑。"""
        self._stop_http()
        self._thumbs = ThumbService(self.store.path)
        handler = partial(_PageHandler, directory=str(file.parent), thumbs=self._thumbs.png)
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
            self._3d_timer.stop()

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
        self.summary.setText("正在读取 BOM…")
        self.file_label.setText(
            self.file_label.fontMetrics().elidedText(
                file.name, Qt.ElideMiddle, self.file_label.maximumWidth() - 8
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
            self.summary.setText("正在读取 BOM…")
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
        self._load_note = ""
        self._board_key = ""
        self._inject_fail = 0

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._loaded_once:
            return
        self._loaded_once = True
        if self._last_path and Path(self._last_path).is_file():
            QTimer.singleShot(0, lambda: self.open_path(self._last_path))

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
                    "locate": self._bridge.locate,
                    "weldPick": self._bridge.weldPick,
                    "weldMark": self._bridge.weldMark,
                    "weldUse": self._bridge.weldUse,
                    "colWidth": self._bridge.colWidth,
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
        QTimer.singleShot(800, self._scrape)
        self._3d_tries = 0
        self._3d_timer.start()

    # ---------------- 抓取与注入 ----------------
    def _scrape(self) -> None:
        if self._web is None or not self._path or self._scraping:
            return
        self._scraping = True
        gen = self._gen
        self._run_js(SCRAPE_JS, lambda result: self._scrape_done(gen, result))

    def _scrape_done(self, gen: int, result) -> None:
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
        self._update_summary()
        self._inject()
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
        if not any(self._row_token(item) == token for item in self._rows):
            return
        self._load_note = ""
        if checked:
            self._welded.add(token)
        else:
            self._welded.discard(token)
        self._save_board()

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
        self._update_summary()
        self._inject()
        self._set_status(
            f"已把这一行改认 {slot.pn} · {slot.box} {slot.label}"
            "（未扣库存，勾选「已焊接」才扣）"
        )

    def _welded_keys(self) -> list[str]:
        """已焊接的行在立创表格里的行内容 key，用来点原生勾选框。"""
        return [row.key for row in self._rows if self._row_token(row) in self._welded]

    def _restore_welded(self) -> None:
        """注入完成后，把这块板上次勾的「已焊接」点回去，让立创自己划线。"""
        if self._native_ready:
            return
        keys = self._welded_keys()
        if not keys:
            self._native_ready = True
            return
        # 页面刚起来时立创还在初始化，点早了会被它自己弹回去，稍等一下再点
        gen = self._gen
        QTimer.singleShot(600, lambda: self._apply_welded(keys, True, gen))

    def _apply_welded(self, keys: list[str], checked: bool, gen: int | None = None) -> None:
        """按行内容把立创原生勾选框点成想要的状态，一次点一个、点完再补。"""
        gen = self._gen if gen is None else gen
        if gen != self._gen:
            return
        if self._web is None or not keys:
            self._native_ready = True
            return
        self._welded_try({key: 0 for key in keys}, bool(checked), gen)

    def _welded_try(self, pending: dict[str, int], checked: bool, gen: int) -> None:
        if gen != self._gen:
            return
        if self._web is None or not pending:
            self._native_ready = True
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
        welded_keys = self._welded_keys()
        self._solder_state.clear()
        self._welded.clear()
        self._load_note = ""
        self._state.drop(self._board_key)
        self._native_ready = False
        self._apply_welded(welded_keys, False)
        self._inject()
        self._set_status(
            f"已为下一块板做好准备（库存保持已扣 {fmt_qty(used)} 件）"
        )

    def _ask_next_board(self) -> bool:
        answer = QMessageBox.question(
            self,
            "开始下一块板",
            NEXT_CONFIRM_TEXT,
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        return answer == QMessageBox.Yes

    def _update_summary(self) -> None:
        total = len(self._rows)
        if not total:
            self.summary.setText("还没有读取 BOM")
            return
        located = sum(1 for row in self._rows if row.slots)
        text = f"BOM {total} 项 · 已定位 {located} 项"
        if total > located:
            text += f" · 未定位 {total - located} 项"
        self.summary.setText(text)

    def _inject(self) -> None:
        if self._web is None:
            return
        entries = []
        for row in self._rows:
            token = self._row_token(row)
            first = row.slots[0] if row.slots else None
            picked = [
                [key[1], key[2], key[3]]
                for key in self._solder_state
                if key[0] == token
            ]
            entries.append(
                {
                    "key": row.key,
                    "token": token,
                    "need": row.need,
                    "refs": row.refs,
                    "text": row.location_text,
                    "tip": self._row_tip(row),
                    "matched": bool(first),
                    "welded": token in self._welded,
                    "picked": picked[0] if picked else [],
                    "box": first.box_id if first else 0,
                    "row": first.row if first else 0,
                    "col": first.col if first else 0,
                    "slots": [
                        {
                            "text": f"{slot.label} · {slot.box}",
                            "box": slot.box_id,
                            "row": slot.row,
                            "col": slot.col,
                            "qty": slot.qty,
                            "tip": self._row_tip(row, slot),
                        }
                        for slot in row.slots
                    ],
                    # 候选只给用户点，不写进 slots：不改变「已定位」，也不触发扣库存
                    "suggestions": [
                        {
                            "text": f"{slot.pn} · {slot.box} {slot.label}",
                            "box": slot.box_id,
                            "row": slot.row,
                            "col": slot.col,
                            "qty": slot.qty,
                            "score": round(score, 2),
                            "why": why,
                            "tip": self._row_tip(row, slot),
                        }
                        for slot, score, why in row.suggestions
                    ],
                }
            )
        js = INJECT_JS.replace(
            "__ENTRIES__", json.dumps(entries, ensure_ascii=True)
        ).replace("__COLW__", str(self._col_width))
        gen = self._gen
        self._run_js(js, lambda ok: self._inject_done(gen, ok))

    def _inject_done(self, gen: int, ok) -> None:
        if gen != self._gen:
            # 换板/重载后才回来的旧回调：别拿旧的勾选状态去点原生框
            return
        if ok == "inline":
            # 立创不让我们接管列宽：库位信息降到「参数」列第二行小字
            self._inject_fail = 0
            self.footer.setText(INLINE_FOOTER_TEXT)
            self._restore_welded()
            return
        if ok:
            self._inject_fail = 0
            self.footer.setText(FOOTER_TEXT)
            self._restore_welded()
            return
        self._inject_fail += 1
        if self._inject_fail >= 3:
            self.footer.setText(
                "没有找到 BOM 表，元件位置列无法注入；"
                "请确认打开的 HTML 里左侧有 BOM 列表。"
            )

    def set_col_width(self, width: int) -> None:
        """保存「元件位置」列宽（拖表头手柄 / 双击恢复默认时由页面回调）。"""
        self._col_width = clamp_col_width(width)
        self._settings.setValue("col_width", self._col_width)

    def set_slot_pick(
        self,
        token: str,
        box_id: int,
        row: int,
        col: int,
        checked: bool,
        qty: float = 0.0,
    ) -> None:
        """勾选「元件位置」里某个库位：这一行的用量从这个库位扣；取消勾选精确恢复。"""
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
                return
            need = float(qty) if qty and qty > 0 else float(row_obj.need)
            if need <= 0:
                self.status.setText("这一行没有用量，未扣库存")
                return
            state = self.store.slot_state(box_id, row, col)
            if state is None:
                self.status.setText("这个库位已经空了，未扣库存")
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
            return

        amount = self._restore_soldered(key)
        if not amount:
            return
        self.status.setText(
            f"已恢复 {self._slot_text(row_obj, box_id, row, col)} 库存 "
            f"{fmt_qty(amount)}"
        )
        self.stockChanged.emit()
        self._save_board()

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
        self._update_summary()
        self._inject()

    def _row_tip(self, row: WeldRow, slot=None) -> str:
        lines = []
        if slot is not None:
            qty = f" ×{fmt_qty(slot.qty)}" if slot.qty is not None else " 数量未知"
            lines.append(f"{slot.label} · {slot.box}{qty}")
            if slot.name:
                lines.append("名称：" + slot.name)
            if slot.spec:
                lines.append("封装：" + slot.spec)
            if slot.voltage:
                lines.append("耐压：" + slot.voltage)
            if slot.lcsc:
                lines.append("立创编号：" + slot.lcsc)
            if slot.note:
                lines.append("备注：" + slot.note)
        lines.append("位号：" + (", ".join(row.refs) if row.refs else "—"))
        lines.append("参数：" + (row.value or "—"))
        if row.model:
            lines.append("型号：" + row.model)
        if row.footprint:
            lines.append("封装（BOM）：" + row.footprint)
        lines.append(f"需求：{row.need} 个")
        lines.append("最前面的方框＝已焊接：勾选就从该库位扣这一行的用量，取消恢复")
        if slot is not None:
            if row.match_note:
                lines.append(row.match_note)
            return "\n".join(lines)
        if row.slots:
            lines.append("库位：")
            for item in row.slots:
                qty = f" ×{fmt_qty(item.qty)}" if item.qty is not None else " 数量未知"
                details = " ".join(
                    text for text in (item.pn, item.spec, item.voltage) if text
                )
                tail = f"（{details}）" if details else ""
                lines.append(f"  {item.label} · {item.box}{qty}{tail}")
            if row.stock_text:
                lines.append("库存合计：" + row.stock_text)
        else:
            lines.append("库位：没有匹配到")
            if row.suggestions:
                lines.append("候选（仅供参考，点一下确认）：")
                for item, score, why in row.suggestions:
                    lines.append(f"  {item.pn} · {item.box} {item.label}（{why}）")
        if row.match_note:
            lines.append(row.match_note)
        return "\n".join(lines)
