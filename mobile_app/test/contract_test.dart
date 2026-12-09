// 契约解析测试：fixture 全部是服务端（stockloc/mobile）真实返回的响应体，
// 不是手写的示例。字段名对不上这里就会红。
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/api.dart';
import 'package:stockloc_mobile/models.dart';

Map<String, dynamic> fixture(String name) =>
    jsonDecode(File('test/fixtures/$name').readAsStringSync())
        as Map<String, dynamic>;

void main() {
  group('数量显示（契约 §7.7）', () {
    test('未知数量显示 —，不是 0', () {
      expect(formatQty(null), '—');
    });

    test('整数去掉 .0', () {
      expect(formatQty(100), '100');
      expect(formatQty(100.0), '100');
    });

    test('小数最多 3 位且去掉结尾 0', () {
      expect(formatQty(0.5), '0.5');
      expect(formatQty(1.23456), '1.235');
      expect(formatQty(2.50), '2.5');
    });
  });

  group('GET /api/health', () {
    final health = HealthInfo.fromJson(fixture('health.json'));

    test('公开字段', () {
      expect(health.ok, isTrue);
      expect(health.app, '库位管家 StockLoc');
      expect(health.api, 1);
      expect(health.schema, 2);
      expect(health.tls, isFalse);
      expect(health.needsPair, isTrue);
      expect(health.serverTime, '2026-10-31T04:36:17Z');
    });
  });

  group('POST /api/pair', () {
    final pair = PairResult.fromJson(fixture('pair.json'));

    test('token 只出现这一次，server/device 嵌套', () {
      expect(pair.token, startsWith('TESTTOKEN_'));
      expect(pair.tokenId, '3f9a1c2e');
      expect(pair.serverName, '库位管家 StockLoc');
      expect(pair.api, 1);
      expect(pair.deviceName, 'Pixel 8');
    });
  });

  group('GET /api/inventory/search', () {
    test('q=10K 的字段与契约 §3.3 一致', () {
      final result = SearchResult.fromJson(fixture('search.json'));
      expect(result.totalEstimate, 2);
      expect(result.hasMore, isFalse);
      expect(result.cursor, 'o2');

      final item = result.items.first;
      expect(item.pn, '10K');
      expect(item.name, '贴片电阻');
      expect(item.nameText, '电阻 › 贴片电阻');
      expect(item.qty, 50);
      expect(item.unit, '个');
      expect(item.spec, '0805');
      expect(item.voltage, '50V');
      expect(item.lcsc, 'C25804');
      expect(item.note, '');
      expect(item.boxUid, isNotEmpty);
      expect(item.boxName, '电阻盒 · 28格');
      expect(item.row, 3);
      expect(item.col, 1);
      expect(item.label, '23');
      expect(item.cellNumber, 23);
    });

    test('qty: null 解析成 null（不是 0）', () {
      final result = SearchResult.fromJson(fixture('search_label.json'));
      expect(result.items.single.label, '1-7');
      expect(result.items.single.qty, isNull);
      expect(formatQty(result.items.single.qty), '—');
    });
  });

  group('GET /api/boxes', () {
    final list = BoxList.fromJson(fixture('boxes.json'));

    test('分区块、封面 URL、box_rev', () {
      expect(list.boxes, hasLength(2));
      final box = list.boxes.last;
      expect(box.name, '贴片元件盒 · 56格');
      expect(box.rows, 7);
      expect(box.cols, 8);
      expect(box.blocks, 2);
      expect(box.storageType, '编带');
      expect(box.blockWidth, 4);
      expect(box.filled + box.empty, box.cells);
      expect(box.thumbUrl, '/api/boxes/${box.uid}/thumb.png');
      expect(box.boxRev, isNotEmpty);
      expect(box.hasPhoto, isFalse);
      expect(box.photoUrl, '');
    });
  });

  group('GET /api/boxes/{uid}/grid', () {
    final grid = BoxGrid.fromJson(fixture('grid.json'));

    test('给全量格位，label 由服务端算', () {
      expect(grid.cells, hasLength(56));
      expect(grid.cells, hasLength(grid.rows * grid.cols));
      final nullQty = grid.cells.firstWhere((cell) => cell.pn == '100nF');
      expect(nullQty.has, isTrue);
      expect(nullQty.qty, isNull);
      expect(nullQty.label, '1-7');
      final filled = grid.cells.firstWhere((cell) => cell.pn == '10K');
      expect(filled.qty, 100);
      final empty = grid.cells.first;
      expect(empty.has, isFalse);
      expect(empty.pn, '');
      expect(empty.qty, isNull);
    });
  });

  group('GET /api/slots/{uid}/{row}/{col}', () {
    test('有料格：cell + part + same_pn + pending + base.hlc', () {
      final slot = SlotDetail.fromJson(fixture('slot.json'));
      expect(slot.label, '2-3');
      expect(slot.cellNumber, 7);
      expect(slot.isEmpty, isFalse);
      expect(slot.cell!.pn, '10K');
      expect(slot.cell!.qty, 100);
      expect(slot.cell!.spec, '0805');
      expect(slot.cell!.voltage, '50V');
      expect(slot.part!.lcsc, 'C25804');
      expect(slot.part!.nameText, '电阻 › 贴片电阻');
      expect(slot.samePn.single.label, '23');
      expect(slot.samePn.single.qty, 50);
      expect(slot.pending.single.basePn, '22uF');
      expect(slot.writable, isFalse);
    });

    test('料号没建档时 part 为 null；待入库匹配按 pn 过滤', () {
      final slot = SlotDetail.fromJson(fixture('slot_nopart.json'));
      expect(slot.part, isNull);
      expect(slot.cell!.pn, '100nF');
      // 待入库里是 22uF 0805，与本格 100nF 无关 → 不显示
      expect(slot.pending, hasLength(1));
      expect(slot.matchingPending, isEmpty);
    });
  });

  group('错误体（契约 §1.7）', () {
    test('401 unauthorized', () {
      final error = ApiException.fromResponse(
        401,
        fixture('error_unauthorized.json'),
      );
      expect(error.status, 401);
      expect(error.code, 'unauthorized');
      expect(friendlyError(error), contains('重新配对'));
    });

    test('404 not_found', () {
      final error = ApiException.fromResponse(
        404,
        fixture('error_not_found.json'),
      );
      expect(error.code, 'not_found');
      expect(error.message, '盒子不存在');
    });

    test('422 validation', () {
      final error = ApiException.fromResponse(
        422,
        fixture('error_validation.json'),
      );
      expect(error.code, 'validation');
      expect(error.message, '行列越界');
    });
  });

  group('base_url 规范化（契约 §1.1）', () {
    test('补 scheme、去结尾斜杠、缺端口补 8760', () {
      expect(
        ApiClient.normalizeBaseUrl('192.168.1.5:8760'),
        'http://192.168.1.5:8760',
      );
      expect(
        ApiClient.normalizeBaseUrl('192.168.1.5'),
        'http://192.168.1.5:8760',
      );
      expect(
        ApiClient.normalizeBaseUrl('http://stockloc.local:8760/'),
        'http://stockloc.local:8760',
      );
      expect(
        ApiClient.normalizeBaseUrl('http://stockloc.local'),
        'http://stockloc.local:8760',
      );
    });
  });
}
