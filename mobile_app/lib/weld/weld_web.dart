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
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:webview_flutter/webview_flutter.dart';
import 'package:webview_flutter_android/webview_flutter_android.dart';

import '../theme.dart';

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

  /// 只读文件开头这么多字节，用来找 `<head>` 的插入点。
  static const int _probeBytes = 64 * 1024;

  String? get url {
    final server = _server;
    if (server == null) return null;
    return 'http://127.0.0.1:${server.port}/board.html';
  }

  Future<String> start(String path) async {
    await stop();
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
        await _send(response, current);
        await response.close();
      } catch (_) {
        try {
          await response.close();
        } catch (_) {}
      }
    });
    return url!;
  }

  /// 流式转发文件，并在 `<head>` 之后插一段样式（原文件不动）。
  Future<void> _send(HttpResponse response, File file) async {
    final length = await file.length();
    final handle = await file.open();
    Uint8List probe;
    try {
      probe = await handle.read(length < _probeBytes ? length : _probeBytes);
    } finally {
      await handle.close();
    }
    final at = _styleInsertOffset(probe);
    final style = utf8.encode(
      '<style id="stockloc-hide">$weld3dCss</style>',
    );
    if (at == null) {
      // 结构不认识的页面：老老实实原样发，靠加载完成后的运行时注入兜底
      response.contentLength = length;
      await response.addStream(file.openRead());
      return;
    }
    response.contentLength = length + style.length;
    response.add(probe.sublist(0, at));
    response.add(style);
    await response.addStream(file.openRead(at));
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
  function text(el) {
    return ((el && (el.innerText || el.textContent)) || "")
      .replace(/\s+/g, " ").trim();
  }
  function rowRefs(tr) {
    var body = text(tr);
    var out = [];
    var re = /(^|[^A-Za-z0-9])([A-Za-z]{1,5}[0-9]{1,4})(?![0-9])/g;
    var hit;
    while ((hit = re.exec(body)) !== null) {
      var ref = hit[2].toUpperCase();
      if (out.indexOf(ref) < 0) out.push(ref);
      if (out.length > 40) break;
    }
    return out;
  }
  function rows() {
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
  function find(refs) {
    var want = [];
    for (var i = 0; i < (refs || []).length; i++) {
      var ref = (refs[i] || "").toUpperCase();
      if (ref && want.indexOf(ref) < 0) want.push(ref);
    }
    if (!want.length) return null;
    var all = rows();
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
        var cls = tr.className || "";
        var attr = tr.getAttribute("style") || "";
        var on = tr.getAttribute("aria-selected") === "true"
          || /(^|\s)(selected|active)(\s|$)/.test(cls)
          || /e6f7ff/i.test(attr);
        if (!on) continue;
        var refs = rowRefs(tr);
        if (refs.length) out.push(refs[0]);
        if (out.length >= 2) return out;
      }
    }
    return out;
  }

  // 3D 画布：拖动（位移 > 8px）不算点击；点击后读页面选中的行，
  // 什么都没选中就是「点了空白」——回传空 refs，由清单清选中。
  function bindCanvasTap() {
    var all = docs();
    for (var d = 0; d < all.length; d++) {
      var doc = all[d];
      var canvas = null;
      try {
        canvas = doc.getElementById("smt-engine-canvas")
          || doc.getElementById("physical")
          || doc.querySelector("#te canvas");
      } catch (e) {}
      if (!canvas || canvas.__weldTap) continue;
      canvas.__weldTap = true;
      (function (el) {
        var down = null;
        el.addEventListener("pointerdown", function (ev) {
          down = { x: ev.clientX, y: ev.clientY };
        }, true);
        el.addEventListener("pointerup", function (ev) {
          var start = down;
          down = null;
          if (!start) return;
          var dx = ev.clientX - start.x;
          var dy = ev.clientY - start.y;
          if (dx * dx + dy * dy > 64) return; // 8px 门槛：拖动
          setTimeout(function () {
            post({ type: "row", refs: selectedRefs() });
          }, 60);
        }, true);
      })(canvas);
    }
  }
  bindCanvasTap();

  window.__weldFocus = function (refs) {
    var tr = find(refs);
    if (!tr) return false;
    try { tr.scrollIntoView({ block: "center", inline: "nearest" }); }
    catch (e) { try { tr.scrollIntoView(); } catch (e2) {} }
    try { rowCell(tr).click(); } catch (e) {}
    return true;
  };
  window.__weldSet = function (refs, checked) {
    var tr = find(refs);
    if (!tr) return false;
    var box = tr.querySelector("input[type=checkbox]");
    if (!box) return false;
    if (!!box.checked !== !!checked) box.click();
    return true;
  };
  // 清掉页面自己的行选中态（再点一次它的行单元格，交给页面自己取消）
  window.__weldClear = function () {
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
    return cleared;
  };
  // 模式按钮被我们的样式隐藏了（offsetParent 为 null），所以不能拿可见性当条件。
  window.__weldMode = function (label) {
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
        try { nodes[i].click(); return true; } catch (e) {}
      }
    }
    return false;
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

  static bool _fit(Object? raw) =>
      _decode(raw)?['ok'] == true;

  static Map<String, dynamic>? _decode(Object? raw) {
    if (raw is Map) return {for (final e in raw.entries) '${e.key}': e.value};
    if (raw is String) {
      var text = raw.trim();
      if (text.length >= 2 && text.startsWith('"') && text.endsWith('"')) {
        text = text.substring(1, text.length - 1);
      }
      try {
        final decoded = jsonDecode(text);
        if (decoded is Map) return {for (final e in decoded.entries) '${e.key}': e.value};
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
    this.onRowTapped,
    this.onReady,
    this.onDegraded,
  });

  final String htmlPath;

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
    if (oldWidget.htmlPath != widget.htmlPath) {
      _ready = false;
      _degraded = false;
      _progress = 0;
      _failed = false;
      _boot();
    }
  }

  Future<void> _boot() async {
    try {
      final url = await _server.start(widget.htmlPath);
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
  }

  void _onMessage(String raw) {
    if (raw.isEmpty) return;
    try {
      final decoded = jsonDecode(raw);
      if (decoded is! Map) return;
      if (decoded['type'] != 'row') return;
      final refs = decoded['refs'];
      if (refs is! List) return;
      widget.onRowTapped?.call([for (final item in refs) '$item']);
    } catch (_) {}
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
  Future<bool> setWelded(List<String> refs, bool checked) async {    final web = _web;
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
          if (web != null) WebViewWidget(controller: web),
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
