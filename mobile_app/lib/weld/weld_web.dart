/// 板图：用 WebView 打开用户导入的立创离线 HTML（3D / 简图都是页面自带的）。
///
/// 只做三件事，**不往页面里插列、不改样式、不改 DOM 结构**：
/// 1. 用本机 HTTP 服务把 HTML 喂给 WebView（`file://` 会挡住页面的 fetch/3D 预加载）；
/// 2. 监听页面里的行点击（capture 阶段只读、不拦截），把位号回传给清单；
/// 3. 清单点某行时，滚动到页面那一行并点它自己的行单元格；勾选「已焊」时
///    单向驱动页面里那一行的原生 checkbox（原生事件不回写）。
library;

import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:webview_flutter/webview_flutter.dart';
import 'package:webview_flutter_android/webview_flutter_android.dart';

import '../theme.dart';

/// 本机环回 HTTP 服务：只服务一份 HTML。
///
/// 电脑端焊接页也是这么做的（`weld_page._load_via_http`）：`file://` 下页面
/// 的 fetch 会被浏览器安全策略挡住，3D 预览会黑屏。
class WeldHtmlServer {
  HttpServer? _server;
  File? _file;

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
        response.contentLength = await current.length();
        await response.addStream(current.openRead());
        await response.close();
      } catch (_) {
        try {
          await response.close();
        } catch (_) {}
      }
    });
    return url!;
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
  window.__weldMode = function (label) {
    var nodes = [];
    var all = docs();
    for (var d = 0; d < all.length; d++) {
      try {
        nodes = nodes.concat(Array.prototype.slice.call(
          all[d].querySelectorAll("div,button,a,span")));
      } catch (e) {}
    }
    for (var i = 0; i < nodes.length; i++) {
      if (text(nodes[i]) === label && nodes[i].offsetParent !== null) {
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

/// 板图组件。页面自己管 3D/简图切换，这里只负责加载、进度与桥接。
class WeldBoardView extends StatefulWidget {
  const WeldBoardView({
    super.key,
    required this.htmlPath,
    this.onRowTapped,
    this.onReady,
  });

  final String htmlPath;

  /// 页面里点了某一行：回传这一行的位号（清单据此高亮）。
  final void Function(List<String> refs)? onRowTapped;

  /// 页面加载完、桥注入后回调。
  final VoidCallback? onReady;

  @override
  State<WeldBoardView> createState() => WeldBoardViewState();
}

class WeldBoardViewState extends State<WeldBoardView> {
  final WeldHtmlServer _server = WeldHtmlServer();
  WebViewController? _web;
  double _progress = 0;
  bool _failed = false;
  bool _ready = false;
  String? _error;
  bool _started = false;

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
      if (!mounted) return;
      setState(() => _ready = true);
      widget.onReady?.call();
    } catch (_) {}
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

  Future<void> reload() async {
    final web = _web;
    if (web == null) {
      await _boot();
      return;
    }
    setState(() {
      _ready = false;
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
