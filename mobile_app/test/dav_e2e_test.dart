import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:path/path.dart' as p;
import 'package:sqflite_common_ffi/sqflite_ffi.dart';
import 'package:stockloc_mobile/cloud/cloud_session.dart';
import 'package:stockloc_mobile/cloud/dav_client.dart';
import 'package:stockloc_mobile/cloud/dav_ops.dart';
import 'package:stockloc_mobile/cloud/dav_sync.dart';
import 'package:stockloc_mobile/cloud/library.dart';
import 'package:stockloc_mobile/data/local_database.dart';

/// 真 WebDAV 端到端：Python 假服务器 + Dart 客户端 + 两个本地库。
///
/// 流程：注册（建库）→ 设备 A 登录 → 发布一条 ops → 退出 → 设备 B 登录 →
/// 拉回 ops 并读回库存。
void main() {
  late Process server;
  late Directory root;
  late int port;
  const user = 'me@example.com';
  const password = 'app-pass';
  final storage = MemorySecretStorage();

  setUpAll(() async {
    sqfliteFfiInit();
    databaseFactory = databaseFactoryFfi;
    root = await Directory.systemTemp.createTemp('fake_dav_e2e_');
    final python = Platform.environment['PYTHON'] ??
        (Platform.isWindows ? 'py' : 'python3');
    server = await Process.start(
      python,
      [
        p.join('tool', 'fake_dav.py'),
        '--root',
        root.path,
        '--port',
        '0',
        '--user',
        user,
        '--password',
        password,
      ],
      workingDirectory: Directory.current.path,
    );
    final ready = Completer<int>();
    final sub = server.stdout
        .transform(utf8.decoder)
        .transform(const LineSplitter())
        .listen((line) {
      if (line.startsWith('READY ') && !ready.isCompleted) {
        ready.complete(int.parse(line.substring(6).trim()));
      }
    });
    server.stderr.transform(utf8.decoder).listen((line) {
      debugPrint('[fake-dav] $line');
    });
    addTearDown(() async {
      await sub.cancel();
      server.kill();
      await root.delete(recursive: true);
    });
    port = await ready.future.timeout(const Duration(seconds: 20));
    debugPrint('[E2E] 假 WebDAV 已启动：http://127.0.0.1:$port/dav/');
  });

  test('注册建库 → 发布 ops → 登出 → 再登录 → 读回', () async {
    final baseUrl = 'http://127.0.0.1:$port/dav/';
    final clientA = DavClient(
      baseUrl: baseUrl,
      username: user,
      password: password,
    );
    final clientB = DavClient(
      baseUrl: baseUrl,
      username: user,
      password: password,
    );
    addTearDown(() {
      clientA.close();
      clientB.close();
    });

    // 1. 注册 / 登录校验：PROPFIND 404 → MKCOL → manifest PUT。
    final info = await ensureLibrary(clientA, 'home');
    expect(info.library, 'home');
    expect(info.created, isTrue);
    expect(info.manifestCreated, isTrue);
    debugPrint('[E2E] 建库完成：stockloc/home/（manifest 已写入）');

    // 2. 设备 A：本地库 + 一个盒子 + 一条手机编辑。
    final dbA = await LocalDatabase.open(
      path: p.join(root.path, 'device_a.db'),
    );
    addTearDown(dbA.close);
    await dbA.db.insert('boxes', {
      'uid': 'box1',
      'name': '测试盒',
      'rows': 2,
      'cols': 2,
    });
    final opsA = DavOps(dbA.db);
    final deviceA = await opsA.ensureDeviceId();
    await dbA.saveSlot(
      boxUid: 'box1',
      row: 0,
      col: 0,
      set: {'pn': 'R-1K', 'qty': 2},
    );
    debugPrint('[E2E] 设备 A 本地：1 个盒子 + 1 条格位（本机库存）');

    final engineA = DavSyncEngine(
      db: dbA,
      client: clientA,
      account: user,
      library: 'home',
      onDataChanged: () {},
    );
    addTearDown(engineA.dispose);
    await engineA.syncNow();
    expect(engineA.phase, isNotNull);
    expect(engineA.lastError, isNull);
    debugPrint('[E2E] 设备 A 同步：${engineA.phase.name}'
        '${engineA.lastError == null ? '' : ' / ${engineA.lastError}'}');
    expect((await dbA.stats())['outbox'], 0);

    // 3. 服务器上应该有设备 A 的段，且里面有一条 slots op。
    final devices = await clientA.propfind('stockloc/home/devices', depth: 1);
    final deviceDir = devices.firstWhere((entry) => entry.name == deviceA);
    expect(deviceDir.isDir, isTrue);
    final files = await clientA.propfind(
      'stockloc/home/devices/$deviceA',
      depth: 1,
    );
    final segment = files.firstWhere((entry) => entry.name.endsWith('.jsonl'));
    final bytes =
        await clientA.get('stockloc/home/devices/$deviceA/${segment.name}');
    final lines = utf8.decode(bytes).trim().split('\n');
    final parsed = lines.map((line) => jsonDecode(line) as Map).toList();
    final slotOps = parsed.where((op) => op['tbl'] == 'slots').toList();
    expect(slotOps, isNotEmpty);
    expect(slotOps.first['key'], {'box': 'box1', 'row': 0, 'col': 0});
    debugPrint('[E2E] 已发布 ${parsed.length} 条 ops：'
        '${parsed.map((op) => '${op['tbl']}.${op['field'].isEmpty ? op['kind'] : op['field']}').join(', ')}');

    // 4. 退出登录：清凭据，本地库保留。
    final store = CloudStore(storage: storage);
    await store.write(const CloudSession(
      username: user,
      password: password,
      library: 'home',
      remember: true,
    ));
    expect(await store.read(), isNotNull);
    await store.clear();
    expect(await store.read(), isNull);
    expect(await dbA.boxes(), hasLength(1));
    debugPrint('[E2E] 退出登录：凭据已清，设备 A 本地库仍有 1 个盒子');

    // 5. 再登录（换一台设备 / 重装后）：全新的本地库，从服务器读回。
    await store.write(const CloudSession(
      username: user,
      password: password,
      library: 'home',
      remember: true,
    ));
    expect(await store.read(), isNotNull);
    final dbB = await LocalDatabase.open(
      path: p.join(root.path, 'device_b.db'),
    );
    addTearDown(dbB.close);
    final engineB = DavSyncEngine(
      db: dbB,
      client: clientB,
      account: user,
      library: 'home',
      onDataChanged: () {},
    );
    addTearDown(engineB.dispose);
    await engineB.syncNow();
    expect(engineB.lastError, isNull);
    final boxes = await dbB.boxes();
    expect(boxes, hasLength(1));
    expect(boxes.first.uid, 'box1');
    final slot = await dbB.slotDetail('box1', 0, 0);
    expect(slot, isNotNull);
    expect(slot!.cell, isNotNull);
    expect(slot.cell!.pn, 'R-1K');
    expect(slot.cell!.qty, 2);
    debugPrint('[E2E] 设备 B 读回：${boxes.first.name} / 格位 0-0 = '
        '${slot.cell!.pn} × ${slot.cell!.qty}');

    // 6. manifest 里有设备 A 的条目与 ack。
    final manifestBytes = await clientB.get('stockloc/home/manifest.json');
    final manifest =
        Map<String, dynamic>.from(jsonDecode(utf8.decode(manifestBytes)) as Map);
    final devicesMap = manifest['devices'] as Map;
    expect(devicesMap.keys, contains(deviceA));
    debugPrint('[E2E] manifest 设备条目：${devicesMap.keys.join(', ')}');
  });
}
