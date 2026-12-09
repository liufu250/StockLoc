import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:path/path.dart' as p;
import 'package:sqflite_common_ffi/sqflite_ffi.dart';
import 'package:stockloc_mobile/data/local_database.dart';
import 'package:stockloc_mobile/models.dart';

import 'fixtures/snapshot_data.dart';

Future<String> uidOf(LocalDatabase db, String name) async =>
    (await db.boxes()).firstWhere((box) => box.name == name).uid;

void main() {
  setUpAll(() {
    sqfliteFfiInit();
    databaseFactory = databaseFactoryFfi;
  });

  late LocalDatabase db;

  setUp(() async {
    db = await LocalDatabase.openInMemory();
  });

  tearDown(() => db.close());

  test('快照灌库：盒子/格位/料号/待入库/BOM 都进本地，空格位现补', () async {
    await db.applySnapshot(snapshotJson());

    final boxes = await db.boxes();
    expect(
      boxes.map((b) => b.name),
      containsAll(['贴片元件盒 · 56格', '电容盒 · 6格', '长条电阻盒 · 14格']),
    );
    final box = boxes.firstWhere((b) => b.name == '贴片元件盒 · 56格');
    expect(box.cells, 56);
    expect(box.storageType, '编带');
    expect(
      (await db.boxes()).firstWhere((b) => b.name == '电容盒 · 6格').storageType,
      '散料',
    );
    expect(box.filled, 1);
    expect(await db.hasSnapshot, isTrue);
    expect(await db.syncedCursor, 'hlc-1000');

    final grid = await db.boxGrid(box.uid);
    expect(grid, isNotNull);
    expect(grid!.cells.length, 56);
    final filled = grid.cells.firstWhere((c) => c.has);
    expect(filled.pn, '10K');
    expect(filled.qty, 100);
    expect(filled.label, '2-3'); // 8 列 2 区：第 2 区第 3 格
    expect(grid.cells.where((c) => !c.has).length, 55);

    final pending = await db.pendingItems();
    expect(pending.single.pn, '22uF 0805');
    expect(pending.single.basePn, '22uF');
    expect(await db.bomRows(), hasLength(1));
  });

  test('本地搜索：料号、名称、类别、备注、格位号 1-7，分页', () async {
    await db.applySnapshot(snapshotJson());

    var result = await db.search('1-7');
    expect(result.items.single.pn, '2K2');
    expect(result.items.single.label, '1-7');
    expect(result.items.single.boxName, '长条电阻盒 · 14格');

    expect((await db.search('10K')).items, hasLength(1));
    expect((await db.search('贴片电阻')).items, hasLength(2));
    // name_text = 电阻 › 贴片电阻，按类别文本也能搜到
    expect((await db.search('电阻')).items, hasLength(2));
    expect((await db.search('盘过')).items.single.pn, '10K');
    expect((await db.search('电容盒')).items.single.pn, '100nF');

    final first = await db.search('', limit: 1);
    expect(first.totalEstimate, 3);
    expect(first.hasMore, isTrue);
    final second = await db.search('', limit: 1, offset: 1);
    expect(second.hasMore, isTrue);
    final third = await db.search('', limit: 1, offset: 2);
    expect(third.hasMore, isFalse);
    expect(
      {
        ...first.items.map((e) => e.pn),
        ...second.items.map((e) => e.pn),
        ...third.items.map((e) => e.pn),
      },
      {'10K', '100nF', '2K2'},
    );
  });

  test('格位详情：空格位、同料号、待入库、base.hlc 缓存', () async {
    await db.applySnapshot(snapshotJson());
    final uid = await uidOf(db, '贴片元件盒 · 56格');

    final empty = await db.slotDetail(uid, 0, 0);
    expect(empty, isNotNull);
    expect(empty!.isEmpty, isTrue);
    expect(empty.label, '1-1');
    expect(empty.baseHlc, isEmpty);

    await db.cacheSlotBase(uid, 0, 6, {
      'pn': 'h-pn',
      'qty': 'h-qty',
      'note': null,
      'spec': null,
      'voltage': null,
      '*': null,
    });
    final filled = await db.slotDetail(uid, 0, 6);
    expect(filled!.cell!.pn, '10K');
    expect(filled.baseHlc['qty'], 'h-qty');
    expect(filled.pending.single.pn, '22uF 0805');
    expect(filled.conflict, isFalse);
  });

  test('本地改一格：立刻生效 + 发件箱带固定 intent_id 与 base.hlc', () async {
    await db.applySnapshot(snapshotJson());
    final uid = await uidOf(db, '贴片元件盒 · 56格');
    await db.cacheSlotBase(uid, 0, 6, {
      'pn': 'h-pn',
      'qty': 'h-qty',
      'note': 'h-note',
      'spec': 'h-spec',
      'voltage': 'h-voltage',
      '*': 'h-star',
    });

    final intent = await db.saveSlot(
      boxUid: uid,
      row: 0,
      col: 6,
      set: {'qty': 80.0, 'note': '离线改的'},
    );

    expect(RegExp(r'^[A-Za-z0-9._:-]{8,64}$').hasMatch(intent), isTrue);
    final detail = await db.slotDetail(uid, 0, 6);
    expect(detail!.cell!.qty, 80);
    expect(detail.cell!.note, '离线改的');
    expect(detail.conflict, isFalse);

    final entries = await db.outbox();
    expect(entries, hasLength(1));
    final entry = entries.single;
    expect(entry.intentId, intent);
    expect(entry.kind, 'cell_patch');
    expect(entry.payload.contains('"qty":80.0'), isTrue);
    final body = entry.body;
    expect(body['intent_id'], intent);
    expect((body['base'] as Map)['hlc']['qty'], 'h-qty');
    expect((body['base'] as Map)['hlc']['pn'], 'h-pn');
  });

  test('清空格位：本地变空，发件箱是 DELETE 的前置 pn + *', () async {
    await db.applySnapshot(snapshotJson());
    final uid = await uidOf(db, '贴片元件盒 · 56格');
    await db.cacheSlotBase(uid, 0, 6, {
      'pn': 'h-pn',
      'qty': 'h-qty',
      'note': null,
      'spec': null,
      'voltage': null,
      '*': 'h-star',
    });

    final intent = await db.clearSlot(boxUid: uid, row: 0, col: 6);
    final detail = await db.slotDetail(uid, 0, 6);
    expect(detail!.isEmpty, isTrue);

    final entry = (await db.outbox()).single;
    expect(entry.kind, 'cell_delete');
    expect(entry.intentId, intent);
    expect((entry.body['base'] as Map)['hlc'], {'pn': 'h-pn', '*': 'h-star'});
  });

  test('增量：改/删/新增都覆盖本地，游标前进', () async {
    await db.applySnapshot(snapshotJson());
    final uid = await uidOf(db, '贴片元件盒 · 56格');

    final applied = await db.applyChanges({
      'api': 1,
      'cursor': 'hlc-2000',
      'has_more': false,
      'reset_required': false,
      'boxes': [
        {
          'uid': uid,
          'deleted': false,
          'name': '贴片元件盒 · 56格',
          'rows': 7,
          'cols': 8,
          'blocks': 2,
          'block_width': 4,
          'cell_w': 25.0,
          'cell_h': 22.0,
          'note': '',
          'rect': [0, 0, 1, 1],
          'quad': null,
          'has_photo': false,
          'box_rev': 'rev-2',
        },
      ],
      'cells': [
        {
          'box_uid': uid,
          'row': 0,
          'col': 6,
          'deleted': false,
          'cell': {
            'pn': '10K',
            'qty': 60,
            'note': '电脑改过',
            'spec': '0805',
            'voltage': '50V',
          },
        },
        {
          'box_uid': uid,
          'row': 0,
          'col': 7,
          'deleted': false,
          'cell': {
            'pn': '22R',
            'qty': null,
            'note': '',
            'spec': '0603',
            'voltage': '',
          },
        },
        {'box_uid': uid, 'row': 0, 'col': 0, 'deleted': true},
      ],
      'parts': [
        {
          'pn': '10K',
          'deleted': false,
          'name': '贴片电阻',
          'name_text': '电阻 › 贴片电阻',
          'spec': '0805',
          'voltage': '50V',
          'unit': '个',
          'note': '',
          'lcsc': 'C25804',
          'dielectric': '',
          'tolerance': '1%',
          'link': '',
        },
      ],
      'pending': [
        {'pn': '22uF 0805', 'deleted': true},
      ],
      'bom': [
        {'parent': 'PCB-CTRL-V1', 'child': '10K', 'deleted': false, 'qty': 4.0},
      ],
      'counts': {'boxes': 1, 'cells': 3, 'parts': 1, 'pending': 1, 'bom': 1},
    });

    expect(applied.cursor, 'hlc-2000');
    expect(applied.hasMore, isFalse);
    expect(await db.syncedCursor, 'hlc-2000');
    final slot = await db.slotDetail(uid, 0, 6);
    expect(slot!.cell!.qty, 60);
    expect(slot.cell!.note, '电脑改过');
    final added = await db.slotDetail(uid, 0, 7);
    expect(added!.cell!.pn, '22R');
    expect(added.cell!.qty, isNull); // 未知就是 NULL，不是 0
    expect(await db.pendingItems(), isEmpty);
    expect((await db.bomRows()).single.qty, 4.0);
  });

  test('增量不会盖掉本地未提交的改动（dirty 行保留）', () async {
    await db.applySnapshot(snapshotJson());
    final uid = await uidOf(db, '贴片元件盒 · 56格');
    await db.saveSlot(boxUid: uid, row: 0, col: 6, set: {'qty': 81.0});

    await db.applyChanges({
      'cursor': 'hlc-3000',
      'has_more': false,
      'reset_required': false,
      'boxes': [],
      'cells': [
        {
          'box_uid': uid,
          'row': 0,
          'col': 6,
          'deleted': false,
          'cell': {
            'pn': '10K',
            'qty': 60,
            'note': '',
            'spec': '0805',
            'voltage': '50V',
          },
        },
      ],
      'parts': [],
      'pending': [],
      'bom': [],
    });
    final slot = await db.slotDetail(uid, 0, 6);
    expect(slot!.cell!.qty, 81);
  });

  test('盒子被删：它名下的格位一起清掉', () async {
    await db.applySnapshot(snapshotJson());
    final uid = await uidOf(db, '贴片元件盒 · 56格');
    await db.applyChanges({
      'cursor': 'hlc-4000',
      'has_more': false,
      'reset_required': false,
      'boxes': [
        {'uid': uid, 'deleted': true},
      ],
      'cells': [],
      'parts': [],
      'pending': [],
      'bom': [],
    });
    expect((await db.boxes()).map((b) => b.uid), isNot(contains(uid)));
    expect(await db.boxGrid(uid), isNull);
  });

  test('待入库本地增改删都进发件箱', () async {
    await db.applySnapshot(snapshotJson());
    final addIntent = await db.addPending(
      pn: '1K',
      qty: 30,
      spec: '0603',
      name: '贴片电阻',
    );
    var items = await db.pendingItems();
    expect(items.map((e) => e.pn), contains('1K-0603'));

    final updateIntent = await db.updatePending('1K-0603', qty: 25.0);
    items = await db.pendingItems();
    expect(items.firstWhere((e) => e.pn == '1K-0603').qty, 25);

    final deleteIntent = await db.removePending('1K-0603');
    expect((await db.pendingItems()).any((e) => e.pn == '1K-0603'), isFalse);

    final entries = await db.outbox();
    expect(
      entries.map((e) => e.intentId),
      containsAll([addIntent, updateIntent, deleteIntent]),
    );
    expect(
      entries.map((e) => e.kind),
      containsAll(['pending_add', 'pending_patch', 'pending_delete']),
    );
  });

  test('迁移：v1 库升级到 v2 只加索引，数据不动', () async {
    sqfliteFfiInit();
    databaseFactory = databaseFactoryFfi;
    final dir = await Directory.systemTemp.createTemp('stockloc_migrate');
    addTearDown(() => dir.delete(recursive: true));
    final path = p.join(dir.path, 'stockloc.db');

    final v1 = await LocalDatabase.open(path: path, version: 1);
    await v1.db.insert('boxes', {
      'uid': 'legacy-box',
      'name': '旧盒子',
      'rows': 1,
      'cols': 1,
    });
    final before = await v1.db.getVersion();
    expect(before, 1);
    await v1.close();

    final v2 = await LocalDatabase.open(path: path, version: 2);
    addTearDown(v2.close);
    expect(await v2.db.getVersion(), 2);
    final legacyBoxes = await v2.db.query('boxes');
    expect(legacyBoxes, hasLength(1));
    expect(legacyBoxes.single['name'], '旧盒子');
    final indexes = await v2.db.rawQuery('PRAGMA index_list(slots)');
    expect(
      indexes.map((row) => row['name']),
      containsAll(['idx_slots_label', 'idx_slots_note', 'idx_slots_box']),
    );
  });

  test('v5 数据库升级后旧盒子默认是散料', () async {
    final dir = await Directory.systemTemp.createTemp('stockloc_v5_migrate');
    addTearDown(() => dir.delete(recursive: true));
    final path = p.join(dir.path, 'stockloc.db');

    final old = await LocalDatabase.open(path: path, version: 5);
    await old.db.insert('boxes', {
      'uid': 'old-box',
      'name': '旧盒子',
      'rows': 1,
      'cols': 1,
    });
    await old.close();

    final upgraded = await LocalDatabase.open(path: path);
    addTearDown(upgraded.close);
    expect(await upgraded.db.getVersion(), 6);
    expect((await upgraded.boxes()).single.storageType, '散料');
  });

  test('cellLabel 与服务端 cell_label 一致（分区盒）', () {
    expect(cellLabel(0, 0, 8, 2), '1-1');
    expect(cellLabel(0, 3, 8, 2), '1-4');
    expect(cellLabel(0, 6, 8, 2), '2-3');
    expect(cellLabel(0, 7, 8, 2), '2-4');
    expect(cellLabel(1, 0, 8, 2), '1-5');
    expect(cellLabel(3, 5, 8, 2), '2-14');
    expect(cellLabel(0, 6, 14, 2), '1-7');
    expect(cellLabel(0, 0, 4, 1), '1');
    expect(cellLabel(1, 2, 4, 1), '7');
  });

  test('intent_id 每次都是新的，且长度/字符合法', () {
    final a = LocalDatabase.newIntentId();
    final b = LocalDatabase.newIntentId();
    expect(a, isNot(b));
    expect(RegExp(r'^[A-Za-z0-9._:-]{8,64}$').hasMatch(a), isTrue);
    expect(jsonDecode(jsonEncode({'id': a}))['id'], a);
  });
}
