import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/api.dart';
import 'package:stockloc_mobile/weld/weld_source.dart';
import 'package:stockloc_mobile/weld/weld_web.dart';

String _sha(List<int> bytes) => sha256.convert(bytes).toString();

/// 「只留 3D」必须藏掉的立创界面（相机在手机版布局里实测过的选择器）。
const List<String> _hiddenSelectors = [
  'html,body',
  '#smt-ui-container{position:fixed!important',
  '#smt-ui-container>.container_nNYA->*:not(.content_-9EvQ){display:none!important;}',
  'nav,.eda-nav,#toolbar',
  '[class*="matchingTools-header"]',
  '[class*="smt-preview-header-wrap"]',
  '[class*="layout-toggler-box"]',
  '[class*="layout-toggler-control"]',
  '[class*="tab_right"]',
  '[class*="smt-layout-left"]',
  '[class*="smt-layout-right"]',
  '[class*="left-container"]',
  '[class*="router-switch"]',
  '[class*="table-head"]',
  '[class*="bom-table"]',
  '[class*="smt_layout_bottom"]',
  '[class*="panel_operation"]',
  '[class*="operation-panel"]',
  '[class*="operation_panel"]',
  '[class*="panel-operation"]',
  '[title*="旋转"]',
  '[title*="翻转"]',
  '[aria-label*="Rotate"]',
  '[class*="weld_phone_header"]',
  '#bom-table,#resizeTable,#founded',
  '#te{position:fixed!important;inset:0!important;width:100vw!important;height:100vh!important;',
  '::-webkit-scrollbar{display:none!important;width:0!important;height:0!important;}',
  'z-index:2147483000!important;',
];

void main() {
  group('板图不碰页面结构', () {
    test('桥接脚本里没有插入/删除/改样式/改属性的调用', () {
      const forbidden = [
        'appendChild',
        'insertBefore',
        'removeChild',
        'replaceChild',
        'innerHTML',
        'outerHTML',
        'insertAdjacent',
        'setAttribute',
        'removeAttribute',
        'classList.add',
        'classList.remove',
        'style.',
        'colgroup',
        'createElement',
      ];
      for (final needle in forbidden) {
        expect(
          weldBridgeJs.contains(needle),
          isFalse,
          reason: '桥接脚本不应该出现 $needle（电脑端就是注入列被判重做的）',
        );
      }
      // 只允许这些交互：滚到行、点行、点原生 checkbox、点模式按钮、数 canvas
      expect(weldBridgeJs.contains('scrollIntoView'), isTrue);
      expect(weldBridgeJs.contains('addEventListener'), isTrue);
      expect(weldBridgeJs.contains('box.click()'), isTrue);
    });

    test('本机服务只读原文件：字节不变，只服务 /board.html', () async {
      final dir = await Directory.systemTemp.createTemp('weld_web');
      final file = File('${dir.path}/board.html')
        ..writeAsStringSync('<html><body>board</body></html>');
      final before = _sha(await file.readAsBytes());

      final server = WeldHtmlServer();
      final url = await server.start(file.path);
      try {
        final client = HttpClient();
        final request = await client.getUrl(Uri.parse(url));
        final response = await request.close();
        expect(response.statusCode, 200);
        final body = await response.transform(utf8.decoder).join();
        expect(body, contains('board'));

        final missing = await (await client.getUrl(
          Uri.parse(server.url!.replaceFirst('/board.html', '/x')),
        )).close();
        expect(missing.statusCode, 404);
        await missing.drain<void>();
        client.close();
      } finally {
        await server.stop();
      }
      expect(_sha(await file.readAsBytes()), before);
      dir.deleteSync(recursive: true);
    });

    test('发送时在 <head> 后插入「只留 3D」的样式，文件本身不变', () async {
      final dir = await Directory.systemTemp.createTemp('weld_head');
      final file = File('${dir.path}/board.html')
        ..writeAsStringSync(
          '<html><head><title>t</title></head><body>board</body></html>',
        );
      final before = _sha(await file.readAsBytes());

      final server = WeldHtmlServer();
      final url = await server.start(file.path);
      try {
        final client = HttpClient();
        final response = await (await client.getUrl(Uri.parse(url))).close();
        final body = await response.transform(utf8.decoder).join();
        // 必须在 <head> 里、页面脚本之前：3D 引擎按初始化时的画布尺寸取景
        expect(body, contains('<html><head><style id="stockloc-hide">'));
        expect(body, contains('#te{position:fixed!important'));
        expect(body.indexOf('<style'), lessThan(body.indexOf('<title>')));
        client.close();
      } finally {
        await server.stop();
      }

      expect(_sha(await file.readAsBytes()), before);
      dir.deleteSync(recursive: true);
    });

    test('认不出结构的页面原样发，靠加载后的运行时注入兜底', () async {
      final dir = await Directory.systemTemp.createTemp('weld_head2');
      const html = '<div>board</div>';
      final file = File('${dir.path}/board.html')..writeAsStringSync(html);

      final server = WeldHtmlServer();
      final url = await server.start(file.path);
      try {
        final client = HttpClient();
        final response = await (await client.getUrl(Uri.parse(url))).close();
        final body = await response.transform(utf8.decoder).join();
        expect(body, html);
        client.close();
      } finally {
        await server.stop();
      }
      dir.deleteSync(recursive: true);
    });
  });


  group('渲染脚本 / gzip', () {
    test('画质：把 devicePixelRatio 封顶到画质档，0 = 不改', () {
      expect(weldPerfJs(dprCap: 1.5), contains('var CAP = 1.5'));
      expect(weldPerfJs(dprCap: 2.0), contains('var CAP = 2.0'));
      expect(weldPerfJs(dprCap: 3.0), contains('var CAP = 3.0'));
      // 0 = 探针基线：不碰 devicePixelRatio
      expect(weldPerfJs(dprCap: 0), contains('var CAP = 0'));
      expect(weldPerfJs(dprCap: 1.5), contains('devicePixelRatio'));
      // 空闲暂停 + 帧率统计都在
      expect(weldPerfJs(dprCap: 1.5), contains('__weldPause'));
      expect(weldPerfJs(dprCap: 1.5), contains('setTimeout(pauseNow, 1500)'));
      expect(weldPerfJs(dprCap: 1.5), contains('__weldFramesStart'));
      expect(
        weldPerfJs(dprCap: 1.5, pause: false),
        contains('allowPause = false'),
      );
    });

    test('桥：聚焦前先唤醒渲染循环（空闲暂停时改状态也要出帧）', () {
      // 高亮「点了不亮」的根因：rAF 被空闲暂停，JS 改完选中没有下一帧
      expect(weldBridgeJs, contains('function wake()'));
      expect(weldBridgeJs, contains('window.__weldResume'));
      expect(weldBridgeJs, contains('repaint()'));
      // 程序化动作都要先 wake
      for (final fn in ['__weldFocus', '__weldSet', '__weldClear', '__weldMode']) {
        final at = weldBridgeJs.indexOf('window.$fn = function');
        expect(at, greaterThan(0), reason: fn);
        final body = weldBridgeJs.substring(at, at + 120);
        expect(body, contains('wake()'), reason: '$fn 没唤醒渲染循环');
      }
    });

    test('桥：位号索引只建一次，文本用 textContent（innerText 会强制 reflow）', () {
      expect(weldBridgeJs, contains('var rowIndex = null;'));
      expect(weldBridgeJs, contains('window.__weldReindex'));
      expect(weldBridgeJs, contains('el.textContent || el.innerText'));
      expect(weldBridgeJs.contains('el.innerText || el.textContent'), isFalse);
    });

    test('桥：行文本按文本节点拼，位号不会和「N个器件」粘在一起', () {
      // 真机：只有 1 颗的行（「R32」+「1个器件」）整组找不到，
      // 因为 textContent 把相邻 span 直接连成了 R321 / C132。
      expect(weldBridgeJs, contains('function rowText(el)'));
      expect(weldBridgeJs, contains('parts.push(n.nodeValue)'));
      expect(weldBridgeJs, contains('parts.join(" ")'));
      expect(weldBridgeJs, contains('var body = rowText(tr);'));
      // 进索引 / 数高亮的位号必须走 rowText，不能再退回整行 textContent
      expect(weldBridgeJs.contains('var body = text(tr);'), isFalse);
    });

    test('桥：BOOT / RES / 测试点这类没有数字的位号也能认出来', () {
      expect(weldBridgeJs, contains('var token = (spans[s].textContent'));
      expect(weldBridgeJs, contains('token === "、"'));
    });

    test('桥：高亮上屏后回传 timing（两帧后）', () {
      expect(weldBridgeJs, contains('type: "focused"'));
      expect(weldBridgeJs, contains('ts: Date.now()'));
    });

    test('桥：拖动 = 平移（不转视角），双指仍交给页面缩放', () {
      expect(weldBridgeJs, contains('dragPan'));
      expect(weldBridgeJs, contains('__weldView'));
      // 平移走页面引擎的相机通道：永远铺满画布，放大后拖动也不会露出画布边
      // （1.1.12 试过改画布 translate3d，跟手但会把画布边缘露出来 → 模型显示不全）
      expect(weldBridgeJs, contains('/engine/camera/move'));
      expect(weldBridgeJs, contains('_MSG_BUS_'));
      expect(weldBridgeJs.contains('style.transform'), isFalse);
      // 单指移动必须被拦掉（否则页面会转），双指放行（缩放/平移）
      for (final name in ['pointermove', 'touchmove', 'touchstart', 'touchend']) {
        expect(weldBridgeJs, contains('"$name"'), reason: '缺 $name');
      }
      expect(weldBridgeJs, contains('preventDefault()'));
      expect(weldBridgeJs, contains('stopPropagation()'));
      expect(weldBridgeJs, contains('ev.touches.length >= 2'));
      expect(weldBridgeJs.contains('MouseEvent("click"'), isFalse);
      expect(weldBridgeJs, contains('> 64'));
    });

    test('桥：能数出这一组当前亮了几颗（__weldCount）', () {
      expect(weldBridgeJs, contains('window.__weldCount'));
      expect(weldBridgeJs, contains('function rowSelected(tr)'));
      expect(weldBridgeJs, contains('total: total, lit: on ? total : 0'));
    });


    test('桥：3D 首帧回传时间戳，并允许启动空闲暂停', () {
      expect(weldBridgeJs, contains('__weldTiming'));
      expect(weldBridgeJs, contains("type: \"timing\""));
      expect(weldBridgeJs, contains('__weldAllowPause'));
    });

    test('gzip：支持时压缩发送，Content-Length 是压缩后的长度', () async {
      final dir = await Directory.systemTemp.createTemp('weld_gz');
      addTearDown(() {
        if (dir.existsSync()) dir.deleteSync(recursive: true);
      });
      final payload = 'x' * 20000;
      final file = File('${dir.path}/board.html')
        ..writeAsStringSync(
          '<html><head><title>t</title></head><body>$payload</body></html>',
        );
      final before = _sha(await file.readAsBytes());
      final originalLength = await file.length();

      final server = WeldHtmlServer();
      final url = await server.start(file.path, quality: 1.5);
      try {
        final client = HttpClient()..autoUncompress = false;
        final request = await client.getUrl(Uri.parse(url));
        request.headers.set('accept-encoding', 'gzip');
        final response = await request.close();
        expect(response.headers.value('content-encoding'), 'gzip');
        final raw = await response.fold<List<int>>(
          <int>[],
          (all, chunk) => all..addAll(chunk),
        );
        expect(response.contentLength, raw.length);
        final body = utf8.decode(gzip.decoder.convert(Uint8List.fromList(raw)));
        client.close();

        // 压缩后的字节确实比原文件小，内容还是注入了样式的页面
        expect(raw.length, lessThan(originalLength ~/ 2));
        expect(body, contains('<style id="stockloc-hide">'));
        expect(body, contains('id="stockloc-perf"'));
        expect(body, contains(payload));
      } finally {
        await server.stop();
      }

      // 原文件一个字节都没改；压缩结果落在旁边做缓存
      expect(_sha(await file.readAsBytes()), before);
      expect(
        File('${file.path}.q1_5.stockloc.gz').existsSync(),
        isTrue,
        reason: '按画质缓存压缩结果，只压一次',
      );
    });

    test('不接受 gzip 的客户端回退原文件（不压缩）', () async {
      final dir = await Directory.systemTemp.createTemp('weld_nogz');
      addTearDown(() {
        if (dir.existsSync()) dir.deleteSync(recursive: true);
      });
      final file = File('${dir.path}/board.html')
        ..writeAsStringSync(
          '<html><head><title>t</title></head><body>${'y' * 5000}</body></html>',
        );

      final server = WeldHtmlServer();
      final url = await server.start(file.path, quality: 1.5);
      try {
        final client = HttpClient();
        final request = await client.getUrl(Uri.parse(url));
        request.headers.set('accept-encoding', 'identity');
        final response = await request.close();
        expect(response.headers.value('content-encoding'), isNull);
        final body = await response.transform(utf8.decoder).join();
        client.close();
        expect(body, contains('<style id="stockloc-hide">'));
      } finally {
        await server.stop();
      }
    });
  });

  group('局域网取文件', () {
    test('解析电脑返回的导出列表', () {
      final items = parseExports(
        jsonEncode({
          'exports': [
            {'name': 'InteractiveBOM_PCB1.html', 'size': 19153993},
            {'name': 'x.html'},
          ],
        }),
      );
      expect(items, hasLength(2));
      expect(items.first.name, 'InteractiveBOM_PCB1.html');
      expect(items.first.size, 19153993);
      expect(items.last.size, 0);
      expect(parseExports('{}'), isEmpty);
    });

    test('电脑端没有这个接口：给出可照做的说明', () {
      final message = exportApiMissingMessage(
        ApiException(status: 404, code: 'not_found', message: 'not_found'),
      );
      expect(message, contains('/api/weld/exports'));
      expect(message, contains('从本机文件导入'));
    });
  });

  group('只留 3D 的注入', () {
    test('样式里有全部要藏掉的立创界面，并且逐字进了下发脚本', () {
      for (final selector in _hiddenSelectors) {
        expect(weld3dCss, contains(selector), reason: '缺 $selector');
        expect(
          weld3dJs(),
          contains(selector),
          reason: '注入脚本里要逐字带着 $selector（不做转义，方便对照实测）',
        );
      }
      expect(weld3dJs(), contains('document.getElementById("stockloc-hide")'));
      expect(weld3dJs(), contains('window.dispatchEvent(new Event("resize"))'));
    });

    test('降级样式只放行原生按钮那一排，3D 让出 40px', () {
      expect(weld3dDegradedCss, contains('display:flex!important'));
      expect(weld3dDegradedCss, contains('top:40px!important'));
      expect(weld3dJs(degraded: true), contains(weld3dDegradedCss));
      expect(weld3dJs(degraded: false), isNot(contains('top:40px!important')));
    });

    test('切换顺序：先注入样式、再点 3D', () async {
      final sent = <String>[];
      final injection = WeldInjection(
        run: (js) async {
          sent.add(js);
          return null;
        },
      );
      await injection.boot();

      expect(sent, hasLength(2));
      expect(sent[0], contains('stockloc-hide'));
      expect(sent[0], contains('#te{position:fixed!important'));
      expect(sent[1], weld3dEnsure3dJs);
      expect(sent[1], contains('canvas-mode-3D'));
    });

    test('自检通过：不再下发任何脚本', () async {
      final sent = <String>[];
      final injection = WeldInjection(
        delay: Duration.zero,
        run: (js) async {
          sent.add(js);
          return '{"ok":true,"width":450,"height":900}';
        },
      );
      expect(await injection.verify(), isTrue);
      expect(sent, hasLength(1));
      expect(sent.single, weld3dFitJs);
    });

    test('自检不过（没 canvas / 没铺满）：换成降级样式并退回简图', () async {
      final sent = <String>[];
      final injection = WeldInjection(
        delay: Duration.zero,
        run: (js) async {
          sent.add(js);
          return '{"ok":false,"reason":"no-canvas","width":0,"height":0}';
        },
      );
      expect(await injection.verify(), isFalse);
      expect(sent, hasLength(3));
      expect(sent[1], contains('display:flex!important'));
      expect(sent[1], contains('#te{top:40px!important'));
      expect(sent[2], contains('__weldMode("简图")'));
    });

    test('自检脚本的门槛是 90% 宽、60% 高', () {
      expect(weld3dFitJs, contains('vw * 0.9'));
      expect(weld3dFitJs, contains('vh * 0.6'));
      expect(weld3dFitJs, contains('getBoundingClientRect'));
    });

    test('自检结果既能是字符串也能是 Map', () async {
      for (final payload in <Object>[
        '{"ok":true}',
        {'ok': true},
      ]) {
        final injection = WeldInjection(
          delay: Duration.zero,
          run: (js) async => payload,
        );
        expect(await injection.verify(), isTrue, reason: '$payload');
      }
    });
  });
}
