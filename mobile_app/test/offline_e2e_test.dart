import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:path/path.dart' as p;
import 'package:sqflite_common_ffi/sqflite_ffi.dart';
import 'package:sqlite3/sqlite3.dart' as sqlite;
import 'package:stockloc_mobile/api.dart';
import 'package:stockloc_mobile/data/local_database.dart';
import 'package:stockloc_mobile/data/sync_engine.dart';

/// 真 Python 服务：`mobile_app/tool/mobile_test_server.py` 起一个临时库副本。
class TestServer {
  TestServer._(this.process, this.port, this.token, this.dbPath);

  final Process process;
  final int port;
  final String token;
  final String dbPath;

  static Future<TestServer> start(String root) async {
    final appDir = Directory.current;
    final repoRoot = appDir.parent.path;
    final script = p.join(appDir.path, 'tool', 'mobile_test_server.py');
    final process = await Process.start(
      'py',
      [script, '--root', root],
      workingDirectory: repoRoot,
      environment: {
        ...Platform.environment,
        'PYTHONPATH': repoRoot,
        'PYTHONUNBUFFERED': '1',
        'QT_QPA_PLATFORM': 'offscreen',
      },
    );

    final completer = Completer<Map<String, dynamic>>();
    final buffer = StringBuffer();
    process.stdout
        .transform(utf8.decoder)
        .transform(const LineSplitter())
        .listen((line) {
      if (completer.isCompleted) return;
      buffer.writeln(line);
      try {
        final decoded = jsonDecode(line);
        if (decoded is Map && decoded['port'] is int) {
          completer.complete(Map<String, dynamic>.from(decoded));
        }
      } catch (_) {
        // 启动日志，忽略
      }
    });
    process.stderr
        .transform(utf8.decoder)
        .listen((text) => stderr.write(text));

    final info = await completer.future.timeout(
      const Duration(seconds: 30),
      onTimeout: () => throw StateError('Python 服务没起来：$buffer'),
    );
    return TestServer._(
      process,
      info['port'] as int,
      info['token'] as String,
      info['db'] as String,
    );
  }

  Future<void> stop() async {
    try {
      process.stdin.writeln('stop');
      await process.stdin.flush();
      await process.exitCode.timeout(const Duration(seconds: 8));
      return;
    } catch (_) {
      // 进程已经退出 / stdin 已关
    }
    process.kill(ProcessSignal.sigkill);
    try {
      await process.exitCode.timeout(const Duration(seconds: 5));
    } catch (_) {}
  }
}

Map<String, int> countsOf(String dbPath) {
  final db = sqlite.sqlite3.open(dbPath, mode: sqlite.OpenMode.readOnly);
  try {
    int count(String table) =>
        (db.select('SELECT COUNT(*) AS n FROM $table').first['n'] as int);
    return {
      'ops': count('ops'),
      'stock_log': count('stock_log'),
      'slots': count('slots'),
    };
  } finally {
    db.close();
  }
}

double? slotQty(String dbPath, String uid) {
  final db = sqlite.sqlite3.open(dbPath, mode: sqlite.OpenMode.readOnly);
  try {
    final rows = db.select(
      'SELECT s.qty AS qty FROM slots s JOIN boxes b ON b.id = s.box_id '
      'WHERE b.uid = ? AND s.row = 0 AND s.col = 6',
      [uid],
    );
    if (rows.isEmpty) return null;
    final value = rows.first['qty'];
    return value is num ? value.toDouble() : null;
  } finally {
    db.close();
  }
}

void main() {
  setUpAll(() {
    sqfliteFfiInit();
    databaseFactory = databaseFactoryFfi;
  });

  test('真实服务：快照 → 断网改一格 → 重启仍在 → 回网自动同步并写 ops/stock_log', () async {
    final probe = await Process.run(
      'py',
      ['-c', 'import PySide6, requests'],
      workingDirectory: Directory.current.parent.path,
    );
    if (probe.exitCode != 0) {
      markTestSkipped('没有 Python/PySide6，跳过真服务验收');
      return;
    }

    final root = await Directory.systemTemp.createTemp('stockloc_e2e');
    addTearDown(() async {
      if (root.existsSync()) {
        try {
          await root.delete(recursive: true);
        } catch (_) {}
      }
    });

    var server = await TestServer.start(root.path);
    var api = ApiClient(
      baseUrl: 'http://127.0.0.1:${server.port}',
      token: server.token,
    );
    final dbPath = p.join(root.path, 'mobile.db');
    var db = await LocalDatabase.open(path: dbPath);
    var sync = SyncEngine(
      db: db,
      api: () => api,
      onUnauthorized: () => fail('真服务不应该返回 401'),
      onDataChanged: () {},
    );

    // 1. 全量灌库
    await sync.syncNow();
    expect(sync.phase, SyncPhase.online);
    final boxes = await db.boxes();
    expect(boxes, isNotEmpty);
    final uid = boxes
        .firstWhere((box) => box.name.startsWith('贴片元件盒'))
        .uid;
    final detail = await db.slotDetail(uid, 0, 6);
    expect(detail!.cell!.pn, '10K');
    expect(detail.cell!.qty, 100);
    // 模拟用户先看过这一格：缓存 base.hlc
    await sync.refreshSlotBase(uid, 0, 6);

    // 2. 关电脑（停服务），读一份基线计数
    sync.dispose();
    await server.stop();
    final before = countsOf(server.dbPath);
    expect(slotQty(server.dbPath, uid), 100);

    // 3. 断网状态下打开 App：本地库照样能查
    final offline = await db.slotDetail(uid, 0, 6);
    expect(offline!.cell!.pn, '10K');

    // 4. 断网改一格并保存
    final intent = await db.saveSlot(
      boxUid: uid,
      row: 0,
      col: 6,
      set: {'qty': 77.0, 'note': '断网改的'},
    );
    final edited = await db.slotDetail(uid, 0, 6);
    expect(edited!.cell!.qty, 77);
    expect(edited.cell!.note, '断网改的');
    expect((await db.outbox()).single.intentId, intent);

    // 5. 重启 App：关库再开，改动仍在、发件箱还在
    await db.close();
    db = await LocalDatabase.open(path: dbPath);
    final reopened = await db.slotDetail(uid, 0, 6);
    expect(reopened!.cell!.qty, 77);
    expect(reopened.cell!.note, '断网改的');
    expect((await db.outbox()).single.status, 'pending');

    // 6. 开电脑（同一个临时库），自动同步
    server = await TestServer.start(root.path);
    api = ApiClient(
      baseUrl: 'http://127.0.0.1:${server.port}',
      token: server.token,
    );
    sync = SyncEngine(
      db: db,
      api: () => api,
      onUnauthorized: () => fail('真服务不应该返回 401'),
      onDataChanged: () {},
    );
    await sync.syncNow();
    expect(sync.phase, SyncPhase.online);
    expect((await db.outbox(pendingOnly: false)).single.status, 'done');
    expect((await db.slotDetail(uid, 0, 6))!.cell!.qty, 77);

    sync.dispose();
    await server.stop();
    await db.close();

    // 7. 服务端确实多了 op 与 stock_log，数量也变了
    final after = countsOf(server.dbPath);
    expect(after['ops']!, greaterThan(before['ops']!));
    expect(after['stock_log']!, greaterThan(before['stock_log']!));
    expect(slotQty(server.dbPath, uid), 77);
  }, timeout: const Timeout(Duration(minutes: 3)));
}
