import 'dart:convert';
import 'dart:io';

import 'package:crypto/crypto.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/api.dart';
import 'package:stockloc_mobile/weld/weld_source.dart';
import 'package:stockloc_mobile/weld/weld_web.dart';

String _sha(List<int> bytes) => sha256.convert(bytes).toString();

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
}
