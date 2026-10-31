// 请求构造测试：用 MockClient 抓真实发出的 URL / 头 / 体，
// 逐条和 docs/手机API契约.md 附录 B 的路径对齐。
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:stockloc_mobile/api.dart';

String fixtureText(String name) =>
    File('test/fixtures/$name').readAsStringSync();

http.Response jsonResponse(String name, [int status = 200]) => http.Response(
      fixtureText(name),
      status,
      headers: {'content-type': 'application/json; charset=utf-8'},
    );

void main() {
  const base = 'http://192.168.1.5:8760';

  test('GET /api/health 不带 token', () async {
    late http.Request seen;
    final api = ApiClient(
      baseUrl: base,
      client: MockClient((request) async {
        seen = request;
        return jsonResponse('health.json');
      }),
    );
    final health = await api.health();
    expect(seen.method, 'GET');
    expect(seen.url.toString(), '$base/api/health');
    expect(seen.headers.containsKey('Authorization'), isFalse);
    expect(health.appVersion, '0.1.0');
  });

  test('POST /api/pair 的请求体字段与 §2.2 一致', () async {
    late http.Request seen;
    final api = ApiClient(
      baseUrl: base,
      client: MockClient((request) async {
        seen = request;
        return jsonResponse('pair.json');
      }),
    );
    final pair = await api.pair(
      code: '402913',
      deviceName: 'Pixel 8',
      platform: 'Android 14',
    );
    expect(seen.method, 'POST');
    expect(seen.url.path, '/api/pair');
    expect(seen.headers['Content-Type'], startsWith('application/json'));
    expect(jsonDecode(seen.body), {
      'code': '402913',
      'device_name': 'Pixel 8',
      'platform': 'Android 14',
    });
    expect(pair.token, isNotEmpty);
  });

  test('GET /api/inventory/search 的 q/limit/cursor', () async {
    late http.Request seen;
    final api = ApiClient(
      baseUrl: base,
      token: 'TOK',
      client: MockClient((request) async {
        seen = request;
        return jsonResponse('search.json');
      }),
    );
    final result = await api.search(q: '10K', limit: 50);
    expect(seen.url.path, '/api/inventory/search');
    expect(seen.url.queryParameters, {'q': '10K', 'limit': '50'});
    expect(seen.headers['Authorization'], 'Bearer TOK');
    expect(result.items, hasLength(2));

    await api.search(q: '10K', cursor: 'o50');
    expect(seen.url.queryParameters['cursor'], 'o50');
  });

  test('GET /api/boxes 与 /api/boxes/{uid}/grid', () async {
    final paths = <String>[];
    final api = ApiClient(
      baseUrl: base,
      token: 'TOK',
      client: MockClient((request) async {
        paths.add(request.url.path);
        if (request.url.path == '/api/boxes') return jsonResponse('boxes.json');
        return jsonResponse('grid.json');
      }),
    );
    final list = await api.boxes();
    final uid = list.boxes.last.uid;
    final grid = await api.grid(uid);
    expect(paths, ['/api/boxes', '/api/boxes/$uid/grid']);
    expect(grid.cells, hasLength(56));
  });

  test('GET /api/slots/{box_uid}/{row}/{col}', () async {
    late http.Request seen;
    final api = ApiClient(
      baseUrl: base,
      token: 'TOK',
      client: MockClient((request) async {
        seen = request;
        return jsonResponse('slot.json');
      }),
    );
    const uid = 'f2de966ed81d4027ace1f8a9d10d576a';
    final slot = await api.slot(uid, 0, 6);
    expect(seen.url.path, '/api/slots/$uid/0/6');
    expect(slot.label, '2-3');
  });

  test('POST /api/unpair 带写头，204 不报错', () async {
    late http.Request seen;
    final api = ApiClient(
      baseUrl: base,
      token: 'TOK',
      client: MockClient((request) async {
        seen = request;
        return http.Response('', 204);
      }),
    );
    await api.unpair();
    expect(seen.method, 'POST');
    expect(seen.url.path, '/api/unpair');
    expect(seen.headers['X-StockLoc-Write'], '1');
    expect(seen.headers['Authorization'], 'Bearer TOK');
  });

  test('401 抛出 ApiException 并通知上层清 token（契约 §2.6）', () async {
    var unauthorized = 0;
    final api = ApiClient(
      baseUrl: base,
      token: 'TOK',
      client: MockClient((_) async => jsonResponse('error_unauthorized.json', 401)),
      onUnauthorized: () => unauthorized++,
    );
    await expectLater(
      api.boxes(),
      throwsA(isA<ApiException>().having((e) => e.code, 'code', 'unauthorized')),
    );
    expect(unauthorized, 1);
  });

  test('连不上时不抛裸异常，而是可显示的 ApiException', () async {
    final api = ApiClient(
      baseUrl: base,
      token: 'TOK',
      client: MockClient((_) async => throw const SocketException('no route')),
    );
    await expectLater(
      api.boxes(),
      throwsA(isA<ApiException>().having((e) => e.isNetwork, 'isNetwork', true)),
    );
  });

  test('缩略图 URL 保留服务端给的查询串，并补 v=box_rev', () {
    final api = ApiClient(baseUrl: base, token: 'TOK');
    final url = api.url('/api/boxes/abc/thumb.png?w=320', {'v': 'REV'});
    expect(url, '$base/api/boxes/abc/thumb.png?w=320&v=REV');
  });
}
