import 'dart:convert';
import 'dart:io';
import 'dart:math' as math;

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:stockloc_mobile/ai/slot_writer.dart';
import 'package:stockloc_mobile/api.dart';

const _uid = 'f2de966ed81d4027ace1f8a9d10d576a';
const _jsonHeaders = {'content-type': 'application/json; charset=utf-8'};

const _slotJson = '''
{"box_uid":"$_uid","row":1,"col":2,"label":"2-3","cell":null,
 "base":{"hlc":{"pn":null,"qty":"HLC-QTY","note":null,"spec":null,
                "voltage":null,"*":"HLC-ALL"}}}
''';

const _writeOk = '''
{"api":1,"applied":true,"replayed":false,"intent_id":"x",
 "box_uid":"$_uid","row":1,"col":2,"label":"2-3",
 "cell":{"pn":"10K","qty":80,"note":"","spec":"0805","voltage":"50V"}}
''';

http.Response _ok(String body) =>
    http.Response(body, 200, headers: _jsonHeaders);

http.Response _err(int status, String code, String message) => http.Response(
      jsonEncode({
        'error': {'code': code, 'message': message}
      }),
      status,
      headers: _jsonHeaders,
    );

void main() {
  ApiClient apiWith(http.Client client) => ApiClient(
        baseUrl: 'http://pc.test:8760',
        token: 'TOK',
        clientVersion: 'stockloc-flutter/test',
        client: client,
      );

  test('字段级写入：pn + qty，带 base.hlc 与 intent_id', () async {
    final patches = <http.Request>[];
    final mock = MockClient((request) async {
      if (request.method == 'GET') return _ok(_slotJson);
      patches.add(request);
      return _ok(_writeOk);
    });
    final writer = HttpSlotWriter(apiWith(mock), clientFactory: () => mock);

    final result = await writer.write(const SlotWrite(
      boxUid: _uid,
      row: 1,
      col: 2,
      pn: '10K',
      qty: 80,
      intentId: '9f2c4a1e8b7d4c0fa1b2c3d4e5f60718',
    ));

    expect(result.ok, isTrue);
    expect(result.message, contains('10K'));
    expect(patches, hasLength(1));
    final request = patches.single;
    expect(request.method, 'PATCH');
    expect(request.url.path, '/api/slots/$_uid/1/2');
    expect(request.headers['Authorization'], 'Bearer TOK');
    expect(request.headers['X-StockLoc-Write'], '1');
    expect(request.headers['Content-Type'], startsWith('application/json'));

    final body = jsonDecode(request.body) as Map<String, dynamic>;
    expect(body['set'], {'pn': '10K', 'qty': 80});
    expect(body['intent_id'], '9f2c4a1e8b7d4c0fa1b2c3d4e5f60718');
    expect(body['action'], '手机拍照识图写入');
    final hlc = (body['base'] as Map)['hlc'] as Map;
    expect(hlc, {'pn': null, 'qty': 'HLC-QTY'});
    expect(hlc.containsKey('*'), isFalse);
  });

  test('数量留空 = 不出现 qty 键（只改料号）', () async {
    final bodies = <Map<String, dynamic>>[];
    final mock = MockClient((request) async {
      if (request.method == 'GET') return _ok(_slotJson);
      bodies.add(jsonDecode(request.body) as Map<String, dynamic>);
      return _ok(_writeOk);
    });
    final writer = HttpSlotWriter(apiWith(mock), clientFactory: () => mock);

    await writer.write(const SlotWrite(
      boxUid: _uid,
      row: 1,
      col: 2,
      pn: '1K',
      intentId: 'abcdefgh12345678',
    ));

    expect(bodies.single['set'], {'pn': '1K'});
    expect((bodies.single['base'] as Map)['hlc'], {'pn': null});
  });

  test('标为空：set.pn=""，base.hlc 额外带上整行墓碑 *', () async {
    final bodies = <Map<String, dynamic>>[];
    final mock = MockClient((request) async {
      if (request.method == 'GET') return _ok(_slotJson);
      bodies.add(jsonDecode(request.body) as Map<String, dynamic>);
      return _ok('{"applied":true,"replayed":false,"cell":null}');
    });
    final writer = HttpSlotWriter(apiWith(mock), clientFactory: () => mock);

    final result = await writer.write(const SlotWrite(
      boxUid: _uid,
      row: 1,
      col: 2,
      pn: '',
      qty: 99,
      intentId: 'abcdefgh12345678',
    ));

    expect(result.ok, isTrue);
    expect(result.message, '已清空');
    final body = bodies.single;
    expect(body['set'], {'pn': ''});
    expect((body['base'] as Map)['hlc'], {
      'pn': null,
      '*': 'HLC-ALL',
    });
  });

  test('429 / 503 重试复用同一个 intent_id', () async {
    final patches = <http.Request>[];
    final sleeps = <Duration>[];
    final mock = MockClient((request) async {
      if (request.method == 'GET') return _ok(_slotJson);
      patches.add(request);
      if (patches.length == 1) {
        return http.Response(
          '{"error":{"code":"busy","message":"queue full"}}',
          503,
          headers: {'retry-after': '1', ..._jsonHeaders},
        );
      }
      return _ok(_writeOk);
    });
    final writer = HttpSlotWriter(
      apiWith(mock),
      clientFactory: () => mock,
      sleep: (delay) async => sleeps.add(delay),
    );

    final result = await writer.write(const SlotWrite(
      boxUid: _uid,
      row: 1,
      col: 2,
      pn: '10K',
      qty: 80,
      intentId: 'fixed-intent-0001',
    ));

    expect(result.ok, isTrue);
    expect(patches, hasLength(2));
    expect(sleeps, [const Duration(seconds: 1)]);
    final first = jsonDecode(patches[0].body) as Map<String, dynamic>;
    final second = jsonDecode(patches[1].body) as Map<String, dynamic>;
    expect(first['intent_id'], 'fixed-intent-0001');
    expect(second['intent_id'], 'fixed-intent-0001');
    expect(first, second);
  });

  test('409 conflict_stale 给出重新读取的提示', () async {
    final mock = MockClient((request) async {
      if (request.method == 'GET') return _ok(_slotJson);
      return _err(409, 'conflict_stale', '这个格位在你离线期间被改过');
    });
    final writer = HttpSlotWriter(apiWith(mock), clientFactory: () => mock);

    final result = await writer.write(const SlotWrite(
      boxUid: _uid,
      row: 1,
      col: 2,
      pn: '10K',
      intentId: 'abcdefgh12345678',
    ));
    expect(result.ok, isFalse);
    expect(result.status, 409);
    expect(result.code, 'conflict_stale');
    expect(result.message, contains('被改过'));
  });

  test('412 缺前置版本也提示重新读取', () async {
    final mock = MockClient((request) async {
      if (request.method == 'GET') return _ok(_slotJson);
      return _err(412, 'precondition_required', '缺少 base.hlc');
    });
    final writer = HttpSlotWriter(apiWith(mock), clientFactory: () => mock);

    final result = await writer.write(const SlotWrite(
      boxUid: _uid,
      row: 1,
      col: 2,
      pn: '10K',
      intentId: 'abcdefgh12345678',
    ));
    expect(result.ok, isFalse);
    expect(result.status, 412);
    expect(result.message, contains('重新读取'));
  });

  test('读详情被吊销（401）：不提交，直接提示重新配对', () async {
    var patches = 0;
    final mock = MockClient((request) async {
      if (request.method == 'GET') {
        return _err(401, 'unauthorized', 'revoked');
      }
      patches += 1;
      return _ok(_writeOk);
    });
    final writer = HttpSlotWriter(apiWith(mock), clientFactory: () => mock);

    final result = await writer.write(const SlotWrite(
      boxUid: _uid,
      row: 1,
      col: 2,
      pn: '10K',
      intentId: 'abcdefgh12345678',
    ));
    expect(result.ok, isFalse);
    expect(result.status, 401);
    expect(result.message, contains('重新配对'));
    expect(patches, 0);
  });

  test('读不到 base.hlc 时裸提交（服务端会 412）', () async {
    final bodies = <Map<String, dynamic>>[];
    final mock = MockClient((request) async {
      if (request.method == 'GET') throw const SocketException('no route');
      bodies.add(jsonDecode(request.body) as Map<String, dynamic>);
      return _ok(_writeOk);
    });
    final writer = HttpSlotWriter(apiWith(mock), clientFactory: () => mock);

    final result = await writer.write(const SlotWrite(
      boxUid: _uid,
      row: 1,
      col: 2,
      pn: '10K',
      intentId: 'abcdefgh12345678',
    ));
    expect(result.ok, isTrue);
    expect(bodies.single.containsKey('base'), isFalse);
  });

  test('回放响应 replay 标记', () async {
    final mock = MockClient((request) async {
      if (request.method == 'GET') return _ok(_slotJson);
      return _ok('{"applied":true,"replayed":true,"cell":{"pn":"10K"}}');
    });
    final writer = HttpSlotWriter(apiWith(mock), clientFactory: () => mock);
    final result = await writer.write(const SlotWrite(
      boxUid: _uid,
      row: 1,
      col: 2,
      pn: '10K',
      intentId: 'abcdefgh12345678',
    ));
    expect(result.ok, isTrue);
    expect(result.replayed, isTrue);
  });

  test('连不上电脑：返回 network 结果而不是抛异常', () async {
    final mock = MockClient((_) async => throw const SocketException('down'));
    final writer = HttpSlotWriter(apiWith(mock), clientFactory: () => mock);
    final result = await writer.write(const SlotWrite(
      boxUid: _uid,
      row: 1,
      col: 2,
      pn: '10K',
      intentId: 'abcdefgh12345678',
    ));
    expect(result.ok, isFalse);
    expect(result.status, isNull);
    expect(result.code, 'network');
  });

  test('intent_id：32 位 hex，可复现', () {
    final id = newIntentId(random: math.Random(7));
    expect(id, hasLength(32));
    expect(RegExp(r'^[0-9a-f]{32}$').hasMatch(id), isTrue);
    expect(newIntentId(random: math.Random(7)), id);
    expect(newIntentId(), isNot(newIntentId()));
  });
}
