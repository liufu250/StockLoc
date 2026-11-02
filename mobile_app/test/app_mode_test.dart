import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';
import 'package:stockloc_mobile/cloud/cloud_session.dart';
import 'package:stockloc_mobile/cloud/dav_client.dart';
import 'package:stockloc_mobile/data/local_database.dart';
import 'package:stockloc_mobile/data/sync_engine.dart';
import 'package:stockloc_mobile/session.dart';

class _MemorySessionStorage implements SessionStorage {
  Session? value;

  @override
  Future<Session?> read() async => value;

  @override
  Future<void> write(Session session) async => value = session;

  @override
  Future<void> clear() async => value = null;
}

class _FakeDav implements DavApi {
  final Set<String> dirs = {'stockloc', 'stockloc/home'};
  final Map<String, List<int>> files = {
    'stockloc/home/manifest.json': utf8.encode('{"v":1,"devices":{}}'),
  };
  int propfindCalls = 0;

  @override
  String get baseUrl => 'https://dav.example.test/dav/';

  @override
  Uri url(String rel, {bool collection = false}) =>
      Uri.parse('$baseUrl${rel.split('/').map(Uri.encodeComponent).join('/')}');

  @override
  Future<List<DavEntry>> propfind(String rel, {int depth = 1}) async {
    propfindCalls++;
    final clean = rel.replaceAll(RegExp(r'^/+|/+$'), '');
    if (!dirs.contains(clean) && !files.containsKey(clean)) {
      throw DavException('404', status: 404);
    }
    return const [];
  }

  @override
  Future<List<int>> get(String rel) async {
    final value = files[rel];
    if (value == null) throw DavException('404', status: 404);
    return value;
  }

  @override
  Future<void> put(String rel, List<int> data, {bool ifNoneMatch = false}) async {
    if (ifNoneMatch && files.containsKey(rel)) {
      throw DavException('412', status: 412);
    }
    files[rel] = Uint8List.fromList(data);
  }

  @override
  Future<void> move(String source, String destination, {bool overwrite = false}) async {
    final data = files[source];
    if (data == null) throw DavException('404', status: 404);
    if (!overwrite && files.containsKey(destination)) {
      throw DavException('412', status: 412);
    }
    files[destination] = data;
    files.remove(source);
  }

  @override
  Future<void> mkcol(String rel) async => dirs.add(rel);

  @override
  Future<void> ensureCollection(String rel) async {
    final parts = rel.split('/').where((part) => part.isNotEmpty).toList();
    for (var index = 1; index <= parts.length; index++) {
      dirs.add(parts.take(index).join('/'));
    }
  }

  @override
  Future<void> delete(String rel) async {
    files.remove(rel);
    dirs.remove(rel);
  }
}

Future<LocalDatabase> _dbWithBox() async {
  final db = await LocalDatabase.openInMemory();
  addTearDown(db.close);
  await db.db.insert('boxes', {
    'uid': 'box1',
    'name': '测试盒',
    'rows': 2,
    'cols': 2,
  });
  return db;
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  setUpAll(() {
    sqfliteFfiInit();
    databaseFactory = databaseFactoryFfi;
  });

  test('仅本机使用：不建网络客户端、状态是本机模式', () async {
    final secrets = MemorySecretStorage();
    final db = await _dbWithBox();
    var clients = 0;
    final state = AppState(
      storage: _MemorySessionStorage(),
      cloudStore: CloudStore(storage: secrets),
      database: db,
      autoSync: false,
      davFactory: (_) {
        clients++;
        return _FakeDav();
      },
    );
    await state.restore();
    expect(state.mode, SyncMode.none);

    await state.useLocalOnly();
    expect(state.mode, SyncMode.local);
    expect(clients, 0);
    expect(state.sync, isNull);
    expect(state.cloud, isNull);
    expect(await CloudStore(storage: secrets).localOnly, isTrue);

    final next = AppState(
      storage: _MemorySessionStorage(),
      cloudStore: CloudStore(storage: secrets),
      database: db,
      autoSync: false,
    );
    await next.restore();
    expect(next.mode, SyncMode.local);
    expect(next.sync, isNull);
  });

  test('登录坚果云 → 退出登录：清凭据、保留本地库', () async {
    final secrets = MemorySecretStorage();
    final lan = _MemorySessionStorage();
    final db = await _dbWithBox();
    final fake = _FakeDav();
    final state = AppState(
      storage: lan,
      cloudStore: CloudStore(storage: secrets),
      database: db,
      autoSync: false,
      davFactory: (_) => fake,
    );

    await state.davLogin(
      username: 'me@example.com',
      password: 'app-pass',
      library: 'home',
      remember: true,
    );
    expect(state.mode, SyncMode.cloud);
    expect(state.cloud?.username, 'me@example.com');
    expect(state.session, isNull);
    expect(lan.value, isNull);
    expect(await CloudStore(storage: secrets).read(), isNotNull);
    expect(state.notice, isNull);

    final before = await db.boxes();
    expect(before, hasLength(1));

    await state.davLogout();
    expect(state.mode, SyncMode.none);
    expect(state.cloud, isNull);
    expect(await CloudStore(storage: secrets).read(), isNull);
    final after = await db.boxes();
    expect(after, hasLength(1));
    expect(after.first.name, '测试盒');
  });

  test('不记住我：本次能用，重启后要重新登录', () async {
    final secrets = MemorySecretStorage();
    final db = await _dbWithBox();
    final state = AppState(
      storage: _MemorySessionStorage(),
      cloudStore: CloudStore(storage: secrets),
      database: db,
      autoSync: false,
      davFactory: (_) => _FakeDav(),
    );
    await state.davLogin(
      username: 'me@example.com',
      password: 'app-pass',
      library: 'home',
      remember: false,
    );
    expect(state.mode, SyncMode.cloud);
    expect(state.cloud?.password, 'app-pass');
    expect(await CloudStore(storage: secrets).read(), isNull);
  });

  test('从局域网切到坚果云：清掉配对会话，本地库保留', () async {
    final secrets = MemorySecretStorage();
    final lan = _MemorySessionStorage()
      ..value = Session(
        baseUrl: 'http://192.168.1.5:8760',
        token: 't',
        tokenId: 'dev1',
        serverName: '电脑',
        api: 1,
        deviceName: '我的手机',
        pairedAt: '2026-01-01T00:00:00Z',
      );
    final db = await _dbWithBox();
    await db.saveSlot(
      boxUid: 'box1',
      row: 0,
      col: 0,
      set: {'pn': 'R-1K', 'qty': 2},
    );
    final state = AppState(
      storage: lan,
      cloudStore: CloudStore(storage: secrets),
      database: db,
      autoSync: false,
      clientFactory: () => MockClient((_) async => http.Response('', 503)),
      davFactory: (_) => _FakeDav(),
    );
    await state.restore();
    expect(state.mode, SyncMode.lan);

    await state.davLogin(
      username: 'me@example.com',
      password: 'app-pass',
      library: 'home',
      remember: true,
    );
    expect(state.mode, SyncMode.cloud);
    expect(state.session, isNull);
    expect(lan.value, isNull);
    expect(await db.boxes(), hasLength(1));
    // 局域网模式没发出去的发件箱不能带到云端。
    expect((await db.stats())['outbox'], 0);
  });

  test('登录后自动起同步：状态条从「同步中」到「已连上坚果云」', () async {
    final db = await _dbWithBox();
    final fake = _FakeDav();
    final state = AppState(
      storage: _MemorySessionStorage(),
      cloudStore: CloudStore(storage: MemorySecretStorage()),
      database: db,
      davFactory: (_) => fake,
    );
    await state.davLogin(
      username: 'me@example.com',
      password: 'app-pass',
      library: 'home',
      remember: true,
    );
    expect(state.mode, SyncMode.cloud);
    expect(state.sync, isNotNull);
    await state.sync!.syncNow();
    expect(state.sync?.phase, SyncPhase.online);
    expect(state.conn, ConnState.online);
    expect(state.sync?.lastError, isNull);
    await state.davLogout();
    expect(state.mode, SyncMode.none);
    expect(state.sync, isNull);
  });

  test('库标识不合法：登录前就拦住，不建客户端', () async {
    var clients = 0;
    final state = AppState(
      storage: _MemorySessionStorage(),
      cloudStore: CloudStore(storage: MemorySecretStorage()),
      autoSync: false,
      davFactory: (_) {
        clients++;
        return _FakeDav();
      },
    );
    await expectLater(
      state.davLogin(
        username: 'me@example.com',
        password: 'app-pass',
        library: 'Home/Room',
        remember: true,
      ),
      throwsArgumentError,
    );
    expect(clients, 0);
  });
}
