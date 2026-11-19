/// 板图：用 WebView 打开用户导入的立创离线 HTML（3D / 简图都是页面自带的）。
///
/// 做四件事，**不往页面里插列、不改 DOM 结构**：
/// 1. 用本机 HTTP 服务把 HTML 喂给 WebView（`file://` 会挡住页面的 fetch/3D 预加载）；
/// 2. 注入一份 `<style id="stockloc-hide">`，把立创自己的顶栏/侧栏/BOM 表全隐藏，
///    只留 `#te` 里的 3D 画布铺满 web view（与电脑端 `stockloc/ui/weld_page.py` 同一套选择器）；
/// 3. 监听页面里的行点击（capture 阶段只读、不拦截），把位号回传给清单；
/// 4. 清单点某行时，滚动到页面那一行并点它自己的行单元格；勾选「已焊」时
///    单向驱动页面里那一行的原生 checkbox（原生事件不回写）。
library;

import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:isolate';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:webview_flutter/webview_flutter.dart';
import 'package:webview_flutter_android/webview_flutter_android.dart';

import '../theme.dart';

/// 探针包：只打点、不做任何优化（`--dart-define=WELD_BASELINE=true`）。
///
/// 「优化前/优化后」用同一份代码量，差别只有这个开关：关掉 gzip、
/// 关掉 dpr 上限（画质 0 = 不改 devicePixelRatio）、关掉空闲暂停。
const bool kWeldBaseline = bool.fromEnvironment('WELD_BASELINE');

/// 打点日志开关（`--dart-define=WELD_PERF=true`）；正式包不打印。
const bool kWeldPerfLog = bool.fromEnvironment('WELD_PERF');

/// 一次 HTTP 发送的记账（t1 = 开始写响应，t2 = 写完）。
class WeldSendStats {
  WeldSendStats({
    required this.began,
    required this.finished,
    required this.bytes,
    required this.gzip,
  });

  final DateTime began;
  final DateTime finished;
  final int bytes;
  final bool gzip;
}

/// 本机环回 HTTP 服务：只服务一份 HTML。
///
/// 电脑端焊接页也是这么做的（`weld_page._load_via_http`）：`file://` 下页面
/// 的 fetch 会被浏览器安全策略挡住，3D 预览会黑屏。
///
/// 文件本身一个字节都不改；只是在**发送时**把「只留 3D」的样式塞进 `<head>`：
/// 立创的 3D 引擎按初始化那一刻的画布尺寸取景，等页面加载完再隐藏侧栏，
/// 画布虽然变大了，板子却还是按「只有 123px 高」的比例画的一小块。
class WeldHtmlServer {
  HttpServer? _server;
  File? _file;

  /// 画质 = `devicePixelRatio` 上限；0 = 不改（探针基线用）。
  double _quality = 0;

  /// 最近一次发送的 t1 / t2 字节数（给加载打点用）。
  WeldSendStats? lastSend;

  /// 只读文件开头这么多字节，用来找 `<head>` 的插入点。
  static const int _probeBytes = 64 * 1024;

  String? get url {
    final server = _server;
    if (server == null) return null;
    return 'http://127.0.0.1:${server.port}/board.html';
  }

  Future<String> start(String path, {double quality = 0}) async {
    await stop();
    _quality = quality;
    final file = File(path);
    _file = file;
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    _server = server;
    server.listen((request) async {
      final response = request.response;
      try {
        if (request.uri.path != '/board.html') {
          response.statusCode = HttpStatus.notFound;
          await response.close();
          return;
        }
        final current = _file;
        if (current == null || !await current.exists()) {
          response.statusCode = HttpStatus.notFound;
          await response.close();
          return;
        }
        response.headers.contentType = ContentType(
          'text',
          'html',
          charset: 'utf-8',
        );
        response.headers.set('Cache-Control', 'no-store');
        // 本机环回：gzip 只是省拷贝/解码，主要还是靠浏览器缓存；探针基线关掉
        final accept = (request.headers.value('accept-encoding') ?? '')
            .toLowerCase();
        await _send(
          response,
          current,
          gzipOk: !kWeldBaseline && accept.contains('gzip'),
        );
        await response.close();
      } catch (_) {
        try {
          await response.close();
        } catch (_) {}
      }
    });
    return url!;
  }

  /// 转发文件，并在 `<head>` 之后插样式 + 渲染脚本（原文件不动）。
  ///
  /// 支持 gzip 的客户端走 `_ensureGzip` 的缓存文件：19MB 的页面只压一次，
  /// 之后每次打开都是直接读那个 1.x MB 的 `.gz`。
  Future<void> _send(
    HttpResponse response,
    File file, {
    required bool gzipOk,
  }) async {
    final began = DateTime.now();
    final length = await file.length();
    final handle = await file.open();
    Uint8List probe;
    try {
      probe = await handle.read(length < _probeBytes ? length : _probeBytes);
    } finally {
      await handle.close();
    }
    final at = _styleInsertOffset(probe);
    if (at == null) {
      // 结构不认识的页面：老老实实原样发，靠加载完成后的运行时注入兜底
      response.contentLength = length;
      await response.addStream(file.openRead());
      lastSend = WeldSendStats(
        began: began,
        finished: DateTime.now(),
        bytes: length,
        gzip: false,
      );
      return;
    }
    final injection = _injection();
    if (gzipOk) {
      final gz = await _ensureGzip(file, at, probe.sublist(0, at), injection);
      final size = await gz.length();
      response.headers.set('Content-Encoding', 'gzip');
      response.headers.set('Vary', 'Accept-Encoding');
      response.contentLength = size;
      await response.addStream(gz.openRead());
      lastSend = WeldSendStats(
        began: began,
        finished: DateTime.now(),
        bytes: size,
        gzip: true,
      );
      return;
    }
    response.contentLength = length + injection.length;
    response.add(probe.sublist(0, at));
    response.add(injection);
    await response.addStream(file.openRead(at));
    lastSend = WeldSendStats(
      began: began,
      finished: DateTime.now(),
      bytes: length + injection.length,
      gzip: false,
    );
  }

  /// 注入的内容：先样式（页面脚本之前就要生效），再渲染脚本（先于页面脚本跑）。
  Uint8List _injection() {
    final cap = kWeldBaseline ? 0.0 : _quality;
    return utf8.encode(
      '<style id="stockloc-hide">$weld3dCss</style>'
      '<script id="stockloc-perf">'
      '${weldPerfJs(dprCap: cap, pause: !kWeldBaseline)}'
      '</script>',
    );
  }

  /// 画质标记：0 = 原始 dpr（探针基线），否则 `q1_5` / `q2_0` / `q3_0`。
  String get _qualityTag => _quality <= 0
      ? 'raw'
      : 'q${_quality.toStringAsFixed(1).replaceAll('.', '_')}';

  /// 压缩结果的磁盘缓存：按 mtime 判断新鲜度，只压一次。
  ///
  /// 压缩放到独立 isolate 里跑：19MB → 4.4MB 在本机要好几秒，放在 UI
  /// isolate 上会把首次打开卡住（实测 t1→t2 从 0.85s 掉到 4.5s）。
  Future<File> _ensureGzip(
    File source,
    int at,
    Uint8List head,
    Uint8List injection,
  ) async {
    final gzPath = '${source.path}.$_qualityTag.stockloc.gz';
    final gz = File(gzPath);
    final srcStat = await source.stat();
    if (await gz.exists()) {
      final st = await gz.stat();
      if (st.size > 0 && !st.modified.isBefore(srcStat.modified)) return gz;
    }
    await Isolate.run(
      () => _compressBoard(
        sourcePath: source.path,
        insertAt: at,
        head: head,
        injection: injection,
        targetPath: gzPath,
      ),
    );
    return gz;
  }

  /// `<head>` 结束的位置；找不到就 null。
  static int? _styleInsertOffset(Uint8List probe) {
    final text = latin1.decode(probe).toLowerCase();
    for (final tag in ['<head', '<html']) {
      final start = text.indexOf(tag);
      if (start < 0) continue;
      final end = text.indexOf('>', start);
      if (end < 0) continue;
      return end + 1;
    }
    return null;
  }

  /// 独立 isolate 里做的实际压缩（只传路径/字节，不传 File）。
  static Future<void> _compressBoard({
    required String sourcePath,
    required int insertAt,
    required Uint8List head,
    required Uint8List injection,
    required String targetPath,
  }) async {
    final source = File(sourcePath);
    final tmp = File('$targetPath.tmp');
    final sink = tmp.openWrite();
    try {
      Stream<List<int>> body() async* {
        yield head;
        yield injection;
        yield* source.openRead(insertAt);
      }

      await body().transform(gzip.encoder).pipe(sink);
      await tmp.rename(targetPath);
    } catch (_) {
      try {
        await sink.close();
      } catch (_) {}
      try {
        if (await tmp.exists()) await tmp.delete();
      } catch (_) {}
      rethrow;
    }
  }

  Future<void> stop() async {
    final server = _server;
    _server = null;
    _file = null;
    if (server == null) return;
    try {
      await server.close(force: true);
    } catch (_) {}
  }
}

/// 注入到页面里的桥：只读监听 + 三个主动动作。
///
/// 注意：这里没有 `insertBefore` / `appendChild` / `style` / `colgroup`，
/// 页面结构与导入前完全一样。
const String weldBridgeJs = r'''
(function () {
  if (window.__weldHost) return "1";
  window.__weldHost = true;

  function docs() {
    var list = [document];
    var frames = document.querySelectorAll("iframe");
    for (var i = 0; i < frames.length; i++) {
      try {
        if (frames[i].contentDocument) list.push(frames[i].contentDocument);
      } catch (e) {}
    }
    return list;
  }
  // 注意：这里必须用 textContent。innerText 会触发同步 reflow，
  // 82 行的表每点一次都扫一遍时，点击到高亮的延迟大头就在这里。
  function text(el) {
    return ((el && (el.textContent || el.innerText)) || "")
      .replace(/\s+/g, " ").trim();
  }
  // 行文本：textContent 会把相邻 <span> 直接粘起来——「C13」紧跟「2个器件」
  // 粘成「C132个器件」，位号就解析成 C132，这一行永远找不到；只有 1 颗的
  // 行（「R32」+「1个器件」）更是整组都失配。按文本节点拼回、每段之间补一个
  // 空格（电脑端 `weld_page._TEXT_HELPERS.textOf` 是同一个做法）。
  function rowText(el) {
    if (!el) return "";
    var parts = [];
    (function walk(node) {
      for (var n = node.firstChild; n; n = n.nextSibling) {
        if (n.nodeType === 3) {
          if (n.nodeValue && n.nodeValue.trim()) parts.push(n.nodeValue);
        } else if (n.nodeType === 1) {
          var tag = n.tagName;
          if (tag === "SCRIPT" || tag === "STYLE" || tag === "NOSCRIPT") continue;
          // 不跳过隐藏元素：顶层/底层位号列可能被页面 hide，跳过就丢位号
          walk(n);
        }
      }
    })(el);
    return parts.join(" ").replace(/\s+/g, " ").trim();
  }
  function rowRefs(tr) {
    var out = [];
    // 位号列的第一段只有位号本身：先认这一列，位号顺序（refs[0]）才等于页面上
    // 第一个位号，反向点 3D 时也能对上。没有数字的位号（BOOT / RES，测试点的
    // 0V、+5V、GND、VIN）正则抓不到，也靠这一遍补。只在有原生勾选框的行上走
    // 这条路：那是立创 BOM 表，第一个不带勾选框的格就是位号列；别的页面结构
    // 交回下面的正则。
    var cell = tr.querySelector("input[type=checkbox]") ? rowCell(tr) : null;
    var first = cell && cell.querySelector ? cell.querySelector("p") : null;
    if (first) {
      var spans = first.querySelectorAll("span");
      for (var s = 0; s < spans.length; s++) {
        var token = (spans[s].textContent || "").trim().toUpperCase();
        if (!token || token === "、") continue;
        // 只收「像位号」的：+5V、A3.3V、BOOT、SCREW1；「N个器件」「详情」不要
        if (!/^[+-]?[A-Z0-9][A-Z0-9.+_-]{0,11}$/.test(token)) continue;
        if (!/[A-Z]/.test(token)) continue;
        if (out.indexOf(token) < 0) out.push(token);
      }
    }
    var body = rowText(tr);
    var re = /(^|[^A-Za-z0-9])([A-Za-z]{1,5}[0-9]{1,4})(?![0-9])/g;
    var hit;
    while ((hit = re.exec(body)) !== null) {
      var ref = hit[2].toUpperCase();
      if (out.indexOf(ref) < 0) out.push(ref);
      if (out.length > 40) break;
    }
    return out;
  }
  // 位号 → 行 的索引只在页面加载后建一次（`__weldReindex` 可强制重建）。
  // 每点一次都全文档扫一遍是这个路径上最贵的事。
  var rowIndex = null;
  function buildRows() {
    var out = [];
    var all = docs();
    for (var d = 0; d < all.length; d++) {
      var body = null;
      try { body = all[d].getElementById("founded"); } catch (e) {}
      if (!body) continue;
      var trs = body.querySelectorAll("tr");
      for (var i = 0; i < trs.length; i++) {
        var refs = rowRefs(trs[i]);
        if (refs.length) out.push({ tr: trs[i], refs: refs });
      }
    }
    return out;
  }
  function rows(force) {
    if (!rowIndex || force) rowIndex = buildRows();
    return rowIndex;
  }
  window.__weldReindex = function () { rowIndex = null; return ""; };
  function find(refs) {
    var want = [];
    for (var i = 0; i < (refs || []).length; i++) {
      var ref = (refs[i] || "").toUpperCase();
      if (ref && want.indexOf(ref) < 0) want.push(ref);
    }
    if (!want.length) return null;
    var all = rows();
    if (!all.length) all = rows(true);   // 表还没渲染好时重建一次
    var best = null, bestHit = 0;
    for (var i = 0; i < all.length; i++) {
      var hit = 0;
      for (var j = 0; j < want.length; j++) {
        if (all[i].refs.indexOf(want[j]) >= 0) hit++;
      }
      if (hit === want.length) return all[i].tr;
      if (hit > bestHit) { bestHit = hit; best = all[i].tr; }
    }
    return bestHit > 0 ? best : null;
  }
  function rowCell(tr) {
    var kids = tr.children;
    for (var i = 0; i < kids.length; i++) {
      if (!kids[i].querySelector("input[type=checkbox]")) return kids[i];
    }
    return tr;
  }
  function post(payload) {
    try { WeldHost.postMessage(JSON.stringify(payload)); } catch (e) {}
  }
  // 只读监听：页面里点一行 → 回传位号；点 checkbox 不回传（勾选只有清单能改）
  document.addEventListener("click", function (ev) {
    var target = ev.target;
    if (!target || !target.closest) return;
    if (target.closest("input[type=checkbox]")) return;
    var tr = target.closest("tr");
    if (!tr) return;
    var refs = rowRefs(tr);
    if (refs.length) post({ type: "row", refs: refs });
  }, true);

  // 页面自己选中的那一行（点 3D 元件时立创会把对应行点亮）
  function rowSelected(tr) {
    var cls = tr.className || "";
    var attr = tr.getAttribute("style") || "";
    return tr.getAttribute("aria-selected") === "true"
      || /(^|\s)(selected|active)(\s|$)/.test(cls)
      || /e6f7ff/i.test(attr);
  }
  function selectedRefs() {
    var out = [];
    var all = docs();
    for (var d = 0; d < all.length; d++) {
      var body = null;
      try { body = all[d].getElementById("founded"); } catch (e) {}
      if (!body) continue;
      var trs = body.querySelectorAll("tr");
      for (var i = 0; i < trs.length; i++) {
        var tr = trs[i];
        if (!rowSelected(tr)) continue;
        var refs = rowRefs(tr);
        if (refs.length) out.push(refs[0]);
        if (out.length >= 2) return out;
      }
    }
    return out;
  }

  // 这一组当前亮了几颗：页面里**这一组对应的那一行**是否被选中。
  // 页面只认得到它自己表里有的位号（同一组可能按顶层/底层拆成两行），
  // 所以回传 total = 这一行里属于 refs 的位号数，lit = 其中被选中的个数；
  // Dart 侧按「这一行该亮的全亮了」判断。3D 着色是页面内部状态，DOM 里数不到，
  // 页面自己的选中行就是它的真值来源。
  window.__weldCount = function (refs) {
    var want = [];
    var i, j;
    for (i = 0; i < (refs || []).length; i++) {
      var ref = (refs[i] || "").toUpperCase();
      if (ref && want.indexOf(ref) < 0) want.push(ref);
    }
    if (!want.length) return JSON.stringify({ total: 0, lit: 0 });
    var tr = find(want);
    if (!tr) return JSON.stringify({ total: 0, lit: 0 });
    var on = rowSelected(tr);
    var have = rowRefs(tr);
    var total = 0;
    for (j = 0; j < want.length; j++) if (have.indexOf(want[j]) >= 0) total++;
    return JSON.stringify({ total: total, lit: on ? total : 0 });
  };




  // 3D 画布手势：**单指拖 = 平移，不转视角**；双指缩放/平移交给页面自己。
  //
  // 1.1.13：平移回到页面引擎的相机通道（`camera/move`）。1.1.12 试过给画布加
  // CSS `translate3d`（合成器层、不重绘），拖动确实 1:1，但它挪的是**画布这个窗口**
  // 而不是相机：一旦放大过板子，画布边缘就会露出来 —— 用户看到的就是「拖动之后
  // 模型显示不全」。相机平移永远铺满画布，不会有边。
  // 拖动发涩的两个来源（3.0 画质 + 合并到 rAF 再加一帧）已分别处理：默认画质
  // 回到 2.0；move 按 12ms 节流（不是等到 rAF），同一帧多出来的几条才攒一下。
  //
  // - 单指 touchmove / 鼠标 pointermove 在 document 捕获阶段拦掉（preventDefault +
  //   stopPropagation），页面自己的轨道控制收不到，就不会转；
  // - 平移调 `/engine/camera/move`：dx/dy 是 **CSS 像素**增量，引擎内部按 dpr/scale
  //   换算，和它自己的鼠标平移一致；`getCamere(0)` 就是 singleCamera；
  // - 双指不拦：页面自己处理捏合缩放和双指平移（它的双指路径只缩放/平移，不转）；
  // - down/up 不拦：点击选元件、点击空白照旧由页面自己处理。
  function canvasEl(doc) {
    try {
      return doc.getElementById("smt-engine-canvas")
        || doc.getElementById("physical")
        || doc.querySelector("#te canvas");
    } catch (e) { return null; }
  }
  function pointOf(ev) {
    if (ev.touches && ev.touches.length) {
      return { x: ev.touches[0].clientX, y: ev.touches[0].clientY };
    }
    if (ev.changedTouches && ev.changedTouches.length) {
      return { x: ev.changedTouches[0].clientX, y: ev.changedTouches[0].clientY };
    }
    return { x: ev.clientX, y: ev.clientY };
  }
  (function dragPan() {
    if (window.__weldDragPan) return;
    window.__weldDragPan = true;
    var down = null;
    function onCanvas(ev) {
      var t = ev.target;
      if (!t) return false;
      return t === canvasEl(t.ownerDocument || document);
    }
    function block(ev) {
      try { ev.stopPropagation(); } catch (e) {}
      try { ev.stopImmediatePropagation(); } catch (e) {}
      try { ev.preventDefault(); } catch (e) {}
    }
    function bus() {
      try {
        if (window._MSG_BUS_ && window._MSG_BUS_.rpcCall) return window._MSG_BUS_;
        if (window._MSG_BUS_WIN_ && window._MSG_BUS_WIN_.bus) return window._MSG_BUS_WIN_.bus;
      } catch (e) {}
      return null;
    }
    // 不等 rAF：那会平白多一帧。这里按 12ms 节流——来一条就发，只有同一帧里
    // 多出来的几条才攒起来，16ms 内一定补发。既不会像 1.1.10 那样一条发一条
    // 把引擎消息队列灌满（低端机上会整页卡住），也不像 1.1.11 那样每帧都晚一帧。
    var accX = 0, accY = 0, lastAt = 0, timer = 0;
    function flushPan() {
      if (timer) { clearTimeout(timer); timer = 0; }
      if (!accX && !accY) return;
      var dx = accX, dy = accY;
      accX = 0;
      accY = 0;
      var b = bus();
      if (!b) return;
      lastAt = performance.now ? performance.now() : Date.now();
      wake();
      try {
        b.rpcCall("/engine/camera/move", [0, dx, dy]);
      } catch (e) {}
    }
    function pan(dx, dy) {
      accX += dx;
      accY += dy;
      var now = performance.now ? performance.now() : Date.now();
      if (now - lastAt >= 12) { flushPan(); return true; }
      if (!timer) {
        try { timer = setTimeout(flushPan, 16); } catch (e) { flushPan(); }
      }
      return true;
    }
    function start(ev) {
      if (ev.pointerType === "touch") return; // 触摸走 touchstart，避免两套事件重复计数
      var p = pointOf(ev);
      down = { x: p.x, y: p.y, lastX: p.x, lastY: p.y, moved: false };
    }
    function move(ev) {
      if (!down) return;
      var p = pointOf(ev);
      var totalX = p.x - down.x, totalY = p.y - down.y;
      var dx = p.x - down.lastX, dy = p.y - down.lastY;
      down.lastX = p.x;
      down.lastY = p.y;
      block(ev); // 先拦住：不管跟手不跟手，都不许页面转
      if (!down.moved) {
        if (totalX * totalX + totalY * totalY <= 64) return;
        down.moved = true;
        // 越过 8px 死区时把这几像素一起补上，板子从手指起点开始跟
        pan(totalX, totalY);
        return;
      }
      pan(dx, dy);
    }
    function end(ev) {
      var startAt = down;
      down = null;
      if (!startAt || startAt.moved) return;
      var p = pointOf(ev);
      var dx = p.x - startAt.x, dy = p.y - startAt.y;
      if (dx * dx + dy * dy > 64) return;
      setTimeout(function () {
        post({ type: "row", refs: selectedRefs(), ts: Date.now() });
      }, 60);
    }
    // 鼠标 / 触控笔
    ["pointerdown"].forEach(function (name) {
      document.addEventListener(name, function (ev) {
        if (!onCanvas(ev)) return;
        start(ev);
      }, { capture: true, passive: true });
    });
    document.addEventListener("pointermove", function (ev) {
      if (!onCanvas(ev) || ev.pointerType === "touch") return;
      move(ev);
    }, { capture: true, passive: false });
    document.addEventListener("pointerup", function (ev) {
      if (!onCanvas(ev) || ev.pointerType === "touch") return;
      end(ev);
    }, { capture: true, passive: true });
    // 触摸：单指平移，双指放行
    document.addEventListener("touchstart", function (ev) {
      if (!onCanvas(ev)) return;
      if (ev.touches && ev.touches.length === 1) {
        var p = pointOf(ev);
        down = { x: p.x, y: p.y, lastX: p.x, lastY: p.y, moved: false };
      } else {
        down = null; // 双指：交给页面缩放
      }
    }, { capture: true, passive: true });
    document.addEventListener("touchmove", function (ev) {
      if (!onCanvas(ev)) return;
      if (ev.touches && ev.touches.length >= 2) {
        down = null;
        return; // 双指缩放/平移：不拦
      }
      move(ev);
    }, { capture: true, passive: false });
    ["touchend", "touchcancel"].forEach(function (name) {
      document.addEventListener(name, function (ev) {
        if (!onCanvas(ev)) return;
        end(ev);
      }, { capture: true, passive: true });
    });
  })();



  // 空闲暂停时页面不再出帧：程序化改选中之前必须先唤醒渲染循环，
  // 改完再补一帧，否则页面状态变了、画面没重绘（看起来就是「点清单不高亮」）。
  function wake() {
    try { if (window.__weldResume) window.__weldResume(); } catch (e) {}
  }
  function repaint() {
    wake();
    try {
      window.requestAnimationFrame(function () {});
      window.requestAnimationFrame(function () {});
    } catch (e) {}
  }

  window.__weldFocus = function (refs) {
    wake();
    var tr = find(refs);
    if (!tr) return false;
    // 这张 BOM 表被我们的 CSS 隐藏了：对隐藏元素 scrollIntoView 会强制
    // 整表布局（82 行），是 t1->t2 的大头。手机端滚动由清单自己做。
    try {
      if (tr.offsetParent !== null) {
        tr.scrollIntoView({ block: "center", inline: "nearest" });
      }
    } catch (e) {}
    try { rowCell(tr).click(); } catch (e) {}
    repaint();
    // 高亮真正上屏：等两帧再回传（Dart 侧据此算 t3）
    try {
      window.requestAnimationFrame(function () {
        window.requestAnimationFrame(function () {
          post({ type: "focused", ts: Date.now() });
        });
      });
    } catch (e) {}
    return true;
  };
  window.__weldSet = function (refs, checked) {
    wake();
    var tr = find(refs);
    if (!tr) return false;
    var box = tr.querySelector("input[type=checkbox]");
    if (!box) return false;
    if (!!box.checked !== !!checked) box.click();
    repaint();
    return true;
  };
  // 清掉页面自己的行选中态（再点一次它的行单元格，交给页面自己取消）
  window.__weldClear = function () {
    wake();
    var cleared = false;
    var all = docs();
    for (var d = 0; d < all.length; d++) {
      var body = null;
      try { body = all[d].getElementById("founded"); } catch (e) {}
      if (!body) continue;
      var trs = body.querySelectorAll("tr");
      for (var i = 0; i < trs.length; i++) {
        var refs = selectedRefs();
        if (!refs.length) break;
        if (rowRefs(trs[i]).indexOf(refs[0]) < 0) continue;
        try { rowCell(trs[i]).click(); cleared = true; } catch (e) {}
      }
    }
    if (cleared) repaint();
    return cleared;
  };
  // 模式按钮被我们的样式隐藏了（offsetParent 为 null），所以不能拿可见性当条件。
  window.__weldMode = function (label) {
    wake();
    var nodes = [];
    var all = docs();
    for (var d = 0; d < all.length; d++) {
      try {
        nodes = nodes.concat(Array.prototype.slice.call(all[d].querySelectorAll(
          '[class*="mode-3d"],[class*="mode-simple"],div,button,a,span')));
      } catch (e) {}
    }
    for (var i = 0; i < nodes.length; i++) {
      if (text(nodes[i]) === label) {
        try { nodes[i].click(); } catch (e) {}
        repaint();
        return true;
      }
    }
    return false;
  };
  // 3D 首帧：画布出现、尺寸非零，再等两帧确认真的画了，然后回传时间戳。
  (function watch3d() {
    var n = 0;
    var timer = setInterval(function () {
      var el = null;
      try {
        el = document.getElementById("smt-engine-canvas")
          || document.querySelector("#te canvas");
      } catch (e) {}
      if (el && el.width > 0 && el.height > 0 && el.clientWidth > 0) {
        clearInterval(timer);
        try {
          requestAnimationFrame(function () {
            requestAnimationFrame(function () {
              var T = window.__weldTiming || {};
              T.first3d = performance.now();
              var info = "none";
              try {
                info = el.width + "x" + el.height +
                  " css " + Math.round(el.clientWidth) + "x" +
                  Math.round(el.clientHeight) + " dpr " +
                  (window.devicePixelRatio || 1).toFixed(2);
              } catch (e) {}
              post({
                type: "timing",
                dcl: T.dcl || 0,
                loaded: T.loaded || 0,
                first3d: T.first3d,
                cap: window.__weldQualityCap || 0,
                canvases: document.querySelectorAll("canvas").length,
                canvas: info
              });
              if (window.__weldAllowPause) window.__weldAllowPause();
            });
          });
        } catch (e) {}
        return;
      }
      if (++n > 240) clearInterval(timer);
    }, 125);
  })();

  // 预设视角：页面自带同名按钮就点它（电脑版有这排，手机版不渲染）；
  // 没有就返回空串，由 Dart 侧把整个 WebView 翻转（页面一个字节都不动）。
  window.__weldView = function (label) {
    wake();
    var nodes = [];
    var all = docs();
    for (var d = 0; d < all.length; d++) {
      try {
        nodes = nodes.concat(Array.prototype.slice.call(
          all[d].querySelectorAll("div,button,a,span")));
      } catch (e) {}
    }
    for (var i = 0; i < nodes.length; i++) {
      if (text(nodes[i]) === label) {
        try { nodes[i].click(); return "page"; } catch (e) {}
      }
    }
    return "";
  };

  window.__weldCanvas = function () {
    var count = 0;
    var all = docs();
    for (var d = 0; d < all.length; d++) {
      var made = all[d].querySelectorAll("canvas");
      for (var i = 0; i < made.length; i++) {
        if (made[i].width > 0 && made[i].height > 0) count++;
      }
    }
    return count;
  };
  return "1";
})()
''';

/// 「只留 3D」的注入样式：与电脑端 `weld_page.HIDE_CSS` 是同一套选择器。
///
/// 手机版布局和电脑不一样（导出文件里 `isShowOnPhone` 时会换成
/// `weld_phone_header` + 底部 286px 的 BOM 表），所以这里除了电脑端那些类名，
/// 还按属性前缀兜住了手机版那几条 —— 全部只 `display:none`，不删节点。
const String weld3dCss = r'''
html,body{margin:0!important;padding:0!important;width:100%!important;height:100%!important;
overflow:hidden!important;background:#1b2226!important;}
body *{box-shadow:none!important;}
::-webkit-scrollbar{display:none!important;width:0!important;height:0!important;}
#smt-ui-container{position:fixed!important;inset:0!important;width:100vw!important;height:100vh!important;
margin:0!important;padding:0!important;border:0!important;border-radius:0!important;
overflow:hidden!important;background:#1b2226!important;}
#smt-ui-container>.container_nNYA-{position:fixed!important;inset:0!important;width:100vw!important;
height:100vh!important;margin:0!important;padding:0!important;border:0!important;
border-radius:0!important;background:#1b2226!important;display:block!important;}
#smt-ui-container>.container_nNYA->*:not(.content_-9EvQ){display:none!important;}
nav,.eda-nav,#toolbar,
#smt-ui-container [class*="matchingTools-header"],
#smt-ui-container [class*="smt-preview-header-wrap"],
#smt-ui-container [class*="layout-toggler-box"],
#smt-ui-container [class*="layout-toggler-control"],
#smt-ui-container [class*="tab_right"],
#smt-ui-container [class*="smt-layout-left"],
#smt-ui-container [class*="smt-layout-right"],
#smt-ui-container [class*="left-container"],
#smt-ui-container [class*="router-switch"],
#smt-ui-container [class*="table-head"],
#smt-ui-container [class*="bom-table"],
#smt-ui-container [class*="smt_layout_bottom"],
#smt-ui-container [class*="panel_operation"],
#smt-ui-container [class*="weld_phone_header"],
#bom-table,#resizeTable,#founded,
#smt-ui-container .eda-overlay>*{display:none!important;}
/* 画布左下的页面自带操作条：当前导出版本里就是两个圆钮——「复位视角」和
   「翻转板子」。整条藏掉（父容器和占位一起消失），顶面/底面只用我们自己的胶囊；
   panel_operation 以外的选择器是给改过类名的导出版本兜底，只命中这两个动作。*/
#smt-ui-container [class*="panel_operation"],
#smt-ui-container [class*="operation-panel"],
#smt-ui-container [class*="operation_panel"],
#smt-ui-container [class*="panel-operation"],
#smt-ui-container [title*="旋转"],#smt-ui-container [title*="翻转"],
#smt-ui-container [title*="Rotate"],#smt-ui-container [title*="Flip"],
#smt-ui-container [aria-label*="旋转"],#smt-ui-container [aria-label*="翻转"],
#smt-ui-container [aria-label*="Rotate"],#smt-ui-container [aria-label*="Flip"]{display:none!important;}
#smt-ui-container>.container_nNYA->.content_-9EvQ{position:fixed!important;inset:0!important;
width:100vw!important;height:100vh!important;margin:0!important;padding:0!important;border:0!important;
border-radius:0!important;overflow:hidden!important;background:#1b2226!important;display:block!important;}
#te{position:fixed!important;inset:0!important;width:100vw!important;height:100vh!important;
margin:0!important;padding:0!important;border:0!important;overflow:hidden!important;
background:#1b2226!important;display:block!important;z-index:2147483000!important;}
#te [class*="smt-preview-wrapper"],#te [class*="smt-preview-container"],
#te [class*="smt-preview-content"]{position:absolute!important;inset:0!important;width:100%!important;
height:100%!important;margin:0!important;padding:0!important;border:0!important;border-radius:0!important;
overflow:hidden!important;background:#1b2226!important;}
#te,#te *{border:0!important;border-radius:0!important;box-shadow:none!important;}
#smt-engine-canvas{display:block!important;border:0!important;border-radius:0!important;
background:transparent!important;}
''';

/// 降级：3D 没画出来时只放行立创原生的模式按钮那一排（手机布局里是那条 40px 的头部），
/// `#te` 让出它的高度，其余照旧隐藏。
///
/// 选择器必须比默认那条 `…>*:not(.content_-9EvQ)` 更具体，否则 `!important` 也盖不住。
const String weld3dDegradedCss = r'''
#smt-ui-container>.container_nNYA->div[class*="smt-preview-header-wrap"]{display:flex!important;}
#smt-ui-container>.container_nNYA->div[class*="smt-preview-header-wrap"] div[class*="weld_phone_header"]{display:flex!important;}
#te{top:40px!important;height:calc(100vh - 40px)!important;}
''';

/// 渲染侧脚本：**必须排在页面自己的脚本之前**（服务端塞在 `<head>` 后面）。
///
/// 做三件事：
/// 1. 画质：把 `devicePixelRatio` 封顶到 [dprCap]（1.5 / 2.0 / 3.0），
///    3D 引擎按物理像素分配画布，1080 宽的屏从 2.625 倍降到 1.5 倍 ≈ 省 3 倍像素；
/// 2. 空闲暂停：[pause] 为真时，1.5 秒没有鼠标/触摸输入就停掉 rAF 循环，
///    有输入立刻恢复；3D 出来之前不许停（否则引擎初始化会被卡住）；
/// 3. 打点：`DOMContentLoaded`/`load` 时间戳，以及按需开启的帧率统计。
String weldPerfJs({double dprCap = 0, bool pause = true}) {
  final cap = dprCap <= 0 ? '0' : dprCap.toStringAsFixed(1);
  final allowPause = pause ? 'true' : 'false';
  return """
(function () {
  var CAP = $cap;
  try {
    var real = window.devicePixelRatio || 1;
    if (CAP > 0 && CAP < real) {
      Object.defineProperty(window, "devicePixelRatio",
        { configurable: true, get: function () { return CAP; } });
    }
    window.__weldQualityCap = CAP > 0 ? CAP : real;
  } catch (e) {}

  var T = window.__weldTiming =
    { start: (performance.now ? performance.now() : 0), dcl: 0, loaded: 0, first3d: 0 };
  try {
    document.addEventListener("DOMContentLoaded",
      function () { T.dcl = performance.now(); }, true);
    window.addEventListener("load",
      function () { T.loaded = performance.now(); }, true);
  } catch (e) {}

  var raf = window.requestAnimationFrame.bind(window);
  var caf = window.cancelAnimationFrame.bind(window);
  // 3D 出来之前不许暂停：否则引擎初始化的 rAF 会被排队，首帧永远等不到
  var paused = false, allowPause = false;
  var nextId = 1, natives = {}, queued = [], idle = null;

  window.requestAnimationFrame = function (cb) {
    var id = nextId++;
    natives[id] = raf(function (t) {
      delete natives[id];
      if (!paused) {
        try { cb(t); } catch (e) {}
        return;
      }
      queued.push({ id: id, cb: cb });
      if (queued.length > 8) queued.shift();
    });
    return id;
  };
  window.cancelAnimationFrame = function (id) {
    if (natives[id] != null) {
      try { caf(natives[id]); } catch (e) {}
      delete natives[id];
    }
    queued = queued.filter(function (e) { return e.id !== id; });
  };

  function pauseNow() { if (!allowPause || paused) return; paused = true; }
  function resumeNow() {
    if (!paused) return;
    paused = false;
    var q = queued;
    queued = [];
    for (var i = 0; i < q.length; i++) {
      try { q[i].cb(performance.now()); } catch (e) {}
    }
  }
  function arm() {
    if (!allowPause) return;
    if (idle) clearTimeout(idle);
    idle = setTimeout(pauseNow, 1500);
  }
  window.__weldPause = pauseNow;
  window.__weldResume = function () { resumeNow(); arm(); };
  window.__weldAllowPause = function () { allowPause = $allowPause; arm(); };
  try {
    ["pointerdown", "mousedown", "wheel", "touchstart", "touchmove", "keydown"]
      .forEach(function (name) {
        window.addEventListener(name, function () { resumeNow(); arm(); },
          { passive: true, capture: true });
      });
  } catch (e) {}

  // ---- 帧率统计：按需开一个窗口，取的时候一次性返回 ----
  var stats = null;
  window.__weldFramesStart = function (ms) {
    resumeNow();
    stats = { t0: performance.now(), ms: ms || 3000, gaps: [], last: 0, long: 0 };
    var tick = function (t) {
      if (!stats) return;
      if (stats.last) {
        var gap = t - stats.last;
        stats.gaps.push(gap);
        if (gap > 33.4) stats.long++;
      }
      stats.last = t;
      if (t - stats.t0 < stats.ms) { raf(tick); return; }
      arm();
    };
    raf(tick);
    return "1";
  };
  window.__weldFramesTake = function () {
    var s = stats;
    stats = null;
    if (!s || s.gaps.length < 4) return JSON.stringify({ fps: 0 });
    var gaps = s.gaps.slice().sort(function (a, b) { return a - b; });
    function pct(p) {
      return gaps[Math.min(gaps.length - 1,
        Math.max(0, Math.round((gaps.length - 1) * p)))];
    }
    var span = s.last - s.t0;
    var max = gaps.length ? gaps[gaps.length - 1] : 0;
    return JSON.stringify({
      fps: span > 0 ? Math.round((s.gaps.length + 1) * 1000 / span * 10) / 10 : 0,
      p50: Math.round(pct(0.5)),
      p95: Math.round(pct(0.95)),
      max: Math.round(max),
      longFrames: s.long,
      samples: s.gaps.length
    });
  };
})();
""";
}

/// 注入样式（幂等：只在内容变了时更新，不重复插节点）。
///
/// CSS 用 JS 模板字符串原样带进去，选项字符串在脚本里是逐字可见的。
String weld3dJs({bool degraded = false}) {
  final css = degraded ? weld3dCss + weld3dDegradedCss : weld3dCss;
  return '''
(function () {
  var css = `$css`;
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
  window.dispatchEvent(new Event("resize"));
  return changed;
})()
''';
}

/// 切到 3D：点立创自己的「3D」按钮（按钮被隐藏，但 click 仍然有效）。
///
/// 手机版布局里立创干脆不渲染这组按钮，页面一打开就是 3D（canvas 带
/// `canvas-mode-3D`），那就保持原样 —— 已经测过，别退化成简图。
const String weld3dEnsure3dJs = r'''
(function () {
  var canvas = document.getElementById("smt-engine-canvas");
  if (canvas && /canvas-mode-3D/.test(canvas.className || "")) return "3d";
  var items = document.querySelectorAll('[class*="nav-bar-item"],[class*="mode-3d"]');
  for (var i = 0; i < items.length; i++) {
    if ((items[i].textContent || "").trim() === "3D") {
      try { items[i].click(); return "clicked"; } catch (e) {}
    }
  }
  return "";
})()
''';

/// 占满自检：画布要覆盖 web view 的绝大部分，否则降级。
const String weld3dFitJs = r'''
(function () {
  var canvas = document.getElementById("smt-engine-canvas");
  var vw = window.innerWidth || 0;
  var vh = window.innerHeight || 0;
  if (!canvas) {
    return JSON.stringify({ ok: false, reason: "no-canvas", vw: vw, vh: vh,
      width: 0, height: 0, count: 0, mode3d: false });
  }
  var b = canvas.getBoundingClientRect();
  var ok = b.width >= vw * 0.9 && b.height >= vh * 0.6
    && b.width > 100 && b.height > 100;
  return JSON.stringify({
    ok: ok,
    reason: ok ? "" : "small-canvas",
    width: Math.round(b.width),
    height: Math.round(b.height),
    vw: vw,
    vh: vh,
    count: document.querySelectorAll("canvas").length,
    mode3d: /canvas-mode-3D/.test(canvas.className || "")
  });
})()
''';

/// 板图注入的编排：**先隐藏样式、再点 3D**（反过来会先闪一下立创整页）；
/// 3 秒后自查，没铺满就退回简图并放行原生按钮。
///
/// 只依赖一个 `run` 函数，测试里可以换成假的来断言下发顺序与降级分支。
class WeldInjection {
  WeldInjection({required this.run, this.delay = const Duration(seconds: 3)});

  final Future<Object?> Function(String js) run;
  final Duration delay;

  /// 依次下发的脚本（测试断言顺序用）。
  final List<String> log = [];

  Future<void> boot() async {
    await _eval(weld3dJs());
    await _eval(weld3dEnsure3dJs);
  }

  /// 3 秒内没有 canvas、或 canvas 没铺满（< 90% 宽或 < 60% 高）就降级。
  Future<bool> verify() async {
    if (delay > Duration.zero) await Future<void>.delayed(delay);
    if (_fit(await _eval(weld3dFitJs))) return true;
    await _eval(weld3dJs(degraded: true));
    await _eval('window.__weldMode ? window.__weldMode("简图") : false');
    return false;
  }

  Future<Object?> _eval(String js) async {
    log.add(js);
    try {
      return await run(js);
    } catch (_) {
      return null;
    }
  }

  /// 只复核画布有没有铺满（不再下发注入脚本）。
  Future<bool> refit() async => _fit(await _eval(weld3dFitJs));

  /// 撤销降级：恢复「只留 3D」的样式，再点一次 3D。
  Future<void> undoDegrade() async {
    await _eval(weld3dJs());
    await _eval(weld3dEnsure3dJs);
  }

  static bool _fit(Object? raw) => _decode(raw)?['ok'] == true;

  static Map<String, dynamic>? _decode(Object? raw) {
    if (raw is Map) return {for (final e in raw.entries) '${e.key}': e.value};
    if (raw is String) {
      var text = raw.trim();
      if (text.length >= 2 && text.startsWith('"') && text.endsWith('"')) {
        text = text.substring(1, text.length - 1);
      }
      try {
        final decoded = jsonDecode(text);
        if (decoded is Map) {
          return {for (final e in decoded.entries) '${e.key}': e.value};
        }
      } catch (_) {}
    }
    return null;
  }
}

/// 板图组件。页面自己管 3D/简图切换，这里只负责加载、进度与桥接。
class WeldBoardView extends StatefulWidget {
  const WeldBoardView({
    super.key,
    required this.htmlPath,
    this.quality = 1.5,
    this.visible = true,
    this.onRowTapped,
    this.onReady,
    this.onDegraded,
    this.onFocused,
  });

  final String htmlPath;

  /// 画质 = `devicePixelRatio` 上限：1.5 流畅 / 2.0 标准 / 3.0 高清。
  final double quality;

  /// 页签是否可见（IndexedStack 保活时靠它暂停/恢复页面渲染）。
  final bool visible;

  /// 页面回传「高亮已经画出来了」（两帧之后），打点用。
  final void Function(DateTime at)? onFocused;

  /// 页面里点了某一行：回传这一行的位号（清单据此高亮）。
  final void Function(List<String> refs)? onRowTapped;

  /// 页面加载完、桥注入后回调。
  final VoidCallback? onReady;

  /// 3D 没画出来（已退回简图、放行原生按钮）。
  final VoidCallback? onDegraded;

  @override
  State<WeldBoardView> createState() => WeldBoardViewState();
}

class WeldBoardViewState extends State<WeldBoardView> {
  final WeldHtmlServer _server = WeldHtmlServer();
  WebViewController? _web;
  WeldInjection? _injection;
  double _progress = 0;
  bool _failed = false;
  bool _ready = false;
  bool _degraded = false;
  String? _error;
  bool _started = false;

  /// 点开板子的时刻（t0，加载打点用）。
  DateTime? _loadT0;

  /// 底面：把 WebView 整体翻过来（页面没有视角接口时的兜底）。
  bool _flipped = false;

  /// 3D 没画出来：页面已经退回简图，原生按钮放行了。
  bool get degraded => _degraded;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_started) return;
    _started = true;
    _boot();
  }

  @override
  void didUpdateWidget(covariant WeldBoardView oldWidget) {
    super.didUpdateWidget(oldWidget);
    // 换板子 / 换画质都要重新起服务（注入的脚本按画质生成）
    if (oldWidget.htmlPath != widget.htmlPath ||
        oldWidget.quality != widget.quality) {
      _ready = false;
      _degraded = false;
      _progress = 0;
      _failed = false;
      _boot();
      return;
    }
    if (oldWidget.visible != widget.visible) setVisible(widget.visible);
  }

  Future<void> _boot() async {
    final t0 = DateTime.now();
    try {
      final url = await _server.start(widget.htmlPath, quality: widget.quality);
      if (!mounted) return;
      final controller = WebViewController()
        ..setJavaScriptMode(JavaScriptMode.unrestricted)
        ..setBackgroundColor(const Color(0xFF10151F));
      final platform = controller.platform;
      if (platform is AndroidWebViewController) {
        // 3D 走 WebGL；本地环回 HTTP 需要允许明文（Manifest 已开）。
        await platform.setMediaPlaybackRequiresUserGesture(false);
        await platform.setAllowFileAccess(true);
        await platform.setAllowContentAccess(true);
      }
      await controller.setNavigationDelegate(
        NavigationDelegate(
          onProgress: (value) {
            if (!mounted) return;
            setState(() => _progress = value / 100.0);
          },
          onPageFinished: (_) => _installBridge(),
          onWebResourceError: (error) {
            // 页面内部资源（字体/图片）拿不到不算失败；主文档失败才提示
            if (error.isForMainFrame == true && !_ready) {
              setState(() {
                _failed = true;
                _error = '板图加载失败：${error.description}';
              });
            }
          },
        ),
      );
      await controller.addJavaScriptChannel(
        'WeldHost',
        onMessageReceived: (message) => _onMessage(message.message),
      );
      if (!mounted) return;
      _loadT0 = t0;
      setState(() => _web = controller);
      await controller.loadRequest(Uri.parse(url));
    } catch (error) {
      if (!mounted) return;
      setState(() {
        _failed = true;
        _error = '板图打不开：$error';
      });
    }
  }

  Future<void> _installBridge() async {
    final web = _web;
    if (web == null) return;
    try {
      await web.runJavaScript(weldBridgeJs);
    } catch (_) {}
    if (!mounted) return;
    final injection = WeldInjection(run: web.runJavaScriptReturningResult);
    _injection = injection;
    // 先注入样式、再点 3D：反过来的话会先闪一下立创的整页界面。
    await injection.boot();
    if (!mounted) return;
    setState(() {
      _ready = true;
      _degraded = false;
    });
    widget.onReady?.call();
    unawaited(_verify3d(injection));
  }

  Future<void> _verify3d(WeldInjection injection) async {
    if (await injection.verify()) return;
    if (!mounted || _injection != injection) return;
    setState(() => _degraded = true);
    widget.onDegraded?.call();
    // 慢机器上 3D 首帧可能晚于 3 秒自查：再等 5 秒复核，画布补上了就撤销降级，
    // 免得「3D 明明画出来了却提示已切简图」。
    await Future<void>.delayed(const Duration(seconds: 5));
    if (!mounted || _injection != injection) return;
    if (!await injection.refit()) return;
    await injection.undoDegrade();
    if (!mounted) return;
    setState(() => _degraded = false);
    widget.onReady?.call();
  }

  void _onMessage(String raw) {
    if (raw.isEmpty) return;
    try {
      final decoded = jsonDecode(raw);
      if (decoded is! Map) return;
      switch (decoded['type']) {
        case 'row':
          final refs = decoded['refs'];
          if (refs is! List) return;
          if (kWeldPerfLog) {
            final ts = decoded['ts'];
            if (ts is num) {
              final lag = DateTime.now().millisecondsSinceEpoch - ts.toInt();
              debugPrint('[weld-back] page->dart=${lag}ms refs=${refs.length}');
            }
          }
          widget.onRowTapped?.call([for (final item in refs) '$item']);
        case 'timing':
          _logLoad(decoded);
        case 'focused':
          widget.onFocused?.call(DateTime.now());
      }
    } catch (_) {}
  }

  /// 加载打点：t1 服务开始写、t2 写完、t3 DOMContentLoaded、t4 3D 首帧。
  ///
  /// 页面里的 `performance.now()` 从导航开始算，所以 t3/t4 用 `t2 + 页面内耗时`。
  void _logLoad(Map<dynamic, dynamic> timing) {
    if (!kWeldPerfLog) return;
    final t0 = _loadT0;
    final send = _server.lastSend;
    if (t0 == null || send == null) return;
    final t1 = send.began.difference(t0).inMilliseconds;
    final t2 = send.finished.difference(t0).inMilliseconds;
    final dcl = (timing['dcl'] as num?)?.toDouble() ?? 0;
    final first3d = (timing['first3d'] as num?)?.toDouble() ?? 0;
    final t3 = t2 + dcl;
    final t4 = t2 + first3d;
    debugPrint(
      '[weld-load] t0->t1=${t1}ms t1->t2=${t2 - t1}ms '
      't2->t3=${(t3 - t2).round()}ms t3->t4=${(t4 - t3).round()}ms '
      'total=${t4.round()}ms gzip=${send.gzip} bytes=${send.bytes} '
      'cap=${timing['cap']} canvases=${timing['canvases']} '
      'canvas=${timing['canvas']}',
    );
  }

  /// 清单 → 页面：滚到这一行并点它自己的行单元格（选中/高亮）。
  Future<bool> focusRefs(List<String> refs) async {
    final web = _web;
    if (web == null) return false;
    try {
      final result = await web.runJavaScriptReturningResult(
        'window.__weldFocus ? window.__weldFocus(${jsonEncode(refs)}) : false',
      );
      return result == true || '$result' == 'true';
    } catch (_) {
      return false;
    }
  }

  /// 这一组当前亮了几颗：`{total, lit}`。
  ///
  /// 数的是页面自己选中的那一行——3D 的着色由页面内部状态驱动，DOM 里没有
  /// 对应元素，选中行就是它的真值来源。`total` 是这一行里属于该组的位号数
  /// （同一组可能被页面按顶层/底层拆行），`lit` 是其中亮着的个数。
  Future<({int total, int lit})> highlightState(List<String> refs) async {
    final web = _web;
    if (web == null) return (total: 0, lit: 0);
    try {
      final result = await web.runJavaScriptReturningResult(
        'window.__weldCount ? window.__weldCount(${jsonEncode(refs)}) : "{}"',
      );
      final decoded = jsonDecode(_unwrap(result));
      if (decoded is Map) {
        return (
          total: (decoded['total'] as num?)?.toInt() ?? 0,
          lit: (decoded['lit'] as num?)?.toInt() ?? 0,
        );
      }
    } catch (_) {}
    return (total: 0, lit: 0);
  }

  /// 清单 → 页面：清掉页面自己的行选中态（3D 里的高亮跟着灭）。
  Future<bool> clearFocus() async {
    final web = _web;
    if (web == null) return false;
    try {
      final result = await web.runJavaScriptReturningResult(
        'window.__weldClear ? window.__weldClear() : false',
      );
      return result == true || '$result' == 'true';
    } catch (_) {
      return false;
    }
  }

  /// 清单勾选 → 页面原生「已焊接」框（单向，原生不回写）。
  Future<bool> setWelded(List<String> refs, bool checked) async {
    final web = _web;
    if (web == null) return false;
    try {
      final result = await web.runJavaScriptReturningResult(
        'window.__weldSet ? window.__weldSet(${jsonEncode(refs)}, $checked) : false',
      );
      return result == true || '$result' == 'true';
    } catch (_) {
      return false;
    }
  }

  /// 点页面自己的模式按钮（`3D` / `简图`）。
  Future<bool> clickMode(String label) async {
    final web = _web;
    if (web == null) return false;
    try {
      final result = await web.runJavaScriptReturningResult(
        'window.__weldMode ? window.__weldMode(${jsonEncode(label)}) : false',
      );
      return result == true || '$result' == 'true';
    } catch (_) {
      return false;
    }
  }

  /// 3D 是否真的画出了 canvas（3 秒内没出图就当失败，退回简图）。
  Future<bool> hasCanvas() async {
    final web = _web;
    if (web == null) return false;
    try {
      final result = await web.runJavaScriptReturningResult(
        'window.__weldCanvas ? window.__weldCanvas() : 0',
      );
      final count = result is num
          ? result.toInt()
          : int.tryParse('$result') ?? 0;
      return count > 0;
    } catch (_) {
      return false;
    }
  }

  /// 预设视角：`顶面` / `底面`。
  ///
  /// 页面自己有点这排按钮（电脑版）就点它；手机版页面不渲染这排按钮，
  /// 那就由这里把 WebView 整体翻过来（Flutter 侧 Transform，页面不动）。
  /// 返回值 = 是不是我们翻的。
  Future<bool> setBoardView(String label) async {
    final web = _web;
    if (web != null) {
      try {
        final raw = await web.runJavaScriptReturningResult(
          'window.__weldView ? window.__weldView(${jsonEncode(label)}) : ""',
        );
        if (_unwrap(raw).replaceAll('"', '') == 'page') return false;
      } catch (_) {}
    }
    if (!mounted) return false;
    setState(() => _flipped = label == '底面');
    return true;
  }

  /// 页签切走/切回：直接暂停/恢复页面渲染（不重新加载）。
  void setVisible(bool visible) {
    final web = _web;
    if (web == null) return;
    final call = visible ? '__weldResume' : '__weldPause';
    unawaited(
      web
          .runJavaScript('window.$call ? window.$call() : 0')
          .catchError((Object _) {}),
    );
  }

  /// 探针用：量 [ms] 内的帧间隔，返回 `{fps,p50,p95,longFrames,samples}`。
  Future<Map<String, dynamic>?> measureFrames({int ms = 3000}) async {
    final web = _web;
    if (web == null) return null;
    try {
      await web.runJavaScript(
        'window.__weldFramesStart ? window.__weldFramesStart($ms) : 0',
      );
      await Future<void>.delayed(Duration(milliseconds: ms + 300));
      final raw = await web.runJavaScriptReturningResult(
        'window.__weldFramesTake ? window.__weldFramesTake() : "{}"',
      );
      final text = _unwrap(raw);
      final decoded = jsonDecode(text);
      if (decoded is Map) {
        return {for (final e in decoded.entries) '${e.key}': e.value};
      }
    } catch (_) {}
    return null;
  }

  /// `runJavaScriptReturningResult` 可能带回一层引号/转义。
  static String _unwrap(Object? raw) {
    var text = '$raw'.trim();
    if (text.length >= 2 && text.startsWith('"') && text.endsWith('"')) {
      text = text.substring(1, text.length - 1);
    }
    return text.replaceAll(r'\"', '"');
  }

  Future<void> reload() async {
    final web = _web;
    if (web == null) {
      await _boot();
      return;
    }
    setState(() {
      _ready = false;
      _degraded = false;
      _progress = 0;
      _failed = false;
    });
    await web.reload();
  }

  @override
  void dispose() {
    _server.stop();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final web = _web;
    return ColoredBox(
      color: const Color(0xFF10151F),
      child: Stack(
        fit: StackFit.expand,
        children: [
          if (web != null)
            // 底面：整体翻 180°，指针坐标由 Flutter 的命中测试一起翻
            Transform.flip(
              flipY: _flipped,
              child: WebViewWidget(controller: web),
            ),
          if (_failed)
            Center(
              child: Padding(
                padding: const EdgeInsets.all(20),
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    const Icon(
                      Icons.map_outlined,
                      color: Colors.white54,
                      size: 34,
                    ),
                    const SizedBox(height: 10),
                    Text(
                      _error ?? '板图加载失败',
                      textAlign: TextAlign.center,
                      style: const TextStyle(
                        color: Colors.white70,
                        fontSize: 13,
                      ),
                    ),
                    const SizedBox(height: 12),
                    OutlinedButton(
                      onPressed: reload,
                      style: OutlinedButton.styleFrom(
                        foregroundColor: Colors.white,
                        side: const BorderSide(color: Colors.white24),
                      ),
                      child: const Text('重试'),
                    ),
                  ],
                ),
              ),
            )
          else if (!_ready)
            _LoadingLayer(progress: _progress),
        ],
      ),
    );
  }
}

class _LoadingLayer extends StatelessWidget {
  const _LoadingLayer({required this.progress});

  final double progress;

  @override
  Widget build(BuildContext context) {
    final percent = progress <= 0
        ? null
        : (progress * 100).clamp(0, 100).round();
    return ColoredBox(
      color: const Color(0xFF10151F),
      child: Center(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            SizedBox(
              width: 26,
              height: 26,
              child: CircularProgressIndicator(
                strokeWidth: 2.4,
                value: progress > 0 && progress < 1 ? progress : null,
                color: AppColors.accent,
                backgroundColor: Colors.white12,
              ),
            ),
            const SizedBox(height: 14),
            const Text(
              '板图加载中，可能需要十几秒',
              style: TextStyle(color: Colors.white70, fontSize: 13),
            ),
            const SizedBox(height: 4),
            Text(
              percent == null ? '正在准备 19MB 的离线页面…' : '$percent%',
              style: const TextStyle(color: Colors.white38, fontSize: 12),
            ),
          ],
        ),
      ),
    );
  }
}
