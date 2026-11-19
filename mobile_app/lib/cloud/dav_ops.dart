import 'dart:convert';
import 'dart:math';
import 'dart:typed_data';

import 'package:sqflite/sqflite.dart';

import '../models.dart';

/// 线格式里的字段集合（与桌面端 `stockloc/ops.py` 一致）。
const Set<String> kDavBoxFields = {
  'name',
  'rows',
  'cols',
  'blocks',
  'cell_w',
  'cell_h',
  'photo',
  'rect',
  'note',
  'quad',
};
const Set<String> kDavSlotFields = {'pn', 'qty', 'note', 'spec', 'voltage'};
const Set<String> kDavPartFields = {
  'name',
  'spec',
  'unit',
  'voltage',
  'note',
  'lcsc',
  'dielectric',
  'tolerance',
  'link',
};
const Set<String> kDavKinds = {'set', 'delta', 'del', 'create', 'adopt', 'baseline'};

/// 板子库 / 焊接进度：两边都只用「整份快照一条 op」，所以字段只有 `record`
/// （板子档案放在 `new` 里整份给，字段恒为空）。见桌面端 `ops.BOARD_FIELDS`。
const Set<String> kDavBoardFields = {''};
const Set<String> kDavWeldFields = {'record'};

/// 本机认识的 op 线格式版本（桌面端 `ops.OP_SCHEMA_VERSION`）。
/// 2 = 多了 `boards`（板子库）与 `weld`（焊接进度）两张表。
const int kDavSchemaVersion = 2;

/// 与桌面端 `SEGMENT_MAX_OPS` 一致：一段最多 500 条，读端按这个范围校验 seq。
const int kDavSegmentMaxOps = 500;
const int kDavSegmentMaxBytes = 256 * 1024;

/// 字段不存在（与 `null`、`''` 严格区分），对应桌面端的 `MISSING`。
class _Missing {
  const _Missing();
}

const Object _missing = _Missing();

Object? _valueOrMissing(Object? value) =>
    identical(value, _missing) ? null : value;

Object _decode(String text) {
  if (text.isEmpty) return _missing;
  try {
    return jsonDecode(text);
  } catch (_) {
    return _missing;
  }
}

String _encode(Object? value) =>
    identical(value, _missing) ? '' : jsonEncode(value);

String _str(Object? value) => value == null ? '' : value.toString();

int _int(Object? value, [int fallback = 0]) {
  if (value is num) return value.toInt();
  return int.tryParse(_str(value)) ?? fallback;
}

double? _double(Object? value) {
  if (value is num) return value.toDouble();
  return double.tryParse(_str(value));
}

String utcStamp([DateTime? at]) {
  final time = (at ?? DateTime.now()).toUtc();
  String two(int value) => value.toString().padLeft(2, '0');
  return '${time.year.toString().padLeft(4, '0')}-'
      '${two(time.month)}-${two(time.day)}T'
      '${two(time.hour)}:${two(time.minute)}:${two(time.second)}Z';
}

String newDeviceId() {
  final random = Random.secure();
  final buffer = StringBuffer();
  for (var index = 0; index < 12; index++) {
    buffer.write(random.nextInt(16).toRadixString(16));
  }
  return buffer.toString();
}

/// 本机在坚果云同步里的设备标识 / 序号 / HLC。
class _Draft {
  _Draft({
    required this.tbl,
    required this.key,
    this.field = '',
    this.kind = 'set',
    this.newValue = _missing,
    this.action = '',
  });

  final String tbl;
  final Map<String, Object?> key;
  final String field;
  final String kind;
  final Object? newValue;
  final String action;
}

/// 发件箱 → 线格式 op，以及远端 op → 本地库的重放。
///
/// 线格式与桌面端完全一致（`stockloc/dav/transport.py`）：
/// 每台设备只写自己的段文件，op 一旦发布不可变；`dav_ops` 里保留所有 op
/// （含已发布的），这样 qty 的折叠求值、重发、读回都成立。
class DavOps {
  DavOps(this.db);

  final Database db;

  // ---------------- 设备标识 ----------------

  Future<String> ensureDeviceId() async {
    final existing = await meta('dav_device');
    if (existing != null && RegExp(r'^[0-9a-f]{12}$').hasMatch(existing)) {
      return existing;
    }
    final device = newDeviceId();
    await db.insert(
      'meta',
      {'k': 'dav_device', 'v': device},
      conflictAlgorithm: ConflictAlgorithm.replace,
    );
    return device;
  }

  Future<String?> meta(String key) async {
    final rows =
        await db.query('meta', columns: ['v'], where: 'k = ?', whereArgs: [key]);
    return rows.isEmpty ? null : _str(rows.first['v']);
  }

  Future<void> setMeta(Transaction txn, String key, Object value) =>
      txn.insert(
        'meta',
        {'k': key, 'v': '$value'},
        conflictAlgorithm: ConflictAlgorithm.replace,
      );

  // ---------------- 发件箱 → op ----------------

  /// 把还没转成 op 的发件箱条目写进 `dav_ops`（待发布），返回新 op 数。
  ///
  /// 同一条发件箱最多转换一次：发布失败后重试的是同一批 op，段文件内容不变。
  Future<int> collectOutbox() async {
    final device = await ensureDeviceId();
    var created = 0;
    await db.transaction((txn) async {
      final entries = await txn.query(
        'outbox',
        where: "status IN ('pending','sending')",
        orderBy: 'created_at, rowid',
      );
      if (entries.isEmpty) return;
      final existing = await txn.query('dav_ops', columns: ['intent_id']);
      final seen = {
        for (final row in existing) _str(row['intent_id']),
      };
      var seq = int.tryParse(
            (await txn.query(
                      'meta',
                      columns: ['v'],
                      where: 'k = ?',
                      whereArgs: ['dav_seq'],
                    ))
                    .firstOrNull?['v']
                    ?.toString() ??
                '',
          ) ??
          0;
      if (seq == 0) {
        final maxRow = (await txn.rawQuery(
          'SELECT MAX(seq) AS m FROM dav_ops',
        ))
            .firstOrNull;
        seq = _int(maxRow?['m']);
      }
      var hlcMs = int.tryParse(
            (await txn.query(
                      'meta',
                      columns: ['v'],
                      where: 'k = ?',
                      whereArgs: ['dav_hlc_ms'],
                    ))
                    .firstOrNull?['v']
                    ?.toString() ??
                '',
          ) ??
          0;
      var counter = int.tryParse(
            (await txn.query(
                      'meta',
                      columns: ['v'],
                      where: 'k = ?',
                      whereArgs: ['dav_hlc_counter'],
                    ))
                    .firstOrNull?['v']
                    ?.toString() ??
                '',
          ) ??
          0;
      for (final row in entries) {
        final intent = _str(row['intent_id']);
        if (intent.isEmpty || seen.contains(intent)) continue;
        final drafts = await _draftsFor(txn, row);
        if (drafts.isEmpty) {
          await txn.update(
            'outbox',
            {
              'status': 'rejected',
              'last_error': '这条改动无法转成同步记录，已跳过。',
              'tries': _int(row['tries']) + 1,
            },
            where: 'intent_id = ?',
            whereArgs: [intent],
          );
          continue;
        }
        var now = DateTime.now().millisecondsSinceEpoch;
        for (final draft in drafts) {
          if (now <= hlcMs) {
            counter += 1;
            now = hlcMs;
          } else {
            counter = 0;
          }
          hlcMs = now;
          seq += 1;
          final hlc =
              '${now.toString().padLeft(13, '0')}-'
              '${counter.toString().padLeft(4, '0')}-$device';
          final opId = '$device-${seq.toString().padLeft(8, '0')}';
          await txn.insert(
            'dav_ops',
            {
              'op_id': opId,
              'device': device,
              'seq': seq,
              'hlc': hlc,
              'ts_utc': utcStamp(),
              'batch': '',
              'action': draft.action,
              'tbl': draft.tbl,
              'key_json': jsonEncode(draft.key),
              'field': draft.field,
              'kind': draft.kind,
              'old_json': '',
              'new_json': _encode(draft.newValue),
              'delta': null,
              'schema_v': kDavSchemaVersion,
              'published': 0,
              'intent_id': intent,
            },
            conflictAlgorithm: ConflictAlgorithm.ignore,
          );
          created++;
        }
        await txn.update(
          'outbox',
          {'status': 'sending', 'last_error': '', 'tries': _int(row['tries'])},
          where: 'intent_id = ?',
          whereArgs: [intent],
        );
      }
      await setMeta(txn, 'dav_seq', seq);
      await setMeta(txn, 'dav_hlc_ms', hlcMs);
      await setMeta(txn, 'dav_hlc_counter', counter);
    });
    return created;
  }

  Future<List<_Draft>> _draftsFor(
    Transaction txn,
    Map<String, Object?> row,
  ) async {
    final kind = _str(row['kind']);
    final boxUid = _str(row['box_uid']);
    final rowIndex = row['row'] == null ? null : _int(row['row']);
    final col = row['col'] == null ? null : _int(row['col']);
    Map<String, dynamic> payload() {
      try {
        return Map<String, dynamic>.from(
          jsonDecode(_str(row['payload'])) as Map,
        );
      } catch (_) {
        return const {};
      }
    }

    final body = payload();
    final drafts = <_Draft>[];
    switch (kind) {
      case 'cell_patch':
        if (boxUid.isEmpty || rowIndex == null || col == null) return drafts;
        final set = body['set'];
        if (set is Map) {
          final values = Map<String, dynamic>.from(set);
          for (final field in kDavSlotFields) {
            if (!values.containsKey(field)) continue;
            drafts.add(_Draft(
              tbl: 'slots',
              key: {'box': boxUid, 'row': rowIndex, 'col': col},
              field: field,
              kind: 'set',
              newValue: values[field],
              action: _str(body['action']),
            ));
          }
          final pn = _str(values['pn']).trim();
          final name = values['name'];
          if (pn.isNotEmpty && name != null) {
            drafts.add(_Draft(
              tbl: 'parts',
              key: {'pn': pn},
              field: 'name',
              kind: 'set',
              newValue: name,
              action: _str(body['action']),
            ));
          }
        }
        break;
      case 'cell_delete':
        if (boxUid.isEmpty || rowIndex == null || col == null) return drafts;
        drafts.add(_Draft(
          tbl: 'slots',
          key: {'box': boxUid, 'row': rowIndex, 'col': col},
          kind: 'del',
          action: _str(body['action']),
        ));
        break;
      case 'pending_add':
        final items = body['items'];
        if (items is! List) return drafts;
        for (final item in items.whereType<Map>()) {
          final basePn = _str(item['pn']).trim();
          final spec = _str(item['spec']).trim();
          final display = (spec.isEmpty || basePn.endsWith('-$spec'))
              ? basePn
              : '$basePn-$spec';
          if (display.isEmpty) continue;
          final target = _str(row['target']);
          final pn = target.isEmpty ? display : target;
          drafts.add(_Draft(
            tbl: 'pending',
            key: {'pn': pn},
            kind: 'create',
            newValue: {'qty': item['qty']},
          ));
          final name = _str(item['name']).trim();
          if (basePn.isNotEmpty && name.isNotEmpty) {
            drafts.add(_Draft(
              tbl: 'parts',
              key: {'pn': basePn},
              field: 'name',
              kind: 'set',
              newValue: name,
            ));
          }
        }
        break;
      case 'pending_patch':
        final target = _str(row['target']);
        final set = body['set'];
        if (target.isEmpty || set is! Map) return drafts;
        if (set.containsKey('qty')) {
          drafts.add(_Draft(
            tbl: 'pending',
            key: {'pn': target},
            field: 'qty',
            kind: 'set',
            newValue: set['qty'],
          ));
        }
        if (set['name'] != null) {
          // name 是料号档案字段，真正挂在 base_pn 上。
          final baseRows = await txn.query(
            'pending_parts',
            columns: ['base_pn'],
            where: 'pn = ?',
            whereArgs: [target],
            limit: 1,
          );
          final base =
              baseRows.isEmpty ? '' : _str(baseRows.first['base_pn']);
          if (base.isNotEmpty) {
            drafts.add(_Draft(
              tbl: 'parts',
              key: {'pn': base},
              field: 'name',
              kind: 'set',
              newValue: set['name'],
            ));
          }
        }
        break;
      case 'pending_delete':
        final target = _str(row['target']);
        if (target.isNotEmpty) {
          drafts.add(_Draft(
            tbl: 'pending',
            key: {'pn': target},
            kind: 'del',
          ));
        }
        break;
      case 'stock_in':
        final rows = body['rows'];
        if (rows is! List) return drafts;
        for (final item in rows.whereType<Map>()) {
          final action = _str(item['action']);
          if (action == 'pending') {
            final pn = _str(item['pn']).trim();
            final spec = _str(item['spec']).trim();
            final display =
                spec.isEmpty || pn.endsWith('-$spec') ? pn : '$pn-$spec';
            if (display.isEmpty) continue;
            drafts.add(_Draft(
              tbl: 'pending',
              key: {'pn': display},
              kind: 'create',
              newValue: {'qty': item['qty']},
            ));
            continue;
          }
          final box = _str(item['box_uid']);
          if (box.isEmpty || item['row'] == null || item['col'] == null) {
            continue;
          }
          final key = {
            'box': box,
            'row': _int(item['row']),
            'col': _int(item['col']),
          };
          for (final field in const ['pn', 'qty', 'note', 'spec', 'voltage']) {
            if (!item.containsKey(field)) continue;
            drafts.add(_Draft(
              tbl: 'slots',
              key: key,
              field: field,
              kind: 'set',
              newValue: item[field],
            ));
          }
        }
        break;
      default:
        return drafts;
    }
    return drafts;
  }

  // ---------------- 焊接进度（本机 → op） ----------------

  /// 把本机改过的焊接进度写成 op（待发布）。返回新的 op 条数。
  ///
  /// 与桌面端 `Store.set_weld_record` 同一条线格式：`tbl='weld'`、
  /// `key={"board": ...}`、`new` 是**整份记录**；清空一块板发 `del`。
  /// 本机这一块板的进度一变就重发整份，LWW 的粒度就是「整块板」
  /// （见 docs/同步方案.md §5 与 tests/test_board_sync.py）。
  Future<int> publishWeldRecords() async {
    final device = await ensureDeviceId();
    var created = 0;
    await db.transaction((txn) async {
      final dirty = await txn.query(
        'weld_marks',
        where: 'dirty = 1',
      );
      if (dirty.isEmpty) return;
      var seq = int.tryParse(
            (await txn.query(
                      'meta',
                      columns: ['v'],
                      where: 'k = ?',
                      whereArgs: ['dav_seq'],
                    ))
                    .firstOrNull?['v']
                    ?.toString() ??
                '',
          ) ??
          0;
      var hlcMs = int.tryParse(
            (await txn.query(
                      'meta',
                      columns: ['v'],
                      where: 'k = ?',
                      whereArgs: ['dav_hlc_ms'],
                    ))
                    .firstOrNull?['v']
                    ?.toString() ??
                '',
          ) ??
          0;
      var counter = int.tryParse(
            (await txn.query(
                      'meta',
                      columns: ['v'],
                      where: 'k = ?',
                      whereArgs: ['dav_hlc_counter'],
                    ))
                    .firstOrNull?['v']
                    ?.toString() ??
                '',
          ) ??
          0;
      for (final row in dirty) {
        final board = _str(row['board']);
        if (board.isEmpty) continue;
        final raw = _str(row['record']);
        Object? record;
        try {
          record = jsonDecode(raw);
        } catch (_) {
          record = null;
        }
        final empty = record is! Map || record.isEmpty;
        final now = DateTime.now().millisecondsSinceEpoch;
        if (now <= hlcMs) {
          counter += 1;
        } else {
          counter = 0;
          hlcMs = now;
        }
        hlcMs = now <= hlcMs ? hlcMs : now;
        seq += 1;
        final hlc =
            '${hlcMs.toString().padLeft(13, '0')}-'
            '${counter.toString().padLeft(4, '0')}-$device';
        await txn.insert(
          'dav_ops',
          {
            'op_id': '$device-${seq.toString().padLeft(8, '0')}',
            'device': device,
            'seq': seq,
            'hlc': hlc,
            'ts_utc': utcStamp(),
            'batch': '',
            'action': empty ? '焊接进度：清空' : '焊接进度',
            'tbl': 'weld',
            'key_json': jsonEncode({'board': board}),
            'field': '',
            'kind': empty ? 'del' : 'set',
            'old_json': '',
            'new_json': empty ? '' : jsonEncode(record),
            'delta': null,
            'schema_v': kDavSchemaVersion,
            'published': 0,
            'intent_id': '',
          },
          conflictAlgorithm: ConflictAlgorithm.ignore,
        );
        created++;
      }
      await txn.update('weld_marks', {'dirty': 0}, where: 'dirty = 1');
      await setMeta(txn, 'dav_seq', seq);
      await setMeta(txn, 'dav_hlc_ms', hlcMs);
      await setMeta(txn, 'dav_hlc_counter', counter);
    });
    return created;
  }

  // ---------------- 发布 ----------------

  Future<List<Map<String, Object?>>> unpublished(String device) => db.query(
        'dav_ops',
        where: 'device = ? AND published = 0',
        whereArgs: [device],
        orderBy: 'seq',
      );

  /// 把一段 op 编码成 JSONL（每行一条，结尾换行）。
  List<int> encodeSegment(List<Map<String, Object?>> rows) {
    final buffer = BytesBuilder();
    for (final row in rows) {
      final item = <String, Object?>{
        'v': _int(row['schema_v'], 1),
        'op_id': _str(row['op_id']),
        'dev': _str(row['device']),
        'seq': _int(row['seq']),
        'hlc': _str(row['hlc']),
        'ts': _str(row['ts_utc']),
        'batch': _str(row['batch']),
        'action': _str(row['action']),
        'tbl': _str(row['tbl']),
        'key': jsonDecode(_str(row['key_json'])),
        'field': _str(row['field']),
        'kind': _str(row['kind']),
      };
      final old = _decode(_str(row['old_json']));
      final value = _decode(_str(row['new_json']));
      if (!identical(old, _missing)) item['old'] = old;
      if (!identical(value, _missing)) item['new'] = value;
      if (row['delta'] != null) item['delta'] = _double(row['delta']);
      buffer.add(utf8.encode('${jsonEncode(item)}\n'));
    }
    return buffer.takeBytes();
  }

  /// 按 500 条 / 256 KB 切段；返回 `(first, rows)`。
  List<(int, List<Map<String, Object?>>)> chunk(
    List<Map<String, Object?>> rows,
  ) {
    final chunks = <(int, List<Map<String, Object?>>)>[];
    var current = <Map<String, Object?>>[];
    var size = 0;
    for (final row in rows) {
      final lineSize =
          encodeSegment([row]).length;
      if (current.isNotEmpty &&
          (current.length >= kDavSegmentMaxOps ||
              size + lineSize > kDavSegmentMaxBytes)) {
        chunks.add((_int(current.first['seq']), current));
        current = [];
        size = 0;
      }
      current.add(row);
      size += lineSize;
    }
    if (current.isNotEmpty) chunks.add((_int(current.first['seq']), current));
    return chunks;
  }

  String segmentName(int firstSeq) => '${firstSeq.toString().padLeft(6, '0')}.jsonl';

  Future<void> markPublished(List<Map<String, Object?>> rows) async {
    final ids = [for (final row in rows) _str(row['op_id'])];
    if (ids.isEmpty) return;
    final marks = List.filled(ids.length, '?').join(',');
    await db.rawUpdate(
      'UPDATE dav_ops SET published = 1 WHERE op_id IN ($marks)',
      ids,
    );
  }

  /// 发布成功后把对应发件箱条目标成 done。
  Future<void> finishOutbox(List<Map<String, Object?>> rows) async {
    final intents = <String>{
      for (final row in rows)
        if (_str(row['intent_id']).isNotEmpty) _str(row['intent_id']),
    };
    if (intents.isEmpty) return;
    final marks = List.filled(intents.length, '?').join(',');
    await db.rawUpdate(
      "UPDATE outbox SET status = 'done', last_error = '' "
      'WHERE intent_id IN ($marks)',
      intents.toList(),
    );
  }

  /// 上次发布完、标记 done 之前退出的条目：这里补上，避免永远停在「发送中」。
  Future<void> finishPublishedOutbox() async {
    await db.rawUpdate(
      "UPDATE outbox SET status = 'done', last_error = '' "
      "WHERE status = 'sending' AND intent_id IN ("
      "  SELECT intent_id FROM dav_ops WHERE intent_id <> ''"
      '  GROUP BY intent_id HAVING MIN(published) = 1)',
    );
  }

  // ---------------- 拉取 / 重放 ----------------

  Future<int> applyRemote(List<Map<String, dynamic>> rows) async {
    if (rows.isEmpty) return 0;
    final inserted = <_Op>[];
    await db.transaction((txn) async {
      final existing = await txn.query('dav_ops', columns: ['op_id']);
      final seen = {for (final row in existing) _str(row['op_id'])};
      final ordered = [...rows]
        ..sort((a, b) {
          final hlc = _str(a['hlc']).compareTo(_str(b['hlc']));
          if (hlc != 0) return hlc;
          final device = _str(a['dev']).compareTo(_str(b['dev']));
          if (device != 0) return device;
          return _int(a['seq']).compareTo(_int(b['seq']));
        });
      for (final raw in ordered) {
        final op = _Op(raw);
        if (seen.contains(op.opId)) continue;
        await txn.insert('dav_ops', {
          'op_id': op.opId,
          'device': op.device,
          'seq': op.seq,
          'hlc': op.hlc,
          'ts_utc': op.ts,
          'batch': op.batch,
          'action': op.action,
          'tbl': op.tbl,
          'key_json': jsonEncode(op.key),
          'field': op.field,
          'kind': op.kind,
          'old_json': _encode(op.old),
          'new_json': _encode(op.newValue),
          'delta': op.delta,
          'schema_v': op.version,
          'published': 1,
          'intent_id': '',
        });
        seen.add(op.opId);
        inserted.add(op);
      }
      final touched = <String>{};
      for (final op in inserted) {
        await _observeClock(txn, op.hlc);
        if (op.tbl == 'slots' && op.field == 'qty' &&
            (op.kind == 'set' || op.kind == 'delta')) {
          touched.add(jsonEncode(op.key));
          continue;
        }
        await _apply(txn, op);
      }
      for (final keyJson in touched) {
        await _recalcQty(txn, keyJson);
      }
    });
    return inserted.length;
  }

  Future<void> _observeClock(Transaction txn, String hlc) async {
    final parts = hlc.split('-');
    if (parts.length != 3) return;
    final ms = int.tryParse(parts[0]) ?? 0;
    final counter = int.tryParse(parts[1]) ?? 0;
    final rows = await txn.query(
      'meta',
      columns: ['v'],
      where: "k IN ('dav_hlc_ms','dav_hlc_counter')",
    );
    final values = {
      for (final row in rows) _str(row['k']): _str(row['v']),
    };
    final localMs = int.tryParse(values['dav_hlc_ms'] ?? '') ?? 0;
    final localCounter =
        int.tryParse(values['dav_hlc_counter'] ?? '') ?? 0;
    if (ms > localMs || (ms == localMs && counter > localCounter)) {
      await setMeta(txn, 'dav_hlc_ms', ms);
      await setMeta(txn, 'dav_hlc_counter', counter);
    }
  }

  Future<String> _clock(
    Transaction txn,
    String tbl,
    String keyJson,
    String field,
  ) async {
    final rows = await txn.query(
      'dav_clock',
      columns: ['hlc'],
      where: 'tbl = ? AND key_json = ? AND field = ?',
      whereArgs: [tbl, keyJson, field],
    );
    return rows.isEmpty ? '' : _str(rows.first['hlc']);
  }

  Future<void> _setClock(Transaction txn, _Op op, [String? field]) async {
    final key = jsonEncode(op.key);
    await txn.rawInsert(
      'INSERT INTO dav_clock(tbl,key_json,field,hlc,op_id) VALUES(?,?,?,?,?) '
      'ON CONFLICT(tbl,key_json,field) DO UPDATE SET '
      'hlc=excluded.hlc, op_id=excluded.op_id '
      'WHERE excluded.hlc > dav_clock.hlc',
      [op.tbl, key, field ?? (op.field.isEmpty ? '*' : op.field), op.hlc, op.opId],
    );
  }

  Future<bool> _blocked(Transaction txn, _Op op) async {
    final key = jsonEncode(op.key);
    final tomb = await _clock(txn, op.tbl, key, '*');
    if (tomb.isNotEmpty && tomb.compareTo(op.hlc) > 0) return true;
    if (op.field.isNotEmpty) {
      final current = await _clock(txn, op.tbl, key, op.field);
      if (current.isNotEmpty && current.compareTo(op.hlc) > 0) return true;
    }
    return false;
  }

  Future<void> _apply(Transaction txn, _Op op) async {
    switch (op.tbl) {
      case 'boxes':
        return _applyBox(txn, op);
      case 'slots':
        return _applySlot(txn, op);
      case 'parts':
        return _applyPart(txn, op);
      case 'bom':
        return _applyBom(txn, op);
      case 'pending':
        return _applyPending(txn, op);
      case 'boards':
        return _applyBoard(txn, op);
      case 'weld':
        return _applyWeld(txn, op);
    }
  }

  /// 板子档案：整份快照一条 op，按 uid upsert；删板是 `del`。
  ///
  /// 板图不进这里（只有 `image_sha1`）：字节由 sync 层按内容寻址从 WebDAV 补，
  /// 补不到就当没有图（界面降级成纯 BOM，不影响看板）。
  Future<void> _applyBoard(Transaction txn, _Op op) async {
    final uid = _str(op.key['uid']);
    if (uid.isEmpty) return;
    if (op.kind == 'del') {
      if (await _blocked(txn, op)) return;
      await txn.delete('boards', where: 'uid = ?', whereArgs: [uid]);
      await _setClock(txn, op, '*');
      return;
    }
    if (op.kind != 'create' && op.kind != 'adopt' && op.kind != 'set') return;
    if (await _blocked(txn, op)) return;
    final payload =
        op.newValue is Map ? Map<String, dynamic>.from(op.newValue as Map) : {};
    if (payload.isEmpty) return;
    var rowsJson = payload['rows_json'];
    if (rowsJson is! String) {
      // 另一端给的是数组：手机上也存成 JSON 文本，屏幕读时再解析
      rowsJson = jsonEncode(rowsJson ?? const []);
    }
    var count = 0;
    try {
      final parsed = jsonDecode(rowsJson);
      if (parsed is List) count = parsed.length;
    } catch (_) {
      count = 0;
    }
    final values = <String, Object?>{
      'uid': uid,
      'name': _str(payload['name']),
      'created_at': _str(payload['created_at']),
      'root': _str(payload['root']),
      'source': _str(payload['source']),
      'kind': _str(payload['kind']) == 'weld' ? 'weld' : 'bom',
      'rows_json': rowsJson,
      'row_count': count,
    };
    // 对方的 op 里没有图（空哈希）时不要盖掉本机已有的图
    final image = _str(payload['image']);
    if (image.isNotEmpty) values['image_sha1'] = image;
    final sets = [
      for (final key in values.keys)
        if (key != 'uid') '$key=excluded.$key',
    ].join(',');
    await txn.rawInsert(
      'INSERT INTO boards(${values.keys.join(',')}) '
      'VALUES(${List.filled(values.length, '?').join(',')}) '
      'ON CONFLICT(uid) DO UPDATE SET $sets',
      values.values.toList(),
    );
    await _setClock(txn, op, '*');
  }

  /// 焊接进度：整块板一条记录（`new` 是完整记录对象）。
  Future<void> _applyWeld(Transaction txn, _Op op) async {
    final board = _str(op.key['board']);
    if (board.isEmpty) return;
    if (op.kind == 'del') {
      if (await _blocked(txn, op)) return;
      await txn.delete('weld_marks', where: 'board = ?', whereArgs: [board]);
      await _setClock(txn, op, '*');
      return;
    }
    if (op.kind != 'create' && op.kind != 'adopt' && op.kind != 'set') return;
    if (await _blocked(txn, op)) return;
    final payload = op.newValue;
    if (payload is! Map || payload.isEmpty) return;
    final record = jsonEncode(Map<String, dynamic>.from(payload));
    await txn.rawInsert(
      'INSERT INTO weld_marks(board, record, rev) VALUES(?,?,?) '
      'ON CONFLICT(board) DO UPDATE SET record=excluded.record',
      [board, record, op.hlc],
    );
    await _setClock(txn, op, op.field.isEmpty ? '*' : op.field);
  }

  Future<void> _applyBox(Transaction txn, _Op op) async {
    final uid = _str(op.key['uid']);
    if (uid.isEmpty) return;
    if (op.kind == 'create' || op.kind == 'adopt') {
      if (await _blocked(txn, op)) return;
      final payload =
          op.newValue is Map ? Map<String, dynamic>.from(op.newValue as Map) : {};
      final values = {
        'uid': uid,
        'name': _str(payload['name']),
        'rows': _int(payload['rows']),
        'cols': _int(payload['cols']),
        'blocks': _int(payload['blocks'], 1),
        'cell_w': _double(payload['cell_w']) ?? 25,
        'cell_h': _double(payload['cell_h']) ?? 22,
        'note': _str(payload['note']),
        'rect': _str(payload['rect']),
        'quad': _str(payload['quad']),
        'has_photo': _str(payload['photo']).isEmpty ? 0 : 1,
      };
      final sets = [
        for (final key in values.keys)
          if (key != 'uid') '$key=excluded.$key',
      ].join(',');
      await txn.rawInsert(
        'INSERT INTO boxes(${values.keys.join(',')}) '
        'VALUES(${List.filled(values.length, '?').join(',')}) '
        'ON CONFLICT(uid) DO UPDATE SET $sets',
        values.values.toList(),
      );
      await _setClock(txn, op, '*');
      return;
    }
    if (op.kind == 'del') {
      if (await _blocked(txn, op)) return;
      await txn.delete('slots', where: 'box_uid = ?', whereArgs: [uid]);
      await txn.delete('boxes', where: 'uid = ?', whereArgs: [uid]);
      await _setClock(txn, op, '*');
      return;
    }
    if (!kDavBoxFields.contains(op.field)) return;
    if (await _blocked(txn, op)) return;
    final value = _valueOrMissing(op.newValue);
    final field = op.field == 'photo' ? 'has_photo' : op.field;
    await txn.update(
      'boxes',
      {field: field == 'has_photo' ? (_str(value).isEmpty ? 0 : 1) : value},
      where: 'uid = ?',
      whereArgs: [uid],
    );
    await _setClock(txn, op);
  }

  Future<Map<String, Object?>?> _boxFor(
    Transaction txn,
    String uid,
  ) async {
    final rows = await txn.query(
      'boxes',
      columns: ['cols', 'blocks'],
      where: 'uid = ?',
      whereArgs: [uid],
      limit: 1,
    );
    return rows.isEmpty ? null : rows.first;
  }

  Future<void> _ensureSlot(Transaction txn, String uid, int row, int col) async {
    final box = await _boxFor(txn, uid);
    if (box == null) return;
    final cols = _int(box['cols']);
    final blocks = _int(box['blocks'], 1);
    await txn.rawInsert(
      'INSERT INTO slots(box_uid,row,col,label,cell_number,pn,qty,note,spec,voltage) '
      "VALUES(?,?,?,?,?,'',NULL,'','','') "
      'ON CONFLICT(box_uid,row,col) DO NOTHING',
      [uid, row, col, cellLabel(row, col, cols, blocks), row * cols + col + 1],
    );
  }

  Future<void> _applySlot(Transaction txn, _Op op) async {
    final uid = _str(op.key['box']);
    final row = _int(op.key['row']);
    final col = _int(op.key['col']);
    if (uid.isEmpty) return;
    final box = await _boxFor(txn, uid);
    if (box == null) return; // 盒子没了：不让幽灵格位回来
    if (op.kind == 'create' || op.kind == 'adopt') {
      if (await _blocked(txn, op)) return;
      final payload =
          op.newValue is Map ? Map<String, dynamic>.from(op.newValue as Map) : {};
      await _ensureSlot(txn, uid, row, col);
      await txn.update(
        'slots',
        {
          'pn': _str(payload['pn']),
          'qty': _double(payload['qty']),
          'note': _str(payload['note']),
          'spec': _str(payload['spec']),
          'voltage': _str(payload['voltage']),
          'dirty': 0,
          'conflict': 0,
        },
        where: 'box_uid = ? AND row = ? AND col = ?',
        whereArgs: [uid, row, col],
      );
      await _setClock(txn, op, '*');
      return;
    }
    if (op.kind == 'del') {
      if (await _blocked(txn, op)) return;
      await txn.delete(
        'slots',
        where: 'box_uid = ? AND row = ? AND col = ?',
        whereArgs: [uid, row, col],
      );
      await _setClock(txn, op, '*');
      return;
    }
    if (!kDavSlotFields.contains(op.field) || op.field == 'qty') return;
    if (await _blocked(txn, op)) return;
    await _ensureSlot(txn, uid, row, col);
    await txn.update(
      'slots',
      {
        op.field: _valueOrMissing(op.newValue),
        'dirty': 0,
        'conflict': 0,
      },
      where: 'box_uid = ? AND row = ? AND col = ?',
      whereArgs: [uid, row, col],
    );
    await _setClock(txn, op);
  }

  Future<void> _applyPart(Transaction txn, _Op op) async {
    final pn = _str(op.key['pn']);
    if (pn.isEmpty) return;
    if (op.kind == 'create' || op.kind == 'adopt') {
      if (await _blocked(txn, op)) return;
      final payload =
          op.newValue is Map ? Map<String, dynamic>.from(op.newValue as Map) : {};
      final name = _str(payload['name']);
      final values = {
        'pn': pn,
        'name': name,
        'name_text': name,
        'spec': _str(payload['spec']),
        'unit': _str(payload['unit']),
        'voltage': _str(payload['voltage']),
        'note': _str(payload['note']),
        'lcsc': _str(payload['lcsc']),
        'dielectric': _str(payload['dielectric']),
        'tolerance': _str(payload['tolerance']),
        'link': _str(payload['link']),
        'dirty': 0,
        'conflict': 0,
      };
      final sets = [
        for (final key in values.keys)
          if (key != 'pn') '$key=excluded.$key',
      ].join(',');
      await txn.rawInsert(
        'INSERT INTO parts(${values.keys.join(',')}) '
        'VALUES(${List.filled(values.length, '?').join(',')}) '
        'ON CONFLICT(pn) DO UPDATE SET $sets',
        values.values.toList(),
      );
      await _setClock(txn, op, '*');
      return;
    }
    if (op.kind == 'del') {
      if (await _blocked(txn, op)) return;
      await txn.delete('parts', where: 'pn = ?', whereArgs: [pn]);
      await _setClock(txn, op, '*');
      return;
    }
    if (!kDavPartFields.contains(op.field)) return;
    if (await _blocked(txn, op)) return;
    final value = _valueOrMissing(op.newValue) ?? '';
    final values = <String, Object?>{op.field: value};
    if (op.field == 'name') values['name_text'] = value;
    await txn.update('parts', values, where: 'pn = ?', whereArgs: [pn]);
    await _setClock(txn, op);
  }

  Future<void> _applyBom(Transaction txn, _Op op) async {
    final parent = _str(op.key['parent']);
    final child = _str(op.key['child']);
    if (parent.isEmpty || child.isEmpty) return;
    if (op.kind == 'create' || op.kind == 'adopt') {
      if (await _blocked(txn, op)) return;
      final payload =
          op.newValue is Map ? Map<String, dynamic>.from(op.newValue as Map) : {};
      await txn.rawInsert(
        'INSERT INTO bom(parent,child,qty) VALUES(?,?,?) '
        'ON CONFLICT(parent,child) DO UPDATE SET qty=excluded.qty',
        [parent, child, _double(payload['qty']) ?? 1.0],
      );
      await _setClock(txn, op, '*');
      return;
    }
    if (op.kind == 'del') {
      if (await _blocked(txn, op)) return;
      await txn.delete(
        'bom',
        where: 'parent = ? AND child = ?',
        whereArgs: [parent, child],
      );
      await _setClock(txn, op, '*');
      return;
    }
    if (op.field != 'qty' || await _blocked(txn, op)) return;
    await txn.update(
      'bom',
      {'qty': _double(_valueOrMissing(op.newValue)) ?? 0.0},
      where: 'parent = ? AND child = ?',
      whereArgs: [parent, child],
    );
    await _setClock(txn, op);
  }

  Future<void> _applyPending(Transaction txn, _Op op) async {
    final pn = _str(op.key['pn']);
    if (pn.isEmpty) return;
    if (op.kind == 'create' || op.kind == 'adopt') {
      if (await _blocked(txn, op)) return;
      final payload =
          op.newValue is Map ? Map<String, dynamic>.from(op.newValue as Map) : {};
      await txn.rawInsert(
        'INSERT INTO pending_parts(pn,base_pn,spec,qty,rev,dirty,conflict) '
        "VALUES(?,?,'',?,'',0,0) "
        'ON CONFLICT(pn) DO UPDATE SET qty=excluded.qty, dirty=0, conflict=0',
        [pn, pn, _double(payload['qty'])],
      );
      await _setClock(txn, op, '*');
      return;
    }
    if (op.kind == 'del') {
      if (await _blocked(txn, op)) return;
      await txn.delete('pending_parts', where: 'pn = ?', whereArgs: [pn]);
      await _setClock(txn, op, '*');
      return;
    }
    if (op.field != 'qty' || await _blocked(txn, op)) return;
    await txn.update(
      'pending_parts',
      {'qty': _double(_valueOrMissing(op.newValue)), 'dirty': 0, 'conflict': 0},
      where: 'pn = ?',
      whereArgs: [pn],
    );
    await _setClock(txn, op);
  }

  Future<double?> _foldQty(Transaction txn, String keyJson) async {
    final boundaries = await txn.rawQuery(
      "SELECT hlc, kind, new_json FROM dav_ops WHERE tbl='slots' "
      "AND key_json=? AND field='' AND kind IN ('create','adopt','del') "
      'ORDER BY hlc DESC, device DESC, seq DESC LIMIT 1',
      [keyJson],
    );
    double? qty;
    var base = '';
    if (boundaries.isNotEmpty) {
      final boundary = boundaries.first;
      base = _str(boundary['hlc']);
      if (_str(boundary['kind']) != 'del') {
        final payload = _decode(_str(boundary['new_json']));
        if (payload is Map) qty = _double(payload['qty']);
      }
    }
    final args = <Object?>[keyJson];
    var sql = "SELECT hlc, kind, new_json, delta FROM dav_ops WHERE tbl='slots' "
        "AND key_json=? AND field='qty'";
    if (base.isNotEmpty) {
      sql += ' AND hlc > ?';
      args.add(base);
    }
    sql += ' ORDER BY hlc, device, seq';
    for (final row in await txn.rawQuery(sql, args)) {
      if (_str(row['kind']) == 'set') {
        final value = _decode(_str(row['new_json']));
        qty = identical(value, _missing)
            ? null
            : _double(_valueOrMissing(value));
        base = _str(row['hlc']);
      } else if (_str(row['kind']) == 'delta' &&
          _str(row['hlc']).compareTo(base) > 0) {
        qty = (qty ?? 0) + (_double(row['delta']) ?? 0);
      }
    }
    return qty;
  }

  Future<void> _recalcQty(Transaction txn, String keyJson) async {
    final Map<String, dynamic> key;
    try {
      key = Map<String, dynamic>.from(jsonDecode(keyJson) as Map);
    } catch (_) {
      return;
    }
    final uid = _str(key['box']);
    final row = _int(key['row']);
    final col = _int(key['col']);
    final exists = await txn.query(
      'slots',
      columns: ['box_uid'],
      where: 'box_uid = ? AND row = ? AND col = ?',
      whereArgs: [uid, row, col],
      limit: 1,
    );
    if (exists.isEmpty) return;
    await txn.update(
      'slots',
      {'qty': await _foldQty(txn, keyJson), 'dirty': 0, 'conflict': 0},
      where: 'box_uid = ? AND row = ? AND col = ?',
      whereArgs: [uid, row, col],
    );
  }

  /// 同步目标变了（换账号或换库）：游标、op 日志与时钟都要重来。
  /// 本地库存表保留（用户仍能查看）；返回是否真的换了目标。
  Future<bool> switchLibrary(String account, String library) async {
    final target = cloudTarget(account, library);
    final current = await meta('dav_library');
    if (current == target) return false;
    await db.transaction((txn) async {
      await txn.delete('meta', where: "k LIKE 'dav_cursor:%'");
      await txn.delete('dav_ops');
      await txn.delete('dav_clock');
      await txn.delete('meta', where: "k = 'dav_baseline'");
      await setMeta(txn, 'dav_library', target);
    });
    return true;
  }

  /// 账号 + 库标识：同名库在不同坚果云账号下是两个存储，不能共用游标。
  static String cloudTarget(String account, String library) =>
      '${account.trim().toLowerCase()}|${library.trim().toLowerCase()}';

  /// 第一次登录这个库、且远端还没有任何设备时，把本机现有库存写成一批
  /// `create` op 发上去（「仅本机使用」后来登录的路径）。
  ///
  /// 远端已经有设备就**不做**：那说明桌面/另一台手机已经在维护这份数据，
  /// 用本机旧缓存整表覆盖会盖掉对方更新的值。
  Future<int> baselineFromLocal(String target) async {
    if (await meta('dav_baseline') == target) return 0;
    final counts = await db.rawQuery(
      'SELECT '
      '(SELECT COUNT(*) FROM boxes WHERE deleted = 0) AS boxes, '
      "(SELECT COUNT(*) FROM slots WHERE pn <> '') AS slots, "
      '(SELECT COUNT(*) FROM parts) AS parts, '
      '(SELECT COUNT(*) FROM pending_parts) AS pending, '
      '(SELECT COUNT(*) FROM bom) AS bom',
    );
    final row = counts.first;
    final total = ['boxes', 'slots', 'parts', 'pending', 'bom']
        .map((key) => _int(row[key]))
        .fold<int>(0, (sum, value) => sum + value);
    if (total == 0) {
      await db.insert(
        'meta',
        {'k': 'dav_baseline', 'v': target},
        conflictAlgorithm: ConflictAlgorithm.replace,
      );
      return 0;
    }

    final device = await ensureDeviceId();
    var created = 0;
    await db.transaction((txn) async {
      var seq = int.tryParse(
            (await txn.query(
                      'meta',
                      columns: ['v'],
                      where: 'k = ?',
                      whereArgs: ['dav_seq'],
                    ))
                    .firstOrNull?['v']
                    ?.toString() ??
                '',
          ) ??
          0;
      var hlcMs = int.tryParse(
            (await txn.query(
                      'meta',
                      columns: ['v'],
                      where: 'k = ?',
                      whereArgs: ['dav_hlc_ms'],
                    ))
                    .firstOrNull?['v']
                    ?.toString() ??
                '',
          ) ??
          0;
      var counter = int.tryParse(
            (await txn.query(
                      'meta',
                      columns: ['v'],
                      where: 'k = ?',
                      whereArgs: ['dav_hlc_counter'],
                    ))
                    .firstOrNull?['v']
                    ?.toString() ??
                '',
          ) ??
          0;

      Future<void> add(
        String tbl,
        Map<String, Object?> key,
        Map<String, Object?> value,
      ) async {
        var now = DateTime.now().millisecondsSinceEpoch;
        if (now <= hlcMs) {
          counter += 1;
          now = hlcMs;
        } else {
          counter = 0;
        }
        hlcMs = now;
        seq += 1;
        final hlc = '${now.toString().padLeft(13, '0')}-'
            '${counter.toString().padLeft(4, '0')}-$device';
        await txn.insert(
          'dav_ops',
          {
            'op_id': '$device-${seq.toString().padLeft(8, '0')}',
            'device': device,
            'seq': seq,
            'hlc': hlc,
            'ts_utc': utcStamp(),
            'batch': '',
            'action': '本机库存接入云端',
            'tbl': tbl,
            'key_json': jsonEncode(key),
            'field': '',
            'kind': 'create',
            'old_json': '',
            'new_json': jsonEncode(value),
            'delta': null,
            'schema_v': kDavSchemaVersion,
            'published': 0,
            'intent_id': '',
          },
          conflictAlgorithm: ConflictAlgorithm.ignore,
        );
        created++;
      }

      for (final box in await txn.query('boxes', where: 'deleted = 0')) {
        await add('boxes', {'uid': _str(box['uid'])}, {
          'name': _str(box['name']),
          'rows': _int(box['rows']),
          'cols': _int(box['cols']),
          'blocks': _int(box['blocks'], 1),
          'cell_w': _double(box['cell_w']) ?? 25,
          'cell_h': _double(box['cell_h']) ?? 22,
          'note': _str(box['note']),
          'rect': _str(box['rect']),
          'quad': _str(box['quad']),
        });
      }
      for (final slot in await txn.query('slots', where: "pn <> ''")) {
        await add(
          'slots',
          {
            'box': _str(slot['box_uid']),
            'row': _int(slot['row']),
            'col': _int(slot['col']),
          },
          {
            'pn': _str(slot['pn']),
            'qty': _double(slot['qty']),
            'note': _str(slot['note']),
            'spec': _str(slot['spec']),
            'voltage': _str(slot['voltage']),
          },
        );
      }
      for (final part in await txn.query('parts')) {
        await add('parts', {'pn': _str(part['pn'])}, {
          'name': _str(part['name']),
          'spec': _str(part['spec']),
          'unit': _str(part['unit']),
          'voltage': _str(part['voltage']),
          'note': _str(part['note']),
          'lcsc': _str(part['lcsc']),
          'dielectric': _str(part['dielectric']),
          'tolerance': _str(part['tolerance']),
          'link': _str(part['link']),
        });
      }
      for (final pending in await txn.query('pending_parts')) {
        await add('pending', {'pn': _str(pending['pn'])}, {
          'qty': _double(pending['qty']),
        });
      }
      for (final bom in await txn.query('bom')) {
        await add('bom', {
          'parent': _str(bom['parent']),
          'child': _str(bom['child']),
        }, {
          'qty': _double(bom['qty']) ?? 0,
        });
      }
      await setMeta(txn, 'dav_seq', seq);
      await setMeta(txn, 'dav_hlc_ms', hlcMs);
      await setMeta(txn, 'dav_hlc_counter', counter);
      await setMeta(txn, 'dav_baseline', target);
    });
    return created;
  }

  Future<String> cursor(String device) async =>
      await meta('dav_cursor:$device') ?? '';

  Future<void> setCursor(String device, int value) => db.insert(
        'meta',
        {'k': 'dav_cursor:$device', 'v': '$value'},
        conflictAlgorithm: ConflictAlgorithm.replace,
      );
}

class _Op {
  _Op(Map<String, dynamic> raw)
      : opId = _str(raw['op_id']),
        device = _str(raw['dev']),
        seq = _int(raw['seq']),
        hlc = _str(raw['hlc']),
        ts = _str(raw['ts']),
        batch = _str(raw['batch']),
        action = _str(raw['action']),
        tbl = _str(raw['tbl']),
        key = Map<String, dynamic>.from(raw['key'] as Map? ?? const {}),
        field = _str(raw['field']),
        kind = _str(raw['kind']).isEmpty ? 'set' : _str(raw['kind']),
        old = raw.containsKey('old') ? raw['old'] : _missing,
        newValue = raw.containsKey('new') ? raw['new'] : _missing,
        delta = _double(raw['delta']),
        version = _int(raw['v'], 1);

  final String opId;
  final String device;
  final int seq;
  final String hlc;
  final String ts;
  final String batch;
  final String action;
  final String tbl;
  final Map<String, dynamic> key;
  final String field;
  final String kind;
  final Object? old;
  final Object? newValue;
  final double? delta;
  final int version;
}
