import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';
import 'package:stockloc_mobile/api.dart';
import 'package:stockloc_mobile/data/local_database.dart';
import 'package:stockloc_mobile/data/sync_engine.dart';

import 'fixtures/snapshot_data.dart';

const _uid = '7d1e8c0b4a5f4e6d9a1b2c3d4e5f6a7b';

/// 一台假电脑：内存里的一个格位 + 假快照/增量/写接口。
class FakeServer {
  FakeServer()
      : cell = {
          'pn': '10K',
          'qty': 100,
          'note': '盘过',
          'spec': '0805',
          'voltage': '50V',
        },
        hlc = {
          'pn': 'h-pn',
          'qty': 'h-qty',
          'note': 'h-note',
          'spec': 'h-spec',
          'voltage': 'h-voltage',
          '*': null,
        };

  Map<String, dynamic> cell;
  Map<String, String?> hlc;
  String cursor = 'hlc-1';
  int ops = 0;
  bool offline = false;
  bool conflict = false;
  bool missingBase = false;
  bool dropAfterApply = false;
  int patchCalls = 0;
  int pendingCalls = 0;
  final List<String> intents = [];
  final Map<String, Map<String, dynamic>> _responses = {};

  ApiClient client() => ApiClient(
        baseUrl: 'http://127.0.0.1:8760',
        token: 'TOK',
        client: MockClient(_handle),
      );

  Future<http.Response> _handle(http.Request request) async {
    if (offline) throw http.ClientException('offline', request.url);
    final path = request.url.path;
    if (path == '/api/meta') {
      return _json({'api': 1, 'cursor': cursor});
    }
    if (path == '/api/snapshot') {
      final snap = snapshotJson();
      snap['cursor'] = cursor;
      return _json(snap);
    }
    if (path == '/api/changes') {
      return _json({
        'api': 1,
        'cursor': cursor,
        'has_more': false,
        'reset_required': false,
        'boxes': [],
        'cells': [],
        'parts': [],
        'pending': [],
        'bom': [],
        'counts': {'boxes': 0, 'cells': 0, 'parts': 0, 'pending': 0, 'bom': 0},
      });
    }
    if (path == '/api/slots/$_uid/0/6' && request.method == 'GET') {
      return _json({
        'api': 1,
        'box_uid': _uid,
        'row': 0,
        'col': 6,
        'label': '2-3',
        'cell_number': 7,
        'box_rev': 'box-rev-2',
        'writable': true,
        'cell': cell,
        'part': null,
        'same_pn': [],
        'pending': [],
        'base': {'hlc': hlc},
      });
    }
    if (path == '/api/slots/$_uid/0/6' &&
        (request.method == 'PATCH' || request.method == 'DELETE')) {
      patchCalls++;
      final body = Map<String, dynamic>.from(jsonDecode(request.body) as Map);
      final intent = (body['intent_id'] ?? '').toString();
      intents.add(intent);
      final replay = _responses[intent];
      if (replay != null) {
        return _json({...replay, 'replayed': true, 'cursor': cursor});
      }
      if (missingBase) {
        missingBase = false;
        return _error(412, 'precondition_required', '缺 base', {
          'missing': ['qty'],
        });
      }
      if (conflict) {
        return _error(409, 'conflict_stale', '这个格位在你离线期间被改过', {
          'field': 'qty',
          'base_hlc': hlc['qty'],
          'current_hlc': 'srv-hlc',
          'current': cell,
        });
      }
      if (request.method == 'DELETE') {
        cell = {'pn': '', 'qty': null, 'note': '', 'spec': '', 'voltage': ''};
      } else {
        final set = body['set'] as Map;
        for (final key in set.keys) {
          cell[key.toString()] = set[key];
        }
      }
      ops++;
      cursor = 'hlc-${ops + 1}';
      hlc = {
        for (final key in ['pn', 'qty', 'note', 'spec', 'voltage'])
          key: 'srv-$key-$ops',
        '*': null,
      };
      final response = {
        'api': 1,
        'applied': true,
        'replayed': false,
        'intent_id': intent,
        'box_uid': _uid,
        'row': 0,
        'col': 6,
        'label': '2-3',
        'cell': cell,
        'part': null,
        'batch': 'b$ops',
        'box_rev': 'box-rev-${ops + 2}',
        'base': {'hlc': hlc},
        'cursor': cursor,
      };
      _responses[intent] = response;
      if (dropAfterApply) {
        throw http.ClientException('response lost', request.url);
      }
      return _json(response);
    }
    if (path == '/api/pending' && request.method == 'POST') {
      pendingCalls++;
      final body = Map<String, dynamic>.from(jsonDecode(request.body) as Map);
      final item = (body['items'] as List).first as Map;
      final pn = '${item['pn']}-${item['spec']}';
      return _json({
        'api': 1,
        'applied': true,
        'count': 1,
        'items': [
          {
            'pn': pn,
            'base_pn': item['pn'],
            'spec': item['spec'],
            'qty': item['qty'],
          }
        ],
        'intent_id': body['intent_id'],
        'replayed': false,
        'cursor': cursor,
      });
    }
    return _error(404, 'not_found', '没有这个接口：$path', const {});
  }

  http.Response _json(Map<String, dynamic> body) => http.Response(
        jsonEncode(body),
        200,
        headers: {'content-type': 'application/json; charset=utf-8'},
      );

  http.Response _error(
    int status,
    String code,
    String message,
    Map<String, dynamic> detail,
  ) =>
      http.Response(
        jsonEncode({
          'error': {'code': code, 'message': message, 'detail': detail}
        }),
        status,
        headers: {'content-type': 'application/json; charset=utf-8'},
      );
}

void main() {
  setUpAll(() {
    sqfliteFfiInit();
    databaseFactory = databaseFactoryFfi;
  });

  late LocalDatabase db;
  late FakeServer server;
  ApiClient? currentApi;
  var unauthorized = 0;

  setUp(() async {
    db = await LocalDatabase.openInMemory();
    server = FakeServer();
    currentApi = server.client();
    unauthorized = 0;
    await db.applySnapshot(snapshotJson());
  });

  tearDown(() async {
    await db.close();
  });

  SyncEngine engine() => SyncEngine(
        db: db,
        api: () => currentApi,
        onUnauthorized: () => unauthorized++,
        onDataChanged: () {},
      );

  test('无网：同步变离线、不抛异常，本地修改进发件箱', () async {
    final sync = engine();
    currentApi = null;
    await sync.syncNow();
    expect(sync.phase, SyncPhase.offline);

    await db.saveSlot(boxUid: _uid, row: 0, col: 6, set: {'qty': 80.0});
    expect((await db.slotDetail(_uid, 0, 6))!.cell!.qty, 80);
    expect(await db.outbox(), hasLength(1));
    sync.dispose();
  });

  test('离线改 → 上线重发：同一 intent_id、成功后清 dirty', () async {
    final sync = engine();
    await sync.refreshSlotBase(_uid, 0, 6); // 模拟用户先看过这一格
    currentApi = null;
    await sync.syncNow();
    expect(sync.phase, SyncPhase.offline);

    final intent = await db.saveSlot(
      boxUid: _uid,
      row: 0,
      col: 6,
      set: {'qty': 80.0, 'note': '离线改的'},
    );
    expect((await db.slotDetail(_uid, 0, 6))!.cell!.qty, 80);

    currentApi = server.client();
    await sync.syncNow();

    expect(sync.phase, SyncPhase.online);
    expect(server.ops, 1);
    expect(server.intents.single, intent);
    expect(server.cell['qty'], 80);
    final detail = await db.slotDetail(_uid, 0, 6);
    expect(detail!.cell!.qty, 80);
    expect(detail.cell!.note, '离线改的');
    final entries = await db.outbox(pendingOnly: false);
    expect(entries.single.status, 'done');
    expect(sync.pendingCount, 0);
    sync.dispose();
  });

  test('409：标记冲突、不覆盖服务端，两条本地值都还在', () async {
    final sync = engine();
    await sync.refreshSlotBase(_uid, 0, 6);
    server.conflict = true;
    server.hlc = {...server.hlc, 'qty': 'srv-hlc'};
    await db.saveSlot(boxUid: _uid, row: 0, col: 6, set: {'qty': 80.0});

    await sync.syncNow();

    final entries = await db.outbox();
    expect(entries.single.status, 'conflict');
    expect(entries.single.detail['current']['qty'], 100);
    final detail = await db.slotDetail(_uid, 0, 6);
    expect(detail!.conflict, isTrue);
    expect(detail.cell!.qty, 80); // 本地保留我的值
    expect(server.cell['qty'], 100); // 服务端没被覆盖
    expect(sync.conflictCount, 1);
    sync.dispose();
  });

  test('用对方的：本地回到服务端的值，冲突清掉', () async {
    final sync = engine();
    await sync.refreshSlotBase(_uid, 0, 6);
    server.conflict = true;
    server.hlc = {...server.hlc, 'qty': 'srv-hlc'};
    await db.saveSlot(boxUid: _uid, row: 0, col: 6, set: {'qty': 80.0});
    await sync.syncNow();
    final conflict = (await db.outbox()).single;

    server.conflict = false;
    await sync.resolveTheirs(conflict);

    final detail = await db.slotDetail(_uid, 0, 6);
    expect(detail!.cell!.qty, 100);
    expect(detail.conflict, isFalse);
    expect((await db.outbox(pendingOnly: false)).single.status, 'discarded');
    sync.dispose();
  });

  test('用我的覆盖：重新取 base，用新 intent_id 提交成功', () async {
    final sync = engine();
    await sync.refreshSlotBase(_uid, 0, 6);
    server.conflict = true;
    server.hlc = {...server.hlc, 'qty': 'srv-hlc'};
    final oldIntent =
        await db.saveSlot(boxUid: _uid, row: 0, col: 6, set: {'qty': 80.0});
    await sync.syncNow();
    final conflict = (await db.outbox()).single;
    expect(conflict.status, 'conflict');

    server.conflict = false;
    await sync.resolveMine(conflict);

    expect(server.cell['qty'], 80);
    final entries = await db.outbox(pendingOnly: false);
    final superseded = entries.firstWhere((e) => e.intentId == oldIntent);
    expect(superseded.status, 'superseded');
    final done = entries.where((e) => e.status == 'done');
    expect(done, hasLength(1));
    expect(done.single.intentId, isNot(oldIntent));
    final detail = await db.slotDetail(_uid, 0, 6);
    expect(detail!.cell!.qty, 80);
    expect(detail.conflict, isFalse);
    sync.dispose();
  });

  test('intent_id 去重：响应丢了重发，服务端只执行一次', () async {
    final sync = engine();
    await sync.refreshSlotBase(_uid, 0, 6);
    server.dropAfterApply = true;
    final intent = await db.saveSlot(
      boxUid: _uid,
      row: 0,
      col: 6,
      set: {'qty': 81.0},
    );

    await sync.syncNow();
    expect(sync.phase, SyncPhase.offline);
    expect(server.ops, 1, reason: '第一次其实已经写进服务端，只是响应丢了');
    expect((await db.outbox()).single.status, 'pending');

    server.dropAfterApply = false;
    await sync.syncNow();

    expect(server.ops, 1, reason: '同一个 intent_id 重放，不能再写一次');
    expect(server.intents, [intent, intent]);
    expect((await db.outbox(pendingOnly: false)).single.status, 'done');
    expect((await db.slotDetail(_uid, 0, 6))!.cell!.qty, 81);
    sync.dispose();
  });

  test('412：重新读该格的 base，再补一次就成功', () async {
    final sync = engine();
    await sync.refreshSlotBase(_uid, 0, 6);
    await db.saveSlot(boxUid: _uid, row: 0, col: 6, set: {'qty': 82.0});
    // 模拟本地 base 缺失：把 payload 的 base 改成 null 且服务端要求前置
    final entry = (await db.outbox()).single;
    final body = entry.body;
    (body['base'] as Map)['hlc']['qty'] = null;
    await db.markOutbox(entry.intentId, 'pending',
        payload: jsonEncode(body));
    server.missingBase = true;

    await sync.syncNow();

    expect(server.ops, 1);
    expect(server.cell['qty'], 82);
    expect((await db.outbox(pendingOnly: false)).single.status, 'done');
    sync.dispose();
  });

  test('待入库：本地先落，上线后 POST 并用服务端规范行覆盖', () async {
    final sync = engine();
    currentApi = null;
    await sync.syncNow();
    await db.addPending(pn: '1K', qty: 30, spec: '0603', name: '贴片电阻');
    expect((await db.pendingItems()).map((e) => e.pn), contains('1K-0603'));

    currentApi = server.client();
    await sync.syncNow();
    expect(server.pendingCalls, 1);
    final items = await db.pendingItems();
    expect(items.map((e) => e.pn), contains('1K-0603'));
    expect((await db.outbox(pendingOnly: false)).last.status, 'done');
    sync.dispose();
  });

  test('401：通知上层清会话，不停在错误里循环', () async {
    final sync = engine();
    currentApi = ApiClient(
      baseUrl: 'http://127.0.0.1:8760',
      token: 'TOK',
      client: MockClient((request) async => http.Response(
            jsonEncode({
              'error': {'code': 'unauthorized', 'message': 'token 失效'}
            }),
            401,
            headers: {'content-type': 'application/json; charset=utf-8'},
          )),
    );
    await sync.syncNow();
    expect(unauthorized, 1);
    expect(sync.phase, SyncPhase.offline);
    sync.dispose();
  });
}
