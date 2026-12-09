import 'dart:convert';
import 'dart:math';

import 'package:path/path.dart' as p;
import 'package:sqflite/sqflite.dart';

import '../models.dart';

/// 本地库 schema 版本。
///
/// v1：同步五张表 + 发件箱。
/// v2：补上搜索用的索引（`slots.label/note`、`parts.name/spec`、`boxes.name`、
/// `pending_parts.base_pn`）。迁移只加索引，不动数据。
/// v3：坚果云同步用的 ops 日志与字段时钟（`dav_ops` / `dav_clock`）。
/// 只增表，不动已有数据。
/// v5：板子库（`boards`）与焊接进度（`weld_marks`）：手机上能看板子库、
/// 焊接页能接着电脑/另一台手机的进度焊；同样只增表。
/// v6：盒子存储方式（散料 / 编带 / 飞达）。
const int kLocalSchemaVersion = 6;

/// 本地库里的一个待同步动作（发件箱一行）。
class OutboxEntry {
  OutboxEntry({
    required this.intentId,
    required this.kind,
    required this.boxUid,
    required this.target,
    required this.row,
    required this.col,
    required this.payload,
    required this.base,
    required this.createdAt,
    required this.status,
    required this.lastError,
    required this.errorDetail,
    required this.tries,
  });

  final String intentId;

  /// `cell_patch` / `cell_delete` / `pending_add` / `pending_patch` /
  /// `pending_delete` / `stock_in`
  final String kind;
  final String boxUid;
  final String target;
  final int? row;
  final int? col;

  /// 完整请求体 JSON（重发时原样用，`intent_id` 也在里面）。
  final String payload;
  final String base;
  final String createdAt;

  /// pending | sending | conflict | rejected | superseded | discarded | done
  final String status;
  final String lastError;

  /// 409 的 `detail` JSON（`current` / `field` / `current_hlc`）。
  final String errorDetail;
  final int tries;

  Map<String, dynamic> get body =>
      Map<String, dynamic>.from(jsonDecode(payload) as Map);

  Map<String, dynamic> get detail {
    if (errorDetail.isEmpty) return const {};
    try {
      final decoded = jsonDecode(errorDetail);
      return decoded is Map ? Map<String, dynamic>.from(decoded) : const {};
    } catch (_) {
      return const {};
    }
  }

  bool get isCell => kind == 'cell_patch' || kind == 'cell_delete';
}

/// 本地 SQLite：手机端的「当前状态副本」+ 发件箱。
///
/// 设计要点（契约 §4.7、§7.5）：
/// - 只存有料的格位；空格位按盒子的 rows×cols 现补（省体积，且删除语义简单）。
/// - `qty` 允许 NULL：NULL = 数量未知，绝不当 0。
/// - 所有只读页面只查这里；网络同步只由 [SyncEngine] 调 [applySnapshot] /
///   [applyChanges] 改这些表。
class LocalDatabase {
  LocalDatabase._(this.db);

  final Database db;

  static Future<LocalDatabase> open({
    String? path,
    int version = kLocalSchemaVersion,
  }) async {
    final target = path ?? p.join(await getDatabasesPath(), 'stockloc.db');
    final database = await openDatabase(
      target,
      version: version,
      onConfigure: (db) async {
        await db.execute('PRAGMA foreign_keys = OFF');
      },
      onCreate: (db, v) => _createSchema(db, v),
      onUpgrade: _upgrade,
    );
    return LocalDatabase._(database);
  }

  /// 测试用：内存库（同一个连接里数据在 `close` 前一直存在）。
  static Future<LocalDatabase> openInMemory({
    int version = kLocalSchemaVersion,
  }) => open(path: inMemoryDatabasePath, version: version);

  Future<void> close() => db.close();

  // ---------------- schema ----------------

  static Future<void> _createSchema(Database db, int version) async {
    await _createV1(db);
    if (version >= 2) await _createV2Indexes(db);
    if (version >= 3) await _createV3DavTables(db);
    if (version >= 5) await _createV5Boards(db);
    if (version >= 6) await _createV6BoxStorageType(db);
  }

  static Future<void> _upgrade(
    Database db,
    int oldVersion,
    int newVersion,
  ) async {
    for (var v = oldVersion + 1; v <= newVersion; v++) {
      switch (v) {
        case 2:
          await _createV2Indexes(db);
          break;
        case 3:
          await _createV3DavTables(db);
          break;
        case 4:
          // 1.1.11 把 3D 画质默认值提到 3.0（设备原生），真机上又热又涩；
          // 1.1.13 默认回到 2.0，并把那一版写进去的 3.0 一并清掉 ——
          // 用户之后自己选「高清」会重新写入，不再被这次迁移覆盖。
          await db.delete(
            'meta',
            where: 'k = ? AND v = ?',
            whereArgs: ['weld.quality', '3.0'],
          );
          break;
        case 5:
          await _createV5Boards(db);
          break;
        case 6:
          await _createV6BoxStorageType(db);
          break;
      }
    }
  }

  static Future<void> _createV6BoxStorageType(Database db) async {
    final columns = await db.rawQuery('PRAGMA table_info(boxes)');
    if (!columns.any((column) => column['name'] == 'storage_type')) {
      await db.execute(
        "ALTER TABLE boxes ADD COLUMN storage_type TEXT NOT NULL DEFAULT '散料'",
      );
    }
  }

  /// 板子库 + 焊接进度：手机也能看板子库、接着电脑焊过的板子焊。
  ///
  /// 与桌面端 `bom_boards` / `weld_marks` 对齐；图片只在 `image_sha1` 里放哈希，
  /// 字节走 WebDAV 的内容寻址文件（`board-images/<sha1>.png`），缺图时界面按
  /// 「没有板图」显示，不影响看 BOM。
  static Future<void> _createV5Boards(Database db) async {
    await db.execute('''
      CREATE TABLE IF NOT EXISTS boards (
        uid TEXT PRIMARY KEY,
        name TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT '',
        root TEXT NOT NULL DEFAULT '',
        source TEXT NOT NULL DEFAULT '',
        kind TEXT NOT NULL DEFAULT 'bom',
        rows_json TEXT NOT NULL DEFAULT '[]',
        image_sha1 TEXT NOT NULL DEFAULT '',
        row_count INTEGER NOT NULL DEFAULT 0,
        rev TEXT NOT NULL DEFAULT ''
      )
    ''');
    await db.execute(
      'CREATE INDEX IF NOT EXISTS idx_boards_kind ON boards(kind, created_at)',
    );
    await db.execute('''
      CREATE TABLE IF NOT EXISTS weld_marks (
        board TEXT PRIMARY KEY,
        record TEXT NOT NULL DEFAULT '{}',
        rev TEXT NOT NULL DEFAULT '',
        dirty INTEGER NOT NULL DEFAULT 0
      ) WITHOUT ROWID
    ''');
  }

  static Future<void> _createV1(Database db) async {
    await db.execute('''
      CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)
    ''');
    await db.execute('''
      CREATE TABLE boxes (
        uid TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        rows INTEGER NOT NULL,
        cols INTEGER NOT NULL,
        blocks INTEGER NOT NULL DEFAULT 1,
        block_width INTEGER NOT NULL DEFAULT 0,
        cell_w REAL NOT NULL DEFAULT 25,
        cell_h REAL NOT NULL DEFAULT 22,
        note TEXT NOT NULL DEFAULT '',
        rect TEXT NOT NULL DEFAULT '0,0,1,1',
        quad TEXT NOT NULL DEFAULT '',
        has_photo INTEGER NOT NULL DEFAULT 0,
        box_rev TEXT NOT NULL DEFAULT '',
        rev TEXT NOT NULL DEFAULT '',
        dirty INTEGER NOT NULL DEFAULT 0,
        deleted INTEGER NOT NULL DEFAULT 0
      )
    ''');
    await db.execute('''
      CREATE TABLE slots (
        box_uid TEXT NOT NULL,
        row INTEGER NOT NULL,
        col INTEGER NOT NULL,
        label TEXT NOT NULL DEFAULT '',
        cell_number INTEGER NOT NULL DEFAULT 0,
        pn TEXT NOT NULL DEFAULT '',
        qty REAL,
        unit TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '',
        spec TEXT NOT NULL DEFAULT '',
        voltage TEXT NOT NULL DEFAULT '',
        base TEXT NOT NULL DEFAULT '',
        rev TEXT NOT NULL DEFAULT '',
        dirty INTEGER NOT NULL DEFAULT 0,
        conflict INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (box_uid, row, col)
      ) WITHOUT ROWID
    ''');
    await db.execute('''
      CREATE TABLE parts (
        pn TEXT PRIMARY KEY,
        name TEXT NOT NULL DEFAULT '',
        name_text TEXT NOT NULL DEFAULT '',
        spec TEXT NOT NULL DEFAULT '',
        voltage TEXT NOT NULL DEFAULT '',
        unit TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '',
        lcsc TEXT NOT NULL DEFAULT '',
        dielectric TEXT NOT NULL DEFAULT '',
        tolerance TEXT NOT NULL DEFAULT '',
        link TEXT NOT NULL DEFAULT '',
        rev TEXT NOT NULL DEFAULT '',
        dirty INTEGER NOT NULL DEFAULT 0,
        conflict INTEGER NOT NULL DEFAULT 0
      )
    ''');
    await db.execute('''
      CREATE TABLE pending_parts (
        pn TEXT PRIMARY KEY,
        base_pn TEXT NOT NULL DEFAULT '',
        spec TEXT NOT NULL DEFAULT '',
        qty REAL,
        rev TEXT NOT NULL DEFAULT '',
        dirty INTEGER NOT NULL DEFAULT 0,
        conflict INTEGER NOT NULL DEFAULT 0
      )
    ''');
    await db.execute('''
      CREATE TABLE bom (
        parent TEXT NOT NULL,
        child TEXT NOT NULL,
        qty REAL NOT NULL DEFAULT 0,
        rev TEXT NOT NULL DEFAULT '',
        dirty INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (parent, child)
      ) WITHOUT ROWID
    ''');
    await db.execute('''
      CREATE TABLE outbox (
        intent_id TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        box_uid TEXT NOT NULL DEFAULT '',
        target TEXT NOT NULL DEFAULT '',
        row INTEGER,
        col INTEGER,
        payload TEXT NOT NULL,
        base TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        last_error TEXT NOT NULL DEFAULT '',
        error_detail TEXT NOT NULL DEFAULT '',
        tries INTEGER NOT NULL DEFAULT 0
      )
    ''');
    await db.execute('CREATE INDEX idx_slots_pn ON slots(pn)');
  }

  static Future<void> _createV2Indexes(Database db) async {
    await db.execute(
      'CREATE INDEX IF NOT EXISTS idx_slots_box ON slots(box_uid, row, col)',
    );
    await db.execute(
      'CREATE INDEX IF NOT EXISTS idx_slots_label ON slots(label)',
    );
    await db.execute(
      'CREATE INDEX IF NOT EXISTS idx_slots_note ON slots(note)',
    );
    await db.execute(
      'CREATE INDEX IF NOT EXISTS idx_parts_name ON parts(name)',
    );
    await db.execute(
      'CREATE INDEX IF NOT EXISTS idx_parts_spec ON parts(spec)',
    );
    await db.execute(
      'CREATE INDEX IF NOT EXISTS idx_boxes_name ON boxes(name)',
    );
    await db.execute(
      'CREATE INDEX IF NOT EXISTS idx_pending_base ON pending_parts(base_pn)',
    );
  }

  /// 坚果云同步的 op 日志：本机发件箱转成 op 后先落这里，发布成功才标记
  /// `published=1`；拉回来的 op 也按 `op_id` 去重后存进来，qty 折叠要用。
  static Future<void> _createV3DavTables(Database db) async {
    await db.execute('''
      CREATE TABLE IF NOT EXISTS dav_ops (
        op_id TEXT PRIMARY KEY,
        device TEXT NOT NULL,
        seq INTEGER NOT NULL,
        hlc TEXT NOT NULL,
        ts_utc TEXT NOT NULL DEFAULT '',
        batch TEXT NOT NULL DEFAULT '',
        action TEXT NOT NULL DEFAULT '',
        tbl TEXT NOT NULL,
        key_json TEXT NOT NULL,
        field TEXT NOT NULL DEFAULT '',
        kind TEXT NOT NULL DEFAULT 'set',
        old_json TEXT NOT NULL DEFAULT '',
        new_json TEXT NOT NULL DEFAULT '',
        delta REAL,
        schema_v INTEGER NOT NULL DEFAULT 1,
        published INTEGER NOT NULL DEFAULT 0,
        intent_id TEXT NOT NULL DEFAULT ''
      )
    ''');
    await db.execute(
      'CREATE INDEX IF NOT EXISTS idx_dav_ops_pending '
      'ON dav_ops(device, published, seq)',
    );
    await db.execute(
      'CREATE INDEX IF NOT EXISTS idx_dav_ops_key '
      'ON dav_ops(tbl, key_json, field)',
    );
    await db.execute('''
      CREATE TABLE IF NOT EXISTS dav_clock (
        tbl TEXT NOT NULL,
        key_json TEXT NOT NULL,
        field TEXT NOT NULL,
        hlc TEXT NOT NULL,
        op_id TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (tbl, key_json, field)
      ) WITHOUT ROWID
    ''');
  }

  // ---------------- meta ----------------

  Future<String?> metaValue(String key) async {
    final rows = await db.query(
      'meta',
      columns: ['v'],
      where: 'k = ?',
      whereArgs: [key],
    );
    return rows.isEmpty ? null : rows.first['v'] as String;
  }

  Future<void> setMetaValue(String key, String value) => db.insert('meta', {
    'k': key,
    'v': value,
  }, conflictAlgorithm: ConflictAlgorithm.replace);

  Future<String> get syncedCursor async =>
      await metaValue('synced_cursor') ?? '';

  Future<bool> get hasSnapshot async =>
      (await metaValue('initial_synced')) == '1';

  Future<DateTime?> get lastSyncAt async {
    final text = await metaValue('last_sync_at');
    if (text == null || text.isEmpty) return null;
    return DateTime.tryParse(text)?.toLocal();
  }

  Future<void> markSyncDone(DateTime time) async {
    await setMetaValue('last_sync_at', time.toUtc().toIso8601String());
  }

  Future<Map<String, int>> stats() async {
    Future<int> count(String table, [String? where]) async {
      final rows = await db.rawQuery(
        'SELECT COUNT(*) AS n FROM $table${where == null ? '' : ' WHERE $where'}',
      );
      return (rows.first['n'] as num?)?.toInt() ?? 0;
    }

    return {
      'boxes': await count('boxes', 'deleted = 0'),
      'slots': await count('slots', "pn <> ''"),
      'parts': await count('parts'),
      'pending': await count('pending_parts'),
      'bom': await count('bom'),
      'outbox': await count(
        'outbox',
        "status IN ('pending','sending','conflict')",
      ),
      'conflicts':
          await count('slots', 'conflict = 1') +
          await count('pending_parts', 'conflict = 1'),
    };
  }

  /// 换电脑 / 重新配对：本地状态与发件箱全部清掉，等下一次全量。
  Future<void> resetForNewServer() async {
    await db.transaction((txn) async {
      for (final table in [
        'boxes',
        'slots',
        'parts',
        'pending_parts',
        'bom',
        'outbox',
        'dav_ops',
        'dav_clock',
      ]) {
        await txn.delete(table);
      }
      for (final key in [
        'synced_cursor',
        'initial_synced',
        'last_sync_at',
        'server_id',
        'db_uuid',
        'api',
        'dav_device',
        'dav_seq',
        'dav_hlc_ms',
        'dav_hlc_counter',
        'dav_library',
        'dav_baseline',
      ]) {
        await txn.delete('meta', where: 'k = ?', whereArgs: [key]);
      }
      await txn.delete('meta', where: "k LIKE 'dav_cursor:%'");
    });
  }

  /// 401 / 解除配对：发件箱里的改动已无权限提交（契约 §2.6），清掉；
  /// 只读缓存保留，重新配对后立刻能看。
  Future<void> clearOutbox() async {
    await db.transaction((txn) async {
      await txn.delete('outbox');
      await txn.update('slots', {'dirty': 0, 'conflict': 0});
      await txn.update('parts', {'dirty': 0, 'conflict': 0});
      await txn.update('pending_parts', {'dirty': 0, 'conflict': 0});
    });
  }

  // ---------------- 板子库 / 焊接进度 ----------------

  /// 板子库里的一份档案（手机上只读列表 + 详情）。
  Future<List<Map<String, Object?>>> boards({
    String kind = '',
    String search = '',
  }) async {
    final where = <String>['1 = 1'];
    final args = <Object?>[];
    if (kind.isNotEmpty) {
      where.add('kind = ?');
      args.add(kind);
    }
    final keyword = search.trim();
    if (keyword.isNotEmpty) {
      where.add(
        '(name LIKE ? OR root LIKE ? OR source LIKE ? OR created_at LIKE ?)',
      );
      args.addAll(['%$keyword%', '%$keyword%', '%$keyword%', '%$keyword%']);
    }
    return db.query(
      'boards',
      where: where.join(' AND '),
      whereArgs: args,
      orderBy: 'created_at DESC, uid DESC',
    );
  }

  /// 一份档案的 BOM 行（解析好的 list，元素字段同桌面端 `bom_boards.rows_json`）。
  Future<List<Map<String, dynamic>>> boardRows(String uid) async {
    final rows = await db.query(
      'boards',
      columns: ['rows_json'],
      where: 'uid = ?',
      whereArgs: [uid],
      limit: 1,
    );
    if (rows.isEmpty) return const [];
    try {
      final decoded = jsonDecode(_str(rows.first['rows_json']));
      if (decoded is! List) return const [];
      return [
        for (final item in decoded)
          if (item is Map) Map<String, dynamic>.from(item),
      ];
    } catch (_) {
      return const [];
    }
  }

  /// 记下本机板上传过的板图哈希（同步时按内容寻址去取字节）。
  Future<void> setBoardImage(String uid, String sha1) async {
    await db.update(
      'boards',
      {'image_sha1': sha1},
      where: 'uid = ?',
      whereArgs: [uid],
    );
  }

  /// 一块板的焊接进度；没有就 null。
  Future<Map<String, dynamic>?> weldRecord(String board) async {
    final rows = await db.query(
      'weld_marks',
      columns: ['record'],
      where: 'board = ?',
      whereArgs: [board],
      limit: 1,
    );
    if (rows.isEmpty) return null;
    try {
      final decoded = jsonDecode(_str(rows.first['record']));
      return decoded is Map ? Map<String, dynamic>.from(decoded) : null;
    } catch (_) {
      return null;
    }
  }

  /// 所有焊接进度（板子标识 → 记录）。
  Future<Map<String, Map<String, dynamic>>> weldRecords() async {
    final out = <String, Map<String, dynamic>>{};
    for (final row in await db.query(
      'weld_marks',
      columns: ['board', 'record'],
    )) {
      final board = _str(row['board']);
      try {
        final decoded = jsonDecode(_str(row['record']));
        if (board.isNotEmpty && decoded is Map) {
          out[board] = Map<String, dynamic>.from(decoded);
        }
      } catch (_) {
        continue;
      }
    }
    return out;
  }

  /// 本机改了焊接进度：先本地生效，标记 dirty，下次同步转成 op 发出去。
  /// 空记录（`record` 为 null）等于「这块板清空」，同步时发 `del`。
  Future<void> saveWeldRecord(
    String board,
    Map<String, dynamic>? record,
  ) async {
    if (board.isEmpty) return;
    if (record == null || record.isEmpty) {
      await db.delete('weld_marks', where: 'board = ?', whereArgs: [board]);
      await db.rawInsert(
        'INSERT INTO weld_marks(board, record, rev, dirty) VALUES(?,?,?,1) '
        'ON CONFLICT(board) DO UPDATE SET record=excluded.record, dirty=1',
        [board, '{}', ''],
      );
      return;
    }
    await db.rawInsert(
      'INSERT INTO weld_marks(board, record, rev, dirty) VALUES(?,?,?,1) '
      'ON CONFLICT(board) DO UPDATE SET record=excluded.record, dirty=1',
      [board, jsonEncode(record), ''],
    );
  }

  // ---------------- 只读查询 ----------------

  Future<List<BoxSummary>> boxes() async {
    final rows = await db.rawQuery('''
      SELECT b.*,
             (SELECT COUNT(*) FROM slots s
               WHERE s.box_uid = b.uid AND s.pn <> '') AS filled
      FROM boxes b
      WHERE b.deleted = 0
      ORDER BY b.name COLLATE NOCASE
    ''');
    return rows.map(_boxSummary).toList();
  }

  BoxSummary _boxSummary(Map<String, Object?> row) {
    final rows = _int(row['rows']);
    final cols = _int(row['cols']);
    final filled = _int(row['filled']);
    final hasPhoto = _int(row['has_photo']) == 1;
    final uid = _str(row['uid']);
    return BoxSummary(
      uid: uid,
      name: _str(row['name']),
      rows: rows,
      cols: cols,
      blocks: _int(row['blocks'], fallback: 1),
      blockWidth: _int(row['block_width']),
      cellW: _double(row['cell_w']) ?? 25,
      cellH: _double(row['cell_h']) ?? 22,
      note: _str(row['note']),
      storageType: _str(row['storage_type'], fallback: '散料'),
      filled: filled,
      empty: rows * cols - filled,
      cells: rows * cols,
      hasPhoto: hasPhoto,
      thumbUrl: hasPhoto ? '/api/boxes/$uid/thumb.png' : '',
      photoUrl: hasPhoto ? '/api/boxes/$uid/photo' : '',
      boxRev: _str(row['box_rev']),
    );
  }

  Future<BoxSummary?> box(String uid) async {
    final rows = await db.rawQuery(
      '''
      SELECT b.*,
             (SELECT COUNT(*) FROM slots s
               WHERE s.box_uid = b.uid AND s.pn <> '') AS filled
      FROM boxes b WHERE b.uid = ? AND b.deleted = 0
    ''',
      [uid],
    );
    return rows.isEmpty ? null : _boxSummary(rows.first);
  }

  /// 库里该盒子的全部格位（有料 + 空格位现补）。
  Future<BoxGrid?> boxGrid(String uid) async {
    final boxRows = await db.query(
      'boxes',
      where: 'uid = ? AND deleted = 0',
      whereArgs: [uid],
    );
    if (boxRows.isEmpty) return null;
    final box = boxRows.first;
    final cols = _int(box['cols']);
    final rows = _int(box['rows']);
    final blocks = _int(box['blocks'], fallback: 1);
    final slots = await db.rawQuery(
      '''
      SELECT s.*, p.unit AS part_unit
      FROM slots s LEFT JOIN parts p ON p.pn = s.pn
      WHERE s.box_uid = ?
    ''',
      [uid],
    );
    final byIndex = <int, Map<String, Object?>>{
      for (final row in slots) _int(row['row']) * cols + _int(row['col']): row,
    };
    final cells = <GridCell>[];
    for (var row = 0; row < rows; row++) {
      for (var col = 0; col < cols; col++) {
        final slot = byIndex[row * cols + col];
        final pn = _str(slot?['pn']).trim();
        final has = pn.isNotEmpty;
        final storedLabel = _str(slot?['label']);
        cells.add(
          GridCell(
            row: row,
            col: col,
            label: storedLabel.isNotEmpty
                ? storedLabel
                : cellLabel(row, col, cols, blocks),
            cellNumber:
                (slot?['cell_number'] as num?)?.toInt() ?? row * cols + col + 1,
            has: has,
            pn: has ? pn : '',
            qty: has ? _double(slot?['qty']) : null,
            unit: has ? _str(slot?['part_unit']) : '',
            note: has ? _str(slot?['note']) : '',
            conflict: _int(slot?['conflict']) == 1,
          ),
        );
      }
    }
    return BoxGrid(
      boxUid: uid,
      rows: rows,
      cols: cols,
      blocks: blocks,
      boxRev: _str(box['box_rev']),
      cells: cells,
    );
  }

  /// 拍照重排用：这一盒所有有料格位的完整内容（含规格/耐压/备注和档案里的名称）。
  ///
  /// 与 [boxGrid] 的区别：这里带 `spec` / `voltage` / `name`，移动格位时要用它们
  /// 把整格内容搬到新位置。
  Future<List<Map<String, Object?>>> boxSlots(String uid) async {
    return db.rawQuery(
      '''
      SELECT s.row, s.col, s.pn, s.qty, s.note, s.spec, s.voltage,
             s.label, p.name AS part_name
      FROM slots s LEFT JOIN parts p ON p.pn = s.pn
      WHERE s.box_uid = ? AND s.pn <> ''
      ORDER BY s.row, s.col
    ''',
      [uid],
    );
  }

  Future<SlotDetail?> slotDetail(String boxUid, int row, int col) async {
    final boxRows = await db.query(
      'boxes',
      where: 'uid = ? AND deleted = 0',
      whereArgs: [boxUid],
    );
    if (boxRows.isEmpty) return null;
    final box = boxRows.first;
    final cols = _int(box['cols']);
    final blocks = _int(box['blocks'], fallback: 1);
    final slotRows = await db.query(
      'slots',
      where: 'box_uid = ? AND row = ? AND col = ?',
      whereArgs: [boxUid, row, col],
      limit: 1,
    );
    final slot = slotRows.isEmpty ? null : slotRows.first;
    final pn = _str(slot?['pn']).trim();
    final part = pn.isEmpty ? null : await _part(pn);
    final label = _str(slot?['label']).isNotEmpty
        ? _str(slot!['label'])
        : cellLabel(row, col, cols, blocks);

    final sameRows = await db.rawQuery(
      '''
      SELECT s.*, b.name AS box_name
      FROM slots s JOIN boxes b ON b.uid = s.box_uid
      WHERE s.pn = ? AND s.pn <> ''
        AND NOT (s.box_uid = ? AND s.row = ? AND s.col = ?)
      ORDER BY b.name COLLATE NOCASE, s.row, s.col
      LIMIT 21
    ''',
      [pn, boxUid, row, col],
    );
    final same = sameRows
        .take(20)
        .map(
          (item) => SameLocation(
            boxUid: _str(item['box_uid']),
            boxName: _str(item['box_name']),
            row: _int(item['row']),
            col: _int(item['col']),
            label: _str(item['label']),
            qty: _double(item['qty']),
          ),
        )
        .toList();

    return SlotDetail(
      boxUid: boxUid,
      row: row,
      col: col,
      label: label,
      cellNumber:
          (slot?['cell_number'] as num?)?.toInt() ?? row * cols + col + 1,
      boxRev: _str(box['box_rev']),
      writable: true,
      cell: pn.isEmpty
          ? null
          : SlotCell(
              pn: pn,
              qty: _double(slot?['qty']),
              note: _str(slot?['note']),
              spec: _str(slot?['spec']),
              voltage: _str(slot?['voltage']),
            ),
      part: part,
      samePn: same,
      samePnTruncated: sameRows.length > 20,
      pending: await pendingItems(),
      conflict: _int(slot?['conflict']) == 1,
      baseHlc: _decodeBase(_str(slot?['base'])),
    );
  }

  Future<PartInfo?> _part(String pn) async {
    final rows = await db.query(
      'parts',
      where: 'pn = ?',
      whereArgs: [pn],
      limit: 1,
    );
    if (rows.isEmpty) return null;
    final row = rows.first;
    return PartInfo(
      pn: _str(row['pn']),
      name: _str(row['name']),
      nameText: _str(row['name_text']),
      unit: _str(row['unit']),
      spec: _str(row['spec']),
      voltage: _str(row['voltage']),
      note: _str(row['note']),
      lcsc: _str(row['lcsc']),
      dielectric: _str(row['dielectric']),
      tolerance: _str(row['tolerance']),
      link: _str(row['link']),
    );
  }

  /// 本地搜索：语义照契约 §3.3（`q` 是格位号时按 label；否则 LIKE 四个字段 +
  /// 类别文本）。分页是偏移量，[offset] 从 0 开始。
  Future<SearchResult> search(
    String query, {
    int limit = 50,
    int offset = 0,
  }) async {
    var keyword = query.trim().replaceAll('Ω', 'R').replaceAll('ω', 'R');
    final isCell = RegExp(r'^\d{1,3}-\d{1,3}$').hasMatch(keyword);
    final where = <String>["b.deleted = 0", "s.pn <> ''"];
    final args = <Object?>[];
    if (isCell) {
      where.add('s.label = ?');
      args.add(keyword);
    } else if (keyword.isNotEmpty) {
      final like = '%$keyword%';
      where.add(
        '(s.pn LIKE ? OR s.note LIKE ? OR b.name LIKE ? '
        'OR p.name LIKE ? OR lower(p.name_text) LIKE ?)',
      );
      args.addAll([like, like, like, like, '%${keyword.toLowerCase()}%']);
    }
    final from =
        '''
      FROM slots s
      JOIN boxes b ON b.uid = s.box_uid
      LEFT JOIN parts p ON p.pn = s.pn
      WHERE ${where.join(' AND ')}
    ''';
    final countRows = await db.rawQuery('SELECT COUNT(*) AS n $from', args);
    final total = (countRows.first['n'] as num?)?.toInt() ?? 0;
    final rows = await db.rawQuery(
      '''
      SELECT s.*, b.name AS box_name, p.name AS part_name,
             p.name_text AS part_name_text, p.unit AS part_unit,
             p.lcsc AS part_lcsc
      $from
      ORDER BY b.name COLLATE NOCASE, s.row, s.col
      LIMIT ? OFFSET ?
    ''',
      [...args, limit, offset],
    );

    final items = rows.map((row) {
      final nameText = _str(row['part_name_text']);
      return SearchItem(
        pn: _str(row['pn']),
        name: _str(row['part_name']),
        nameText: nameText,
        qty: _double(row['qty']),
        unit: _str(row['part_unit']),
        spec: _str(row['spec']),
        voltage: _str(row['voltage']),
        lcsc: _str(row['part_lcsc']),
        note: _str(row['note']),
        boxUid: _str(row['box_uid']),
        boxName: _str(row['box_name']),
        row: _int(row['row']),
        col: _int(row['col']),
        label: _str(row['label']),
        cellNumber: _int(row['cell_number']),
        conflict: _int(row['conflict']) == 1,
      );
    }).toList();

    final next = offset + items.length;
    return SearchResult(
      items: items,
      cursor: 'o$next',
      hasMore: next < total,
      totalEstimate: total,
    );
  }

  /// 待入库列表（`q` 为空时是全部）。名称等档案字段按 `base_pn` 关联 parts。
  Future<List<PendingItem>> pendingItems({String q = ''}) async {
    final keyword = q.trim();
    final rows = await db.rawQuery('''
      SELECT pp.*, p.name AS part_name, p.voltage AS part_voltage,
             p.lcsc AS part_lcsc, p.unit AS part_unit
      FROM pending_parts pp
      LEFT JOIN parts p ON p.pn = pp.base_pn
      ${keyword.isEmpty ? '' : 'WHERE pp.pn LIKE ? OR p.name LIKE ?'}
    ''', keyword.isEmpty ? null : ['%$keyword%', '%$keyword%']);
    final items = rows
        .map(
          (row) => PendingItem(
            pn: _str(row['pn']),
            basePn: _str(row['base_pn']),
            spec: _str(row['spec']),
            name: _str(row['part_name']),
            qty: _double(row['qty']),
            voltage: _str(row['part_voltage']),
            lcsc: _str(row['part_lcsc']),
            conflict: _int(row['conflict']) == 1,
          ),
        )
        .toList();
    items.sort((a, b) => _natural(a.pn, b.pn));
    return items;
  }

  Future<List<BomRow>> bomRows({String? parent, int limit = 5000}) async {
    final rows = await db.query(
      'bom',
      where: parent == null ? null : 'parent = ?',
      whereArgs: parent == null ? null : [parent],
      orderBy: 'parent, child',
      limit: limit,
    );
    return rows
        .map(
          (row) => BomRow(
            parent: _str(row['parent']),
            child: _str(row['child']),
            qty: _double(row['qty']) ?? 0,
          ),
        )
        .toList();
  }

  // ---------------- 本地写入 + 发件箱 ----------------

  /// 保存一格：先改本地（立刻反映到 UI），同时把请求体写进发件箱。
  ///
  /// [set] 只放真正改了的字段（字段级语义，契约 §6.3）。
  Future<String> saveSlot({
    required String boxUid,
    required int row,
    required int col,
    required Map<String, Object?> set,
    String action = '手机编辑格位',
  }) async {
    final intent = newIntentId();
    await db.transaction((txn) async {
      final boxRows = await txn.query(
        'boxes',
        columns: ['cols', 'blocks'],
        where: 'uid = ?',
        whereArgs: [boxUid],
        limit: 1,
      );
      if (boxRows.isEmpty) throw StateError('盒子不存在：$boxUid');
      final cols = _int(boxRows.first['cols']);
      final blocks = _int(boxRows.first['blocks'], fallback: 1);

      final rows = await txn.query(
        'slots',
        where: 'box_uid = ? AND row = ? AND col = ?',
        whereArgs: [boxUid, row, col],
        limit: 1,
      );
      final current = rows.isEmpty ? <String, Object?>{} : rows.first;
      final currentBase = _decodeBase(_str(current['base']));
      final pn = set.containsKey('pn')
          ? _str(set['pn']).trim()
          : _str(current['pn']);
      final qty = set.containsKey('qty')
          ? _double(set['qty'])
          : _double(current['qty']);
      final note = set.containsKey('note')
          ? _str(set['note'])
          : _str(current['note']);
      final spec = set.containsKey('spec')
          ? _str(set['spec'])
          : _str(current['spec']);
      final voltage = set.containsKey('voltage')
          ? _str(set['voltage'])
          : _str(current['voltage']);
      final label = cellLabel(row, col, cols, blocks);
      final rev = _str(current['rev']);

      await txn.rawInsert(
        '''
        INSERT INTO slots
          (box_uid,row,col,label,cell_number,pn,qty,unit,note,spec,voltage,
           base,rev,dirty,conflict)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,1,0)
        ON CONFLICT(box_uid,row,col) DO UPDATE SET
          label=excluded.label, cell_number=excluded.cell_number,
          pn=excluded.pn, qty=excluded.qty, note=excluded.note,
          spec=excluded.spec, voltage=excluded.voltage,
          dirty=1, conflict=0
      ''',
        [
          boxUid,
          row,
          col,
          label,
          row * cols + col + 1,
          pn,
          qty,
          _str(current['unit']),
          note,
          spec,
          voltage,
          jsonEncode(currentBase),
          rev,
        ],
      );

      await _applyLocalPartFields(txn, pn, set);

      final baseOut = <String, String?>{};
      for (final field in const ['pn', 'qty', 'note', 'spec', 'voltage', '*']) {
        baseOut[field] = currentBase[field];
      }
      await _enqueue(
        txn,
        OutboxEntry(
          intentId: intent,
          kind: 'cell_patch',
          boxUid: boxUid,
          target: '',
          row: row,
          col: col,
          payload: jsonEncode({
            'set': set,
            'base': {'hlc': baseOut},
            'intent_id': intent,
            'action': action,
          }),
          base: jsonEncode(baseOut),
          createdAt: _now(),
          status: 'pending',
          lastError: '',
          errorDetail: '',
          tries: 0,
        ),
      );
    });
    return intent;
  }

  /// 清空格位：本地立刻变空，请求进发件箱（DELETE，precondition = pn + `*`）。
  Future<String> clearSlot({
    required String boxUid,
    required int row,
    required int col,
    String action = '手机清空格位',
  }) async {
    final intent = newIntentId();
    await db.transaction((txn) async {
      final boxRows = await txn.query(
        'boxes',
        columns: ['cols', 'blocks'],
        where: 'uid = ?',
        whereArgs: [boxUid],
        limit: 1,
      );
      if (boxRows.isEmpty) throw StateError('盒子不存在：$boxUid');
      final cols = _int(boxRows.first['cols']);
      final blocks = _int(boxRows.first['blocks'], fallback: 1);
      final rows = await txn.query(
        'slots',
        where: 'box_uid = ? AND row = ? AND col = ?',
        whereArgs: [boxUid, row, col],
        limit: 1,
      );
      final current = rows.isEmpty ? <String, Object?>{} : rows.first;
      final base = _decodeBase(_str(current['base']));
      final baseOut = {'pn': base['pn'], '*': base['*']};

      await txn.rawInsert(
        '''
        INSERT INTO slots
          (box_uid,row,col,label,cell_number,pn,qty,unit,note,spec,voltage,
           base,rev,dirty,conflict)
        VALUES (?,?,?,?,?,'',NULL,'','','','',?,?,1,0)
        ON CONFLICT(box_uid,row,col) DO UPDATE SET
          label=excluded.label, cell_number=excluded.cell_number,
          pn='', qty=NULL, note='', spec='', voltage='',
          dirty=1, conflict=0
      ''',
        [
          boxUid,
          row,
          col,
          cellLabel(row, col, cols, blocks),
          row * cols + col + 1,
          jsonEncode(base),
          _str(current['rev']),
        ],
      );

      await _enqueue(
        txn,
        OutboxEntry(
          intentId: intent,
          kind: 'cell_delete',
          boxUid: boxUid,
          target: '',
          row: row,
          col: col,
          payload: jsonEncode({
            'base': {'hlc': baseOut},
            'intent_id': intent,
            'action': action,
          }),
          base: jsonEncode(baseOut),
          createdAt: _now(),
          status: 'pending',
          lastError: '',
          errorDetail: '',
          tries: 0,
        ),
      );
    });
    return intent;
  }

  /// 待入库新增。
  Future<String> addPending({
    required String pn,
    double? qty,
    String spec = '',
    String voltage = '',
    String name = '',
    String lcsc = '',
    String note = '',
  }) async {
    final intent = newIntentId();
    final text = pn.trim();
    final suffix = spec.trim();
    final display = (suffix.isEmpty || text.endsWith('-$suffix'))
        ? text
        : '$text-$suffix';
    await db.transaction((txn) async {
      await txn.rawInsert(
        '''
        INSERT INTO pending_parts (pn,base_pn,spec,qty,rev,dirty,conflict)
        VALUES (?,?,?,?,'',1,0)
        ON CONFLICT(pn) DO UPDATE SET
          qty=excluded.qty, base_pn=excluded.base_pn, spec=excluded.spec,
          dirty=1, conflict=0
      ''',
        [display, text, suffix, qty],
      );
      await _applyLocalPartFields(txn, text, {
        if (name.isNotEmpty) 'name': name,
        if (lcsc.isNotEmpty) 'lcsc': lcsc,
      });
      await _enqueue(
        txn,
        OutboxEntry(
          intentId: intent,
          kind: 'pending_add',
          boxUid: '',
          target: display,
          row: null,
          col: null,
          payload: jsonEncode({
            'items': [
              {
                'pn': text,
                'qty': qty,
                'spec': suffix,
                'voltage': voltage,
                'name': name,
                'lcsc': lcsc,
                'note': note,
              },
            ],
            'intent_id': intent,
          }),
          base: '',
          createdAt: _now(),
          status: 'pending',
          lastError: '',
          errorDetail: '',
          tries: 0,
        ),
      );
    });
    return intent;
  }

  /// 待入库改数量 / 档案字段。
  Future<String> updatePending(
    String pn, {
    Object? qty = _unset,
    String? name,
  }) async {
    final intent = newIntentId();
    final set = <String, Object?>{};
    if (!identical(qty, _unset)) set['qty'] = qty;
    if (name != null) set['name'] = name;
    if (set.isEmpty) return intent;
    await db.transaction((txn) async {
      final rows = await txn.query(
        'pending_parts',
        where: 'pn = ?',
        whereArgs: [pn],
        limit: 1,
      );
      if (rows.isEmpty) throw StateError('待入库里没有这一项：$pn');
      final basePn = _str(rows.first['base_pn']);
      if (set.containsKey('qty')) {
        await txn.update(
          'pending_parts',
          {'qty': set['qty'], 'dirty': 1},
          where: 'pn = ?',
          whereArgs: [pn],
        );
      }
      if (name != null) {
        await _applyLocalPartFields(txn, basePn, {'name': name});
      }
      await _enqueue(
        txn,
        OutboxEntry(
          intentId: intent,
          kind: 'pending_patch',
          boxUid: '',
          target: pn,
          row: null,
          col: null,
          payload: jsonEncode({'set': set, 'intent_id': intent}),
          base: '',
          createdAt: _now(),
          status: 'pending',
          lastError: '',
          errorDetail: '',
          tries: 0,
        ),
      );
    });
    return intent;
  }

  /// 移出待入库。
  Future<String> removePending(String pn) async {
    final intent = newIntentId();
    await db.transaction((txn) async {
      await txn.delete('pending_parts', where: 'pn = ?', whereArgs: [pn]);
      await _enqueue(
        txn,
        OutboxEntry(
          intentId: intent,
          kind: 'pending_delete',
          boxUid: '',
          target: pn,
          row: null,
          col: null,
          payload: jsonEncode({'intent_id': intent}),
          base: '',
          createdAt: _now(),
          status: 'pending',
          lastError: '',
          errorDetail: '',
          tries: 0,
        ),
      );
    });
    return intent;
  }

  /// 入库结果一次写入（本地先落，回网再提交 `/api/stock-in/commit`）。
  Future<String> commitStockIn(List<Map<String, Object?>> rows) async {
    final intent = newIntentId();
    await db.transaction((txn) async {
      for (final row in rows) {
        final action = _str(row['action'], fallback: 'pending');
        if (action == 'pending') {
          final pn = _str(row['pn']).trim();
          final spec = _str(row['spec']);
          final display = spec.isEmpty || pn.endsWith('-$spec')
              ? pn
              : '$pn-$spec';
          await txn.rawInsert(
            '''
            INSERT INTO pending_parts (pn,base_pn,spec,qty,rev,dirty,conflict)
            VALUES (?,?,?,?,'',1,0)
            ON CONFLICT(pn) DO UPDATE SET
              qty=excluded.qty, dirty=1, conflict=0
          ''',
            [display, pn, spec, row['qty']],
          );
          continue;
        }
        final boxUid = _str(row['box_uid']);
        final rowIndex = _int(row['row']);
        final col = _int(row['col']);
        final boxRows = await txn.query(
          'boxes',
          columns: ['cols', 'blocks'],
          where: 'uid = ?',
          whereArgs: [boxUid],
          limit: 1,
        );
        if (boxRows.isEmpty) continue;
        final cols = _int(boxRows.first['cols']);
        final blocks = _int(boxRows.first['blocks'], fallback: 1);
        final currentRows = await txn.query(
          'slots',
          where: 'box_uid = ? AND row = ? AND col = ?',
          whereArgs: [boxUid, rowIndex, col],
          limit: 1,
        );
        final current = currentRows.isEmpty
            ? <String, Object?>{}
            : currentRows.first;
        await txn.rawInsert(
          '''
          INSERT INTO slots
            (box_uid,row,col,label,cell_number,pn,qty,unit,note,spec,voltage,
             base,rev,dirty,conflict)
          VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,1,0)
          ON CONFLICT(box_uid,row,col) DO UPDATE SET
            pn=excluded.pn, qty=excluded.qty, note=excluded.note,
            spec=excluded.spec, voltage=excluded.voltage, dirty=1, conflict=0
        ''',
          [
            boxUid,
            rowIndex,
            col,
            cellLabel(rowIndex, col, cols, blocks),
            rowIndex * cols + col + 1,
            _str(row['pn']),
            _double(row['qty']),
            _str(row['unit']),
            row.containsKey('note') ? _str(row['note']) : _str(current['note']),
            row.containsKey('spec') ? _str(row['spec']) : _str(current['spec']),
            row.containsKey('voltage')
                ? _str(row['voltage'])
                : _str(current['voltage']),
            _str(current['base']),
            _str(current['rev']),
          ],
        );
      }
      await _enqueue(
        txn,
        OutboxEntry(
          intentId: intent,
          kind: 'stock_in',
          boxUid: '',
          target: '',
          row: null,
          col: null,
          payload: jsonEncode({'rows': rows, 'intent_id': intent}),
          base: '',
          createdAt: _now(),
          status: 'pending',
          lastError: '',
          errorDetail: '',
          tries: 0,
        ),
      );
    });
    return intent;
  }

  Future<void> _applyLocalPartFields(
    Transaction txn,
    String pn,
    Map<String, Object?> set, {
    String currentName = '',
  }) async {
    if (pn.isEmpty) return;
    final fields = <String, Object?>{};
    final name = set['name'] ?? set['name_minor'];
    if (name != null) fields['name'] = _str(name);
    for (final key in const ['unit', 'lcsc', 'link']) {
      if (set.containsKey(key)) fields[key] = _str(set[key]);
    }
    if (fields.isEmpty) return;
    final rows = await txn.query(
      'parts',
      where: 'pn = ?',
      whereArgs: [pn],
      limit: 1,
    );
    if (rows.isEmpty) {
      await txn.insert('parts', {
        'pn': pn,
        'name': fields['name'] ?? currentName,
        'name_text': fields['name'] ?? currentName,
        'unit': fields['unit'] ?? '',
        'lcsc': fields['lcsc'] ?? '',
        'link': fields['link'] ?? '',
        'dirty': 1,
      }, conflictAlgorithm: ConflictAlgorithm.ignore);
      return;
    }
    final row = rows.first;
    final existingText = _str(row['name_text']);
    final values = <String, Object?>{
      'name': fields['name'] ?? _str(row['name']),
      'name_text':
          fields['name'] ??
          (existingText.isEmpty ? _str(row['name']) : existingText),
      'unit': fields['unit'] ?? _str(row['unit']),
      'lcsc': fields['lcsc'] ?? _str(row['lcsc']),
      'link': fields['link'] ?? _str(row['link']),
      'dirty': 1,
    };
    await txn.update('parts', values, where: 'pn = ?', whereArgs: [pn]);
  }

  Future<void> _enqueue(Transaction txn, OutboxEntry entry) async {
    await txn.insert('outbox', {
      'intent_id': entry.intentId,
      'kind': entry.kind,
      'box_uid': entry.boxUid,
      'target': entry.target,
      'row': entry.row,
      'col': entry.col,
      'payload': entry.payload,
      'base': entry.base,
      'created_at': entry.createdAt,
      'status': entry.status,
      'last_error': entry.lastError,
      'error_detail': entry.errorDetail,
      'tries': entry.tries,
    }, conflictAlgorithm: ConflictAlgorithm.ignore);
  }

  // ---------------- 发件箱 ----------------

  Future<List<OutboxEntry>> outbox({
    bool pendingOnly = true,
    int limit = 50,
  }) async {
    final rows = await db.query(
      'outbox',
      where: pendingOnly ? "status IN ('pending','sending','conflict')" : null,
      orderBy: 'created_at, rowid',
      limit: limit,
    );
    return rows.map(_outbox).toList();
  }

  Future<OutboxEntry?> outboxEntry(String intentId) async {
    final rows = await db.query(
      'outbox',
      where: 'intent_id = ?',
      whereArgs: [intentId],
      limit: 1,
    );
    return rows.isEmpty ? null : _outbox(rows.first);
  }

  OutboxEntry _outbox(Map<String, Object?> row) => OutboxEntry(
    intentId: _str(row['intent_id']),
    kind: _str(row['kind']),
    boxUid: _str(row['box_uid']),
    target: _str(row['target']),
    row: (row['row'] as num?)?.toInt(),
    col: (row['col'] as num?)?.toInt(),
    payload: _str(row['payload']),
    base: _str(row['base']),
    createdAt: _str(row['created_at']),
    status: _str(row['status']),
    lastError: _str(row['last_error']),
    errorDetail: _str(row['error_detail']),
    tries: _int(row['tries']),
  );

  Future<void> markOutbox(
    String intentId,
    String status, {
    String lastError = '',
    String errorDetail = '',
    bool bumpTries = false,
    String? payload,
  }) async {
    await db.rawUpdate(
      '''
      UPDATE outbox SET status=?, last_error=?, error_detail=?
        ${payload == null ? '' : ', payload=?'}
        ${bumpTries ? ', tries=tries+1' : ''}
      WHERE intent_id=?
    ''',
      [status, lastError, errorDetail, ?payload, intentId],
    );
  }

  Future<void> deleteOutbox(String intentId) =>
      db.delete('outbox', where: 'intent_id = ?', whereArgs: [intentId]);

  Future<bool> hasPendingForCell(
    String boxUid,
    int row,
    int col, {
    String? exceptIntent,
  }) async {
    final rows = await db.query(
      'outbox',
      where:
          "status IN ('pending','sending') AND box_uid = ? AND row = ? AND col = ?"
          "${exceptIntent == null ? '' : ' AND intent_id <> ?'}",
      whereArgs: [boxUid, row, col, ?exceptIntent],
      limit: 1,
    );
    return rows.isNotEmpty;
  }

  /// 待入库写接口成功后的单行（契约 §6.5 的 `item` / `items[]`）。
  Future<void> acceptPendingItem(
    Map<String, dynamic> item, {
    String replacePn = '',
    String cursor = '',
  }) async {
    final pn = _str(item['pn']);
    if (pn.isEmpty) return;
    await db.transaction((txn) async {
      if (replacePn.isNotEmpty && replacePn != pn) {
        await txn.delete(
          'pending_parts',
          where: 'pn = ?',
          whereArgs: [replacePn],
        );
      }
      await txn.rawInsert(
        '''
        INSERT INTO pending_parts (pn,base_pn,spec,qty,rev,dirty,conflict)
        VALUES (?,?,?,?,?,0,0)
        ON CONFLICT(pn) DO UPDATE SET
          base_pn=excluded.base_pn, spec=excluded.spec, qty=excluded.qty,
          rev=excluded.rev, dirty=0, conflict=0
      ''',
        [
          pn,
          _str(item['base_pn']),
          _str(item['spec']),
          _double(item['qty']),
          cursor,
        ],
      );
    });
  }

  Future<void> removePendingLocal(String pn) =>
      db.delete('pending_parts', where: 'pn = ?', whereArgs: [pn]);

  Future<void> markPendingConflict(String pn) => db.update(
    'pending_parts',
    {'conflict': 1},
    where: 'pn = ?',
    whereArgs: [pn],
  );

  /// `/api/stock-in/commit` 的结果：pending 行进待入库，slot 行落格位。
  Future<void> applyStockInResult(
    Map<String, dynamic> result, {
    String cursor = '',
  }) async {
    if (_str(result['action']) == 'pending') {
      await acceptPendingItem(result, cursor: cursor);
      return;
    }
    final boxUid = _str(result['box_uid']);
    if (boxUid.isEmpty) return;
    final row = _int(result['row']);
    final col = _int(result['col']);
    final cell = result['cell'];
    if (cell is! Map) return;
    final boxRows = await db.query(
      'boxes',
      columns: ['cols', 'blocks'],
      where: 'uid = ?',
      whereArgs: [boxUid],
      limit: 1,
    );
    if (boxRows.isEmpty) return;
    final cols = _int(boxRows.first['cols']);
    final blocks = _int(boxRows.first['blocks'], fallback: 1);
    await db.rawInsert(
      '''
      INSERT INTO slots
        (box_uid,row,col,label,cell_number,pn,qty,unit,note,spec,voltage,
         base,rev,dirty,conflict)
      VALUES (?,?,?,?,?,?,?,?,?,?,?,'',?,0,0)
      ON CONFLICT(box_uid,row,col) DO UPDATE SET
        pn=excluded.pn, qty=excluded.qty, note=excluded.note,
        spec=excluded.spec, voltage=excluded.voltage,
        rev=excluded.rev, dirty=0, conflict=0
    ''',
      [
        boxUid,
        row,
        col,
        cellLabel(row, col, cols, blocks),
        row * cols + col + 1,
        _str(cell['pn']),
        _double(cell['qty']),
        _str(cell['unit']),
        _str(cell['note']),
        _str(cell['spec']),
        _str(cell['voltage']),
        cursor,
      ],
    );
  }

  Future<List<OutboxEntry>> conflictsForCell(
    String boxUid,
    int row,
    int col,
  ) async {
    final rows = await db.query(
      'outbox',
      where: "status = 'conflict' AND box_uid = ? AND row = ? AND col = ?",
      whereArgs: [boxUid, row, col],
      orderBy: 'created_at DESC',
    );
    return rows.map(_outbox).toList();
  }

  // ---------------- 服务端 → 本地 ----------------

  /// 全量快照：清掉干净的行，再整份灌入；`dirty=1` 的本地修改保留。
  Future<void> applySnapshot(Map<String, dynamic> json) async {
    final cursor = _str(json['cursor']);
    final boxes = _list(json['boxes']);
    final cells = _list(json['cells']);
    final parts = _list(json['parts']);
    final pending = _list(json['pending']);
    final bom = _list(json['bom']);

    await db.transaction((txn) async {
      await txn.delete('slots', where: 'dirty = 0');
      await txn.delete('boxes', where: 'dirty = 0');
      await txn.delete('parts', where: 'dirty = 0');
      await txn.delete('pending_parts', where: 'dirty = 0');
      await txn.delete('bom', where: 'dirty = 0');

      final dims = <String, (int, int)>{};
      for (final item in boxes) {
        if (_bool(item['deleted'])) continue;
        final uid = _str(item['uid']);
        final cols = _int(item['cols']);
        final blocks = _int(item['blocks'], fallback: 1);
        dims[uid] = (cols, blocks);
        await _upsertBox(txn, item, rev: _str(item['box_rev']));
      }
      for (final item in cells) {
        if (_bool(item['deleted'])) continue;
        final uid = _str(item['box_uid']);
        final cell = item['cell'];
        if (cell is! Map) continue;
        final row = _int(item['row']);
        final col = _int(item['col']);
        final dim = dims[uid] ?? (0, 1);
        await _upsertCell(
          txn,
          uid: uid,
          row: row,
          col: col,
          cell: Map<String, dynamic>.from(cell),
          label: cellLabel(row, col, dim.$1, dim.$2),
          cellNumber: row * dim.$1 + col + 1,
          rev: cursor,
        );
      }
      for (final item in parts) {
        if (_bool(item['deleted'])) continue;
        await _upsertPart(txn, item, rev: cursor);
      }
      for (final item in pending) {
        if (_bool(item['deleted'])) continue;
        await _upsertPending(txn, item, rev: cursor);
      }
      for (final item in bom) {
        if (_bool(item['deleted'])) continue;
        await _upsertBom(txn, item, rev: cursor);
      }

      // 盒子已经不在快照里的：清掉它名下的格位（避免幽灵格位）。
      await txn.rawDelete(
        'DELETE FROM slots WHERE box_uid NOT IN (SELECT uid FROM boxes)',
      );
      await _setMeta(txn, 'synced_cursor', cursor);
      await _setMeta(txn, 'initial_synced', '1');
      await _setMeta(txn, 'last_sync_at', _now());
      await _setMeta(txn, 'db_uuid', _str(json['db_uuid']));
      await _setMeta(txn, 'server_device_id', _str(json['device']));
      await _setMeta(txn, 'api', _str(json['api']));
      await _setMeta(txn, 'schema', _str(json['schema']));
    });
  }

  /// 增量：服务端已经折叠好的状态，客户端只做 upsert / delete（契约 §4.7）。
  Future<({String cursor, bool hasMore, bool resetRequired})> applyChanges(
    Map<String, dynamic> json,
  ) async {
    final cursor = _str(json['cursor']);
    final reset = _bool(json['reset_required']);
    final hasMore = _bool(json['has_more']);
    if (reset) {
      return (cursor: cursor, hasMore: false, resetRequired: true);
    }
    final boxes = _list(json['boxes']);
    final cells = _list(json['cells']);
    final parts = _list(json['parts']);
    final pending = _list(json['pending']);
    final bom = _list(json['bom']);

    await db.transaction((txn) async {
      for (final item in boxes) {
        final uid = _str(item['uid']);
        if (_bool(item['deleted'])) {
          await txn.delete('slots', where: 'box_uid = ?', whereArgs: [uid]);
          await txn.delete('boxes', where: 'uid = ?', whereArgs: [uid]);
          continue;
        }
        await _upsertBox(txn, item, rev: _str(item['box_rev']));
        // 盒子行列变了的话，格位编号要跟着变。
        final cols = _int(item['cols']);
        final blocks = _int(item['blocks'], fallback: 1);
        final rows = await txn.query(
          'slots',
          columns: ['row', 'col'],
          where: 'box_uid = ?',
          whereArgs: [uid],
        );
        for (final row in rows) {
          final r = _int(row['row']);
          final c = _int(row['col']);
          await txn.update(
            'slots',
            {
              'label': cellLabel(r, c, cols, blocks),
              'cell_number': r * cols + c + 1,
            },
            where: 'box_uid = ? AND row = ? AND col = ?',
            whereArgs: [uid, r, c],
          );
        }
      }
      for (final item in cells) {
        final uid = _str(item['box_uid']);
        final row = _int(item['row']);
        final col = _int(item['col']);
        if (_bool(item['deleted'])) {
          final dirty = await txn.query(
            'slots',
            columns: ['dirty'],
            where: 'box_uid = ? AND row = ? AND col = ?',
            whereArgs: [uid, row, col],
            limit: 1,
          );
          if (dirty.isNotEmpty && _int(dirty.first['dirty']) == 1) {
            await txn.update(
              'slots',
              {'conflict': 1},
              where: 'box_uid = ? AND row = ? AND col = ?',
              whereArgs: [uid, row, col],
            );
          } else {
            await txn.delete(
              'slots',
              where: 'box_uid = ? AND row = ? AND col = ?',
              whereArgs: [uid, row, col],
            );
          }
          continue;
        }
        final cell = item['cell'];
        if (cell is! Map) continue;
        final boxRows = await txn.query(
          'boxes',
          columns: ['cols', 'blocks'],
          where: 'uid = ?',
          whereArgs: [uid],
          limit: 1,
        );
        if (boxRows.isEmpty) continue;
        final cols = _int(boxRows.first['cols']);
        final blocks = _int(boxRows.first['blocks'], fallback: 1);
        await _upsertCell(
          txn,
          uid: uid,
          row: row,
          col: col,
          cell: Map<String, dynamic>.from(cell),
          label: cellLabel(row, col, cols, blocks),
          cellNumber: row * cols + col + 1,
          rev: cursor,
        );
      }
      for (final item in parts) {
        if (_bool(item['deleted'])) {
          await txn.delete(
            'parts',
            where: 'pn = ?',
            whereArgs: [_str(item['pn'])],
          );
        } else {
          await _upsertPart(txn, item, rev: cursor);
        }
      }
      for (final item in pending) {
        if (_bool(item['deleted'])) {
          await txn.delete(
            'pending_parts',
            where: 'pn = ?',
            whereArgs: [_str(item['pn'])],
          );
        } else {
          await _upsertPending(txn, item, rev: cursor);
        }
      }
      for (final item in bom) {
        if (_bool(item['deleted'])) {
          await txn.delete(
            'bom',
            where: 'parent = ? AND child = ?',
            whereArgs: [_str(item['parent']), _str(item['child'])],
          );
        } else {
          await _upsertBom(txn, item, rev: cursor);
        }
      }
      await _setMeta(txn, 'synced_cursor', cursor);
    });
    return (cursor: cursor, hasMore: hasMore, resetRequired: false);
  }

  Future<void> _upsertBox(
    Transaction txn,
    Map<String, dynamic> item, {
    required String rev,
  }) async {
    final uid = _str(item['uid']);
    if (uid.isEmpty) return;
    await txn.rawInsert(
      '''
      INSERT INTO boxes
        (uid,name,rows,cols,blocks,storage_type,block_width,cell_w,cell_h,note,rect,quad,
         has_photo,box_rev,rev,dirty,deleted)
      VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,0)
      ON CONFLICT(uid) DO UPDATE SET
        name=excluded.name, rows=excluded.rows, cols=excluded.cols,
        blocks=excluded.blocks, storage_type=excluded.storage_type,
        block_width=excluded.block_width,
        cell_w=excluded.cell_w, cell_h=excluded.cell_h, note=excluded.note,
        rect=excluded.rect, quad=excluded.quad, has_photo=excluded.has_photo,
        box_rev=excluded.box_rev, rev=excluded.rev, deleted=0
      WHERE boxes.dirty = 0
    ''',
      [
        uid,
        _str(item['name']),
        _int(item['rows']),
        _int(item['cols']),
        _int(item['blocks'], fallback: 1),
        _str(item['storage_type'], fallback: '散料'),
        _int(item['block_width']),
        _double(item['cell_w']) ?? 25,
        _double(item['cell_h']) ?? 22,
        _str(item['note']),
        jsonEncode(item['rect'] ?? [0, 0, 1, 1]),
        item['quad'] == null ? '' : jsonEncode(item['quad']),
        _bool(item['has_photo']) ? 1 : 0,
        rev,
        rev,
      ],
    );
  }

  Future<void> _upsertCell(
    Transaction txn, {
    required String uid,
    required int row,
    required int col,
    required Map<String, dynamic> cell,
    required String label,
    required int cellNumber,
    required String rev,
  }) async {
    final pn = _str(cell['pn']).trim();
    if (pn.isEmpty) {
      await txn.delete(
        'slots',
        where: 'box_uid = ? AND row = ? AND col = ?',
        whereArgs: [uid, row, col],
      );
      return;
    }
    // 本地 dirty 的行先保留（先推后拉；拉的时候不能把本地未提交的改动盖掉）。
    await txn.rawInsert(
      '''
      INSERT INTO slots
        (box_uid,row,col,label,cell_number,pn,qty,unit,note,spec,voltage,
         base,rev,dirty,conflict)
      VALUES (?,?,?,?,?,?,?,?,?,?,?,'',?,0,0)
      ON CONFLICT(box_uid,row,col) DO UPDATE SET
        label=excluded.label, cell_number=excluded.cell_number,
        pn=excluded.pn, qty=excluded.qty, note=excluded.note,
        spec=excluded.spec, voltage=excluded.voltage,
        rev=excluded.rev, dirty=0, conflict=0
      WHERE slots.dirty = 0
    ''',
      [
        uid,
        row,
        col,
        label,
        cellNumber,
        pn,
        _double(cell['qty']),
        _str(cell['unit']),
        _str(cell['note']),
        _str(cell['spec']),
        _str(cell['voltage']),
        rev,
      ],
    );
  }

  Future<void> _upsertPart(
    Transaction txn,
    Map<String, dynamic> item, {
    required String rev,
  }) async {
    final pn = _str(item['pn']);
    if (pn.isEmpty) return;
    final name = _str(item['name']);
    final nameText = _str(item['name_text']);
    await txn.rawInsert(
      '''
      INSERT INTO parts
        (pn,name,name_text,spec,voltage,unit,note,lcsc,dielectric,tolerance,
         link,rev,dirty,conflict)
      VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0,0)
      ON CONFLICT(pn) DO UPDATE SET
        name=excluded.name, name_text=excluded.name_text, spec=excluded.spec,
        voltage=excluded.voltage, unit=excluded.unit, note=excluded.note,
        lcsc=excluded.lcsc, dielectric=excluded.dielectric,
        tolerance=excluded.tolerance, link=excluded.link,
        rev=excluded.rev, dirty=0, conflict=0
      WHERE parts.dirty = 0
    ''',
      [
        pn,
        name,
        nameText.isEmpty ? name : nameText,
        _str(item['spec']),
        _str(item['voltage']),
        _str(item['unit']),
        _str(item['note']),
        _str(item['lcsc']),
        _str(item['dielectric']),
        _str(item['tolerance']),
        _str(item['link']),
        rev,
      ],
    );
  }

  Future<void> _upsertPending(
    Transaction txn,
    Map<String, dynamic> item, {
    required String rev,
  }) async {
    final pn = _str(item['pn']);
    if (pn.isEmpty) return;
    await txn.rawInsert(
      '''
      INSERT INTO pending_parts (pn,base_pn,spec,qty,rev,dirty,conflict)
      VALUES (?,?,?,?,?,0,0)
      ON CONFLICT(pn) DO UPDATE SET
        base_pn=excluded.base_pn, spec=excluded.spec, qty=excluded.qty,
        rev=excluded.rev, dirty=0, conflict=0
      WHERE pending_parts.dirty = 0
    ''',
      [
        pn,
        _str(item['base_pn']),
        _str(item['spec']),
        _double(item['qty']),
        rev,
      ],
    );
  }

  Future<void> _upsertBom(
    Transaction txn,
    Map<String, dynamic> item, {
    required String rev,
  }) async {
    final parent = _str(item['parent']);
    final child = _str(item['child']);
    if (parent.isEmpty || child.isEmpty) return;
    await txn.rawInsert(
      '''
      INSERT INTO bom (parent,child,qty,rev,dirty)
      VALUES (?,?,?,?,0)
      ON CONFLICT(parent,child) DO UPDATE SET
        qty=excluded.qty, rev=excluded.rev
      WHERE bom.dirty = 0
    ''',
      [parent, child, _double(item['qty']) ?? 0, rev],
    );
  }

  Future<void> _setMeta(Transaction txn, String key, String value) =>
      txn.insert('meta', {
        'k': key,
        'v': value,
      }, conflictAlgorithm: ConflictAlgorithm.replace);

  // ---------------- 写入响应 / 冲突 ----------------

  /// 写接口成功后的 `cell` + `base.hlc`：更新本地行并清 dirty。
  Future<void> applyWriteResponse({
    required String boxUid,
    required int row,
    required int col,
    required Map<String, dynamic> response,
    required bool keepDirtyIfPending,
  }) async {
    final cursor = _str(response['cursor']);
    final cell = response['cell'];
    final base = response['base'];
    final hlc = base is Map ? base['hlc'] : null;
    final part = response['part'];
    final rev = _str(response['box_rev']);
    await db.transaction((txn) async {
      if (cell is Map) {
        // 还有同格的后一条待同步修改：不要把它的本地值盖成这一条的旧响应，
        // 只更新 base/rev。
        if (keepDirtyIfPending) {
          await txn.update(
            'slots',
            {
              if (hlc is Map) 'base': jsonEncode(hlc),
              'rev': cursor,
              'dirty': 1,
            },
            where: 'box_uid = ? AND row = ? AND col = ?',
            whereArgs: [boxUid, row, col],
          );
        } else {
          final boxRows = await txn.query(
            'boxes',
            columns: ['cols', 'blocks'],
            where: 'uid = ?',
            whereArgs: [boxUid],
            limit: 1,
          );
          final cols = boxRows.isEmpty ? 0 : _int(boxRows.first['cols']);
          final blocks = boxRows.isEmpty
              ? 1
              : _int(boxRows.first['blocks'], fallback: 1);
          await txn.rawInsert(
            '''
            INSERT INTO slots
              (box_uid,row,col,label,cell_number,pn,qty,unit,note,spec,voltage,
               base,rev,dirty,conflict)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,0,0)
            ON CONFLICT(box_uid,row,col) DO UPDATE SET
              pn=excluded.pn, qty=excluded.qty, note=excluded.note,
              spec=excluded.spec, voltage=excluded.voltage,
              ${hlc is Map ? 'base=excluded.base,' : ''}
              rev=excluded.rev, dirty=0, conflict=0
          ''',
            [
              boxUid,
              row,
              col,
              cellLabel(row, col, cols, blocks),
              row * cols + col + 1,
              _str(cell['pn']),
              _double(cell['qty']),
              _str(cell['unit']),
              _str(cell['note']),
              _str(cell['spec']),
              _str(cell['voltage']),
              hlc is Map ? jsonEncode(hlc) : '',
              cursor,
            ],
          );
        }
      } else {
        if (keepDirtyIfPending) {
          await txn.update(
            'slots',
            {
              if (hlc is Map) 'base': jsonEncode(hlc),
              'rev': cursor,
              'dirty': 1,
            },
            where: 'box_uid = ? AND row = ? AND col = ?',
            whereArgs: [boxUid, row, col],
          );
        } else {
          await txn.update(
            'slots',
            {
              'pn': '',
              'qty': null,
              'note': '',
              'spec': '',
              'voltage': '',
              if (hlc is Map) 'base': jsonEncode(hlc),
              'rev': cursor,
              'dirty': 0,
              'conflict': 0,
            },
            where: 'box_uid = ? AND row = ? AND col = ?',
            whereArgs: [boxUid, row, col],
          );
        }
      }
      if (part is Map) {
        final partMap = Map<String, dynamic>.from(part);
        await txn.update(
          'parts',
          {'dirty': 0, 'conflict': 0},
          where: 'pn = ?',
          whereArgs: [_str(partMap['pn'])],
        );
        await _upsertPart(txn, partMap, rev: cursor);
      }
      if (rev.isNotEmpty) {
        await txn.update(
          'boxes',
          {'box_rev': rev, 'rev': rev},
          where: 'uid = ?',
          whereArgs: [boxUid],
        );
      }
    });
  }

  /// 把服务端格位详情里的 `base.hlc` 缓存下来（离线编辑要靠它当写前置）。
  Future<void> cacheSlotBase(
    String boxUid,
    int row,
    int col,
    Map<String, String?> baseHlc, {
    Map<String, dynamic>? cell,
    Map<String, dynamic>? part,
    String? boxRev,
  }) async {
    await db.transaction((txn) async {
      final boxRows = await txn.query(
        'boxes',
        columns: ['cols', 'blocks'],
        where: 'uid = ?',
        whereArgs: [boxUid],
        limit: 1,
      );
      final cols = boxRows.isEmpty ? 0 : _int(boxRows.first['cols']);
      final blocks = boxRows.isEmpty
          ? 1
          : _int(boxRows.first['blocks'], fallback: 1);
      await txn.rawInsert(
        '''
        INSERT INTO slots
          (box_uid,row,col,label,cell_number,pn,qty,unit,note,spec,voltage,
           base,rev,dirty,conflict)
        VALUES (?,?,?,?,?,'',NULL,'','','','',?,'',0,0)
        ON CONFLICT(box_uid,row,col) DO UPDATE SET base=excluded.base
      ''',
        [
          boxUid,
          row,
          col,
          cellLabel(row, col, cols, blocks),
          row * cols + col + 1,
          jsonEncode(baseHlc),
        ],
      );
      if (cell != null) {
        final pn = _str(cell['pn']).trim();
        if (pn.isEmpty) {
          await txn.update(
            'slots',
            {'pn': '', 'qty': null, 'note': '', 'spec': '', 'voltage': ''},
            where: 'box_uid = ? AND row = ? AND col = ?',
            whereArgs: [boxUid, row, col],
          );
        } else {
          await txn.update(
            'slots',
            {
              'pn': pn,
              'qty': _double(cell['qty']),
              'note': _str(cell['note']),
              'spec': _str(cell['spec']),
              'voltage': _str(cell['voltage']),
            },
            where: 'box_uid = ? AND row = ? AND col = ?',
            whereArgs: [boxUid, row, col],
          );
        }
      }
      if (part != null) {
        await _upsertPart(txn, part, rev: '');
      }
      if (boxRev != null && boxRev.isNotEmpty) {
        await txn.update(
          'boxes',
          {'box_rev': boxRev},
          where: 'uid = ?',
          whereArgs: [boxUid],
        );
      }
    });
  }

  /// 服务端说这一格冲突了：本地保留「我的值」，只把冲突标出来。
  Future<void> markCellConflict(String boxUid, int row, int col) => db.update(
    'slots',
    {'conflict': 1},
    where: 'box_uid = ? AND row = ? AND col = ?',
    whereArgs: [boxUid, row, col],
  );

  Future<void> clearCellConflict(String boxUid, int row, int col) => db.update(
    'slots',
    {'conflict': 0, 'dirty': 0},
    where: 'box_uid = ? AND row = ? AND col = ?',
    whereArgs: [boxUid, row, col],
  );

  /// 「用对方的」：把 409 里的 `detail.current` 覆盖到本地，清 dirty/conflict。
  Future<void> applyServerCell({
    required String boxUid,
    required int row,
    required int col,
    required Map<String, dynamic>? cell,
    Map<String, dynamic>? baseHlc,
  }) async {
    await db.transaction((txn) async {
      if (cell == null) {
        await txn.update(
          'slots',
          {
            'pn': '',
            'qty': null,
            'note': '',
            'spec': '',
            'voltage': '',
            'dirty': 0,
            'conflict': 0,
          },
          where: 'box_uid = ? AND row = ? AND col = ?',
          whereArgs: [boxUid, row, col],
        );
        return;
      }
      await txn.update(
        'slots',
        {
          'pn': _str(cell['pn']),
          'qty': _double(cell['qty']),
          'note': _str(cell['note']),
          'spec': _str(cell['spec']),
          'voltage': _str(cell['voltage']),
          if (baseHlc != null) 'base': jsonEncode(baseHlc),
          'dirty': 0,
          'conflict': 0,
        },
        where: 'box_uid = ? AND row = ? AND col = ?',
        whereArgs: [boxUid, row, col],
      );
    });
  }

  /// 冲突解决后插入一条新的发件动作（新的 `intent_id`，契约 §6.3）。
  Future<String> enqueueConflictRetry(
    OutboxEntry old,
    Map<String, dynamic> payload,
  ) async {
    final intent = newIntentId();
    final body = Map<String, dynamic>.from(payload)..['intent_id'] = intent;
    await db.transaction((txn) async {
      await txn.update(
        'outbox',
        {'status': 'superseded'},
        where: 'intent_id = ?',
        whereArgs: [old.intentId],
      );
      await _enqueue(
        txn,
        OutboxEntry(
          intentId: intent,
          kind: old.kind,
          boxUid: old.boxUid,
          target: old.target,
          row: old.row,
          col: old.col,
          payload: jsonEncode(body),
          base: old.base,
          createdAt: _now(),
          status: 'pending',
          lastError: '',
          errorDetail: '',
          tries: 0,
        ),
      );
      await txn.update(
        'slots',
        {'conflict': 0, 'dirty': 1},
        where: 'box_uid = ? AND row = ? AND col = ?',
        whereArgs: [old.boxUid, old.row, old.col],
      );
    });
    return intent;
  }

  // ---------------- 小工具 ----------------

  static String newIntentId() {
    final random = Random.secure();
    final hex = List<String>.generate(
      12,
      (_) => random.nextInt(256).toRadixString(16).padLeft(2, '0'),
    ).join();
    return 'm${DateTime.now().millisecondsSinceEpoch.toRadixString(36)}-$hex';
  }

  static String _now() => DateTime.now().toUtc().toIso8601String();

  static Map<String, String?> _decodeBase(String text) {
    if (text.isEmpty) return {};
    try {
      final decoded = jsonDecode(text);
      if (decoded is! Map) return {};
      return decoded.map(
        (key, value) => MapEntry(key.toString(), value?.toString()),
      );
    } catch (_) {
      return {};
    }
  }

  static List<Map<String, dynamic>> _list(Object? value) => value is List
      ? value
            .whereType<Map>()
            .map((item) => Map<String, dynamic>.from(item))
            .toList()
      : const [];

  static String _str(Object? value, {String fallback = ''}) {
    if (value == null) return fallback;
    final text = value.toString();
    return text.isEmpty ? fallback : text;
  }

  static int _int(Object? value, {int fallback = 0}) {
    if (value is num) return value.toInt();
    return int.tryParse(value?.toString() ?? '') ?? fallback;
  }

  static double? _double(Object? value) {
    if (value == null) return null;
    if (value is num) return value.toDouble();
    final text = value.toString();
    if (text.isEmpty) return null;
    return double.tryParse(text);
  }

  static bool _bool(Object? value) => value == true || value == 1;

  /// 待入库排序：按料号自然序（`10K` 在 `2K` 前）。
  static int _natural(String a, String b) {
    int rank(String text) {
      final match = RegExp(r'^(\d+(?:\.\d+)?)').firstMatch(text);
      if (match == null) return 1 << 30;
      return ((double.tryParse(match.group(1)!) ?? 0) * 1000).round();
    }

    final ra = rank(a);
    final rb = rank(b);
    if (ra != rb) return ra.compareTo(rb);
    return a.toLowerCase().compareTo(b.toLowerCase());
  }
}

/// `saveSlot` / `updatePending` 的「这个参数没给」哨兵。
const Object _unset = Object();
