import 'dart:convert';
import 'dart:io';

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
