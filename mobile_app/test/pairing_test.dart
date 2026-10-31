// 记住配对 + 自动找回 + 发现附近电脑的测试。
//
// 覆盖：server_id 校验（通过 / 不一致）、同一台换 IP 的 origin 写回、
// 找到多台但都不是、一台都没找到（离线态且不清 token）、401 被吊销、
// 老会话补 server_id、配对时存 server_id，以及纯 Dart 的 mDNS 记录解析。
import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:stockloc_mobile/discovery.dart';
import 'package:stockloc_mobile/pages/offline_page.dart';
import 'package:stockloc_mobile/pages/pair_page.dart';
import 'package:stockloc_mobile/session.dart';
import 'package:stockloc_mobile/theme.dart';
import 'package:stockloc_mobile/widgets.dart';

/// 上次配对那台电脑的 id（16 位 hex）。
const String ownerId = 'a1b2c3d4e5f60718';
const String otherId = 'ffff0000ffff0000';
const String thirdId = 'bbbb0000bbbb0000';

String healthBody({
  required String id,
  String name = '工作台左边那台',
  int paired = 2,
}) =>
    jsonEncode({
      'ok': true,
      'app': '库位管家 StockLoc',
      'app_version': '1.0.3',
      'api': 1,
      'schema': 2,
      'tls': false,
      'needs_pair': false,
      'paired': paired,
      'configured': true,
      'server_time': '2026-10-31T09:00:00Z',
      'server_id': id,
      'server_name': name,
      'port': 8760,
      'scheme': 'http',
    });

const String pairBody = '{"token":"TESTTOKEN_TESTTOKEN",'
    '"token_id":"3f9a1c2e",'
    '"server":{"name":"库位管家 StockLoc","api":1,"app_version":"1.0.3"},'
    '"device":{"name":"Pixel 8"}}';

const String unauthorizedBody = '{"error":{"code":"unauthorized",'
    '"message":"token 无效","request_id":"r1"}}';

http.Response jsonResponse(String body, [int status = 200]) => http.Response(
      body,
      status,
      headers: {'content-type': 'application/json; charset=utf-8'},
    );

http.Response jsonOk(String body) => jsonResponse(body);

/// 只给"活着"的地址回 health，其余地址当连不上（SocketException）。
http.Client mockNet(Map<String, String> health) => MockClient((request) async {
      final key = '${request.url.host}:${request.url.port}';
      final body = health[key];
      if (body == null) throw const SocketException('no route to host');
      return jsonOk(body);
    });

Session storedSession({
  String baseUrl = 'http://192.168.1.5:8760',
  String id = ownerId,
}) =>
    Session(
      baseUrl: baseUrl,
      token: 'TOK',
      tokenId: '3f9a1c2e',
      serverName: '工作台左边那台',
      serverId: id,
      api: 1,
      deviceName: 'Pixel 8',
      pairedAt: '2026-10-31T04:36:17Z',
    );

DiscoveredServer serverAt(
  String host, {
  int port = 8760,
  String id = ownerId,
  String name = '工作台左边那台',
}) =>
    DiscoveredServer(id: id, name: name, host: host, port: port);

class MemoryStorage implements SessionStorage {
  MemoryStorage([this.value]);

  Session? value;
  int writes = 0;

  @override
  Future<Session?> read() async => value;

  @override
  Future<void> write(Session session) async {
    value = session;
    writes++;
  }

  @override
  Future<void> clear() async => value = null;
}

class FakeDiscovery implements DiscoveryEngine {
  FakeDiscovery(this.servers);

  List<DiscoveredServer> servers;
  int calls = 0;
  String? lastUntilId;

  @override
  Future<List<DiscoveredServer>> discover({
    String? untilId,
    Duration? window,
  }) async {
    calls++;
    lastUntilId = untilId;
    return servers;
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('启动：用 server_id 认同一台电脑', () {
    test('server_id 一致：直接在线，不碰 mDNS', () async {
      final storage = MemoryStorage(storedSession());
      final discovery = FakeDiscovery([serverAt('192.168.1.9')]);
      final state = AppState(
        storage: storage,
        discovery: discovery,
        clientFactory: () =>
            mockNet({'192.168.1.5:8760': healthBody(id: ownerId)}),
      );

      await state.restore();

      expect(state.conn, ConnState.online);
      expect(state.bootOffline, isFalse);
      expect(state.session!.baseUrl, 'http://192.168.1.5:8760');
      expect(discovery.calls, 0);
      expect(storage.writes, 0);
    });

    test('同一台电脑换了 IP：mDNS 找回后写回 origin，用原 token 重连', () async {
      final storage = MemoryStorage(storedSession());
      final discovery = FakeDiscovery([
        serverAt('192.168.1.9'),
        serverAt('192.168.1.30', id: otherId, name: '客厅那台'),
      ]);
      final state = AppState(
        storage: storage,
        discovery: discovery,
        clientFactory: () =>
            mockNet({'192.168.1.9:8760': healthBody(id: ownerId)}),
      );

      await state.restore();

      expect(state.conn, ConnState.online);
      expect(state.session!.baseUrl, 'http://192.168.1.9:8760');
      expect(state.session!.token, 'TOK');
      expect(storage.value!.baseUrl, 'http://192.168.1.9:8760');
      expect(storage.value!.serverId, ownerId);
      expect(state.recoveredOrigin, 'http://192.168.1.9:8760');
      // 找的时候就已经知道要找哪台了（按 id 匹配，先看到就停）
      expect(discovery.lastUntilId, ownerId);
    });

    test('同一地址上换成了另一台电脑（server_id 不一致）也会去 mDNS 找回', () async {
      final storage = MemoryStorage(storedSession(id: otherId));
      final discovery = FakeDiscovery([serverAt('192.168.1.40', id: otherId)]);
      final state = AppState(
        storage: storage,
        discovery: discovery,
        clientFactory: () => mockNet({
          '192.168.1.5:8760': healthBody(id: ownerId, name: '别人家的电脑'),
          '192.168.1.40:8760': healthBody(id: otherId),
        }),
      );

      await state.restore();

      expect(state.conn, ConnState.online);
      expect(state.session!.serverId, otherId);
      expect(state.session!.baseUrl, 'http://192.168.1.40:8760');
      expect(storage.value!.baseUrl, 'http://192.168.1.40:8760');
    });

    test('找到 2 台但都不是：提示台数，token 留着不动', () async {
      final storage = MemoryStorage(storedSession());
      final state = AppState(
        storage: storage,
        discovery: FakeDiscovery([
          serverAt('192.168.1.9', id: otherId, name: '客厅那台'),
          serverAt('192.168.1.10', id: thirdId, name: '书房那台'),
        ]),
        clientFactory: () => mockNet({}),
      );

      await state.restore();

      expect(state.conn, ConnState.offline);
      expect(state.bootOffline, isTrue);
      expect(state.offlineReason, contains('2 台'));
      expect(state.session, isNotNull);
      expect(storage.value, isNotNull);
      expect(storage.writes, 0);
    });

    test('一台都没找到：离线态，token 与地址原样保留', () async {
      final storage = MemoryStorage(storedSession());
      final state = AppState(
        storage: storage,
        discovery: FakeDiscovery([]),
        clientFactory: () => mockNet({}),
      );

      await state.restore();

      expect(state.conn, ConnState.offline);
      expect(state.bootOffline, isTrue);
      expect(state.offlineReason, contains('电脑不在线'));
      expect(state.session!.baseUrl, 'http://192.168.1.5:8760');
      expect(state.session!.token, 'TOK');
      expect(storage.value!.token, 'TOK');
    });

    test('token 被吊销（401）：清会话回配对页，并说明可能被吊销', () async {
      final storage = MemoryStorage(storedSession());
      final discovery = FakeDiscovery([serverAt('192.168.1.9')]);
      final state = AppState(
        storage: storage,
        discovery: discovery,
        clientFactory: () =>
            MockClient((_) async => jsonResponse(unauthorizedBody, 401)),
      );

      await state.restore();

      expect(state.session, isNull);
      expect(storage.value, isNull);
      expect(state.bootOffline, isFalse);
      expect(state.notice, contains('吊销'));
      // 401 是明确的「不认这台手机了」，不用再去 mDNS 找
      expect(discovery.calls, 0);
    });

    test('老会话（没有 server_id）+ 网段里只有一台：连上后补齐 server_id', () async {
      final storage = MemoryStorage(storedSession(id: ''));
      final state = AppState(
        storage: storage,
        discovery: FakeDiscovery([serverAt('192.168.1.9')]),
        clientFactory: () =>
            mockNet({'192.168.1.9:8760': healthBody(id: ownerId)}),
      );

      await state.restore();

      expect(state.conn, ConnState.online);
      expect(state.session!.serverId, ownerId);
      expect(storage.value!.serverId, ownerId);
      expect(storage.value!.baseUrl, 'http://192.168.1.9:8760');
    });

    test('老会话 + 网段里有多台：不猜是哪台，留在离线页', () async {
      final state = AppState(
        storage: MemoryStorage(storedSession(id: '')),
        discovery: FakeDiscovery([
          serverAt('192.168.1.9', id: otherId),
          serverAt('192.168.1.10', id: thirdId),
        ]),
        clientFactory: () => mockNet({}),
      );

      await state.restore();

      expect(state.conn, ConnState.offline);
      expect(state.bootOffline, isTrue);
      expect(state.offlineReason, contains('2 台'));
      expect(state.session!.serverId, isEmpty);
    });
  });

  group('配对：把认人的信息一起存下来', () {
    test('配对成功后存 server_id 与 server_name', () async {
      final storage = MemoryStorage();
      final client = MockClient((request) async {
        if (request.method == 'POST' && request.url.path == '/api/pair') {
          return jsonOk(pairBody);
        }
        if (request.url.path == '/api/health') {
          return jsonOk(healthBody(id: ownerId, name: '工作台左边那台'));
        }
        return http.Response('', 404);
      });
      final state = AppState(
        storage: storage,
        discovery: FakeDiscovery([]),
        clientFactory: () => client,
      );

      await state.pair(
        baseUrl: '192.168.1.7',
        code: '402913',
        deviceName: 'Pixel 8',
      );
      await state.checkConnection();

      expect(storage.value, isNotNull);
      expect(storage.value!.token, 'TESTTOKEN_TESTTOKEN');
      expect(storage.value!.serverId, ownerId);
      expect(storage.value!.serverName, '工作台左边那台');
      // 没写端口时补默认 8760
      expect(storage.value!.baseUrl, 'http://192.168.1.7:8760');
      expect(state.conn, ConnState.online);
    });
  });

  group('mDNS 记录解析（纯 Dart）', () {
    Map<String, List<int>> txt(Map<String, String> raw) =>
        {for (final e in raw.entries) e.key: utf8.encode(e.value)};

    test('TXT 里的 id / name / scheme / path 都读到，https 与 path 规范', () {
      final server = serverFromService(
        instanceName: 'StockLoc-a1b2c3',
        host: 'OMEN-PC.local',
        port: 8761,
        txt: txt({
          'id': ownerId,
          'name': '工作台左边那台',
          'scheme': 'https',
          'ver': '1',
          'path': 'api',
        }),
        addresses: const ['192.168.1.9'],
      )!;

      expect(server.id, ownerId);
      expect(server.name, '工作台左边那台');
      expect(server.scheme, 'https');
      expect(server.path, '/api');
      expect(server.port, 8761);
      // 连接用 IP，不用 .local（Android 解不了 .local）
      expect(server.host, '192.168.1.9');
      expect(server.origin, 'https://192.168.1.9:8761');
      expect(server.shortId, 'a1b2c3');
      expect(server.instanceId, 'a1b2c3');
    });

    test('没有 TXT 时用实例名当名字；缺端口 / 缺主机的条目丢掉', () {
      final named = serverFromService(
        instanceName: 'StockLoc-d4e5f6',
        host: 'OMEN-PC.local',
        port: 8760,
      )!;
      expect(named.name, 'StockLoc-d4e5f6');
      expect(named.scheme, 'http');
      expect(named.path, '/');
      expect(named.id, isEmpty);

      expect(
        serverFromService(instanceName: 'StockLoc-x', host: 'h', port: null),
        isNull,
      );
      expect(
        serverFromService(instanceName: 'StockLoc-x', host: null, port: 8760),
        isNull,
      );
    });

    test('非法 UTF-8 的 TXT 值不抛异常', () {
      final record = decodeTxtRecords({
        'id': utf8.encode(ownerId),
        'name': const [0xff, 0xfe, 0x41],
      });
      expect(record['id'], ownerId);
      expect(record['name'], isNotEmpty);
    });

    test('同 id 去重、IPv4 地址优先、IPv6 zone 不拿来连', () {
      final merged = normalizeServers([
        serverAt('192.168.1.9'),
        serverAt('192.168.1.9'), // NsdManager 会重复报同一台
        serverAt('10.0.0.9', id: otherId),
      ]);
      expect(merged, hasLength(2));
      expect(merged.first.host, '192.168.1.9');

      expect(
        pickHost(
          addresses: const ['fe80::1%wlan0', '192.168.1.9'],
          fallback: 'OMEN-PC.local',
        ),
        '192.168.1.9',
      );
      expect(
        pickHost(addresses: const ['fe80::1%wlan0'], fallback: 'OMEN-PC.local'),
        'OMEN-PC.local',
      );
    });

    test('换 IP 认得出、同一端口不同 IP 的另一台认不出', () {
      final mine = serverAt('192.168.1.9');
      final another = serverAt('192.168.1.10', id: otherId, name: '客厅那台');

      expect(mine.matches(ownerId), isTrue);
      expect(another.matches(ownerId), isFalse);
      // origin 变了（换 IP / 换端口）不影响认人
      expect(serverAt('192.168.1.77', port: 9001).matches(ownerId), isTrue);
      // 大小写不同的 hex 也是同一台
      expect(mine.matches(ownerId.toUpperCase()), isTrue);

      expect(pickServer([another, mine], ownerId), same(mine));
      expect(pickServer([another], ownerId), isNull);
      // 没有 server_id（老会话）只有一处发现时才敢认
      expect(pickServer([another], ''), same(another));
      expect(pickServer([another, mine], ''), isNull);
    });

    test('TXT 缺 id 时用实例名短 id 兜底认人', () {
      const fromInstance = DiscoveredServer(
        id: '',
        name: 'StockLoc-a1b2c3',
        host: '192.168.1.9',
        port: 8760,
        instanceId: 'a1b2c3',
      );
      expect(fromInstance.matches(ownerId), isTrue);
      expect(fromInstance.matches(otherId), isFalse);
      // 有 id 就只认 id，不用兜底
      expect(serverAt('192.168.1.9', id: otherId).matches(ownerId), isFalse);
    });
  });

  group('界面', () {
    testWidgets('离线页：说明 + 重试 + 重新配对，不出现配对表单', (tester) async {
      final state = AppState(
        storage: MemoryStorage(storedSession()),
        discovery: FakeDiscovery([]),
        clientFactory: () => mockNet({}),
      )
        ..session = storedSession()
        ..bootOffline = true
        ..conn = ConnState.offline
        ..offlineReason = '电脑不在线（没在同一 Wi-Fi / StockLoc 没开手机访问）'
        ..discovered = [serverAt('192.168.1.10', id: otherId, name: '客厅那台')];

      await tester.pumpWidget(
        AppScope(
          state: state,
          child: MaterialApp(theme: buildAppTheme(), home: const OfflinePage()),
        ),
      );
      await tester.pumpAndSettle();

      expect(find.text('重试'), findsOneWidget);
      expect(find.text('重新配对'), findsOneWidget);
      expect(find.textContaining('电脑不在线'), findsOneWidget);
      expect(find.text('客厅那台'), findsOneWidget);
      // 关键：有 token 就不该出现空白配对页
      expect(find.byType(TextField), findsNothing);
    });

    testWidgets('配对页「发现附近的电脑」：列出多台，点一台就填好地址', (tester) async {
      final state = AppState(
        storage: MemoryStorage(),
        discovery: FakeDiscovery([
          serverAt('192.168.1.9', name: '工作台左边那台'),
          serverAt('192.168.1.10', port: 8761, id: otherId, name: '客厅那台'),
        ]),
        clientFactory: () => mockNet({
          '192.168.1.9:8760': healthBody(id: ownerId, name: '工作台左边那台'),
          '192.168.1.10:8761': healthBody(id: otherId, name: '客厅那台'),
        }),
      )..booting = false;

      await tester.pumpWidget(
        AppScope(
          state: state,
          child: MaterialApp(theme: buildAppTheme(), home: const PairPage()),
        ),
      );
      await tester.pumpAndSettle();

      await tester.tap(find.text('发现附近的电脑'));
      await tester.pumpAndSettle();

      expect(find.text('工作台左边那台'), findsOneWidget);
      expect(find.text('客厅那台'), findsOneWidget);
      expect(find.text('192.168.1.10:8761'), findsOneWidget);
      expect(find.text('ffff00'), findsOneWidget); // 短 id

      await tester.tap(find.text('客厅那台'));
      await tester.pumpAndSettle();

      expect(find.text('http://192.168.1.10:8761'), findsOneWidget);
      expect(find.textContaining('已连上「客厅那台」'), findsOneWidget);
    });
  });
}
