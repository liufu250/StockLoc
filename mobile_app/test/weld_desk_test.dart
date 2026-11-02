import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';
import 'package:stockloc_mobile/data/local_database.dart';
import 'package:stockloc_mobile/weld/weld_bom.dart';
import 'package:stockloc_mobile/weld/weld_match.dart';
import 'package:stockloc_mobile/weld/weld_store.dart';

import 'weld_fixtures.dart';

Future<void> insertBox(
  LocalDatabase db, {
  required String uid,
  required String name,
  int rows = 1,
  int cols = 4,
}) async {
  await db.db.insert('boxes', {
    'uid': uid,
    'name': name,
    'rows': rows,
    'cols': cols,
    'blocks': 1,
    'cell_w': 25.0,
    'cell_h': 22.0,
  });
}

Future<void> insertSlot(
  LocalDatabase db, {
  required String uid,
  required String name,
  required String pn,
  required double? qty,
  required String spec,
  int row = 0,
  int col = 0,
  String label = '1',
}) async {
  await db.db.insert('slots', {
    'box_uid': uid,
    'row': row,
    'col': col,
    'label': label,
    'cell_number': row * 10 + col + 1,
    'pn': pn,
    'qty': qty,
    'spec': spec,
  });
}

Future<double?> qtyOf(LocalDatabase db, String box, int row, int col) async {
  final rows = await db.db.query(
    'slots',
    columns: ['qty'],
    where: 'box_uid = ? AND row = ? AND col = ?',
    whereArgs: [box, row, col],
  );
  if (rows.isEmpty) return null;
  return (rows.first['qty'] as num?)?.toDouble();
}

WeldSlot slotOf(WeldDesk desk, {String box = 'box-a'}) => desk.rows
    .firstWhere((item) => item.matched)
    .slots
    .firstWhere((slot) => slot.boxUid == box);

String bomHtml() => jlcHtml(
  designators: [
    {'des': 'R1', 'lc_code': 'C1', 'ft_name': 'R0603', 'cm': '10K'},
    {'des': 'R2', 'lc_code': 'C1', 'ft_name': 'R0603', 'cm': '10K'},
    {'des': 'R3', 'lc_code': 'C1', 'ft_name': 'R0603', 'cm': '10K'},
    {'des': 'U1', 'lc_code': 'C2', 'ft_name': 'SOP-8', 'cm': 'NOMATCH'},
  ],
  comps: {
    'C1': {'value': '10K', 'Manufacturer Part': 'WAF1002'},
    'C2': {'value': 'NOMATCH', 'Manufacturer Part': 'NOMATCH'},
  },
);

void main() {
  setUpAll(() {
    sqfliteFfiInit();
    databaseFactory = databaseFactoryFfi;
  });

  late LocalDatabase db;
  late Directory dir;
  late File html;

  setUp(() async {
    db = await LocalDatabase.openInMemory();
    dir = await Directory.systemTemp.createTemp('weld_desk');
    html = File('${dir.path}/board.html')..writeAsStringSync(bomHtml());
    await insertBox(db, uid: 'box-a', name: '电阻盒');
    await insertBox(db, uid: 'box-b', name: '备用盒');
    await insertSlot(
      db,
      uid: 'box-a',
      name: '电阻盒',
      pn: '10K',
      qty: 10,
      spec: '0603',
      label: '1-1',
    );
    await insertSlot(
      db,
      uid: 'box-b',
      name: '备用盒',
      pn: '10K',
      qty: 5,
      spec: '0603',
      label: '2-1',
    );
  });

  tearDown(() async {
    await db.close();
    if (dir.existsSync()) dir.deleteSync(recursive: true);
  });

  test('勾选 = 已焊 + 扣这一行用量（走本地库 + 发件箱）', () async {
    final desk = WeldDesk(db: db, storageDir: dir);
    expect(await desk.openHtml(html.path), isTrue, reason: desk.error);

    expect(desk.board!.total, 2);
    final row = desk.rows.firstWhere((item) => item.matched);
    final slot = row.slots.firstWhere((item) => item.boxUid == 'box-a');
    expect(slot.pn, '10K');
    final message = await desk.toggle(row, slot: slot, checked: true);
    expect(message, contains('扣库存 3'));

    expect(await qtyOf(db, 'box-a', 0, 0), 7);
    expect(desk.done, 1);
    expect(desk.isDone(row), isTrue);
    final outbox = await db.outbox();
    expect(outbox, hasLength(1));
    expect(outbox.single.kind, 'cell_patch');
    expect(outbox.single.payload, contains('焊接扣减'));
    expect(outbox.single.payload, contains('"qty":7'));
  });

  test('重开同一块板：恢复勾选但不重复扣库存', () async {
    final desk = WeldDesk(db: db, storageDir: dir);
    await desk.openHtml(html.path);
    await desk.toggle(
      desk.rows.firstWhere((item) => item.matched),
      slot: slotOf(desk),
      checked: true,
    );
    expect(await qtyOf(db, 'box-a', 0, 0), 7);
    final beforeOutbox = (await db.outbox()).length;

    final again = WeldDesk(db: db, storageDir: dir);
    await again.openHtml(html.path);
    expect(again.picked, hasLength(1));
    expect(again.loadNote, contains('已恢复 1 项库位勾选'));
    expect(await qtyOf(db, 'box-a', 0, 0), 7);
    expect(
      (await db.outbox()).length,
      beforeOutbox,
      reason: '恢复只是读记录，不能再写库存/发件箱',
    );

    // 取消勾选把数量还回去
    final restored = await again.toggle(
      again.rows.firstWhere((item) => item.matched),
      slot: slotOf(again),
      checked: false,
    );
    expect(restored, contains('恢复'));
    expect(await qtyOf(db, 'box-a', 0, 0), 10);
    expect(again.done, 0);
  });

  test('数量对不上（别处改过库存）时跳过恢复，不覆盖', () async {
    final desk = WeldDesk(db: db, storageDir: dir);
    await desk.openHtml(html.path);
    await desk.toggle(
      desk.rows.firstWhere((item) => item.matched),
      slot: slotOf(desk),
      checked: true,
    );
    await db.saveSlot(
      boxUid: 'box-a',
      row: 0,
      col: 0,
      set: const {'qty': 5.0},
      action: '模拟别处改库存',
    );

    final again = WeldDesk(db: db, storageDir: dir);
    await again.openHtml(html.path);
    expect(again.picked, isEmpty);
    expect(again.loadNote, contains('跳过'));
    expect(await qtyOf(db, 'box-a', 0, 0), 5);
  });

  test('库存不够就扣成负数（允许负库存）', () async {
    await db.saveSlot(
      boxUid: 'box-a',
      row: 0,
      col: 0,
      set: const {'qty': 1.0},
      action: '准备库存',
    );
    final desk = WeldDesk(db: db, storageDir: dir);
    await desk.openHtml(html.path);
    await desk.toggle(
      desk.rows.firstWhere((item) => item.matched),
      slot: slotOf(desk),
      checked: true,
    );
    expect(await qtyOf(db, 'box-a', 0, 0), -2);
  });

  test('未匹配的行只有已焊标记，不碰库存、不发请求', () async {
    final desk = WeldDesk(db: db, storageDir: dir);
    await desk.openHtml(html.path);
    final unmatched = desk.rows.firstWhere((item) => !item.matched);
    expect(
      desk.rows.firstWhere((item) => item.matched).row.refs,
      contains('R1'),
    );

    await desk.toggle(unmatched, checked: true);
    expect(desk.isDone(unmatched), isTrue);
    expect(await db.outbox(), isEmpty);
    expect(await qtyOf(db, 'box-a', 0, 0), 10);

    await desk.toggle(unmatched, checked: false);
    expect(desk.isDone(unmatched), isFalse);
  });

  test('同一行改认另一个库位：先恢复旧库位再扣新的', () async {
    final desk = WeldDesk(db: db, storageDir: dir);
    await desk.openHtml(html.path);
    final row = desk.rows.firstWhere((item) => item.matched);
    expect(row.slots, hasLength(2));

    final first = row.slots.firstWhere((slot) => slot.boxUid == 'box-a');
    final second = row.slots.firstWhere((slot) => slot.boxUid == 'box-b');
    await desk.toggle(row, slot: first, checked: true);
    expect(await qtyOf(db, 'box-a', 0, 0), 7);
    expect(await qtyOf(db, 'box-b', 0, 0), 5);

    await desk.toggle(row, slot: second, checked: true);
    expect(await qtyOf(db, 'box-a', 0, 0), 10, reason: '旧库位恢复');
    expect(await qtyOf(db, 'box-b', 0, 0), 2, reason: '新库位扣 3');
    expect(desk.picked, hasLength(1));
  });

  test('开始下一块板：清空勾选，库存保持已扣', () async {
    final desk = WeldDesk(db: db, storageDir: dir);
    await desk.openHtml(html.path);
    await desk.toggle(
      desk.rows.firstWhere((item) => item.matched),
      slot: slotOf(desk),
      checked: true,
    );
    final used = await desk.startNextBoard();
    expect(used, 3);
    expect(desk.done, 0);
    expect(await qtyOf(db, 'box-a', 0, 0), 7);

    final again = WeldDesk(db: db, storageDir: dir);
    await again.openHtml(html.path);
    expect(again.picked, isEmpty);
    expect(await qtyOf(db, 'box-a', 0, 0), 7);
  });

  test('最近打开的板子记下来，「换板」能回来', () async {
    final desk = WeldDesk(db: db, storageDir: dir);
    await desk.openHtml(html.path);
    await desk.loadRecent();
    expect(desk.recent, hasLength(1));
    expect(desk.recent.single.title, 'PCB-T');
    expect(desk.recent.single.rows, 2);
    expect(File(desk.recent.single.path).existsSync(), isTrue);
    expect(desk.recent.single.path, isNot(html.path), reason: '复制到应用目录');

    // 原文件没了也能从私有副本打开
    html.deleteSync();
    final again = WeldDesk(db: db, storageDir: dir);
    await again.loadRecent();
    expect(await again.openRecent(again.recent.single), isTrue);
    expect(again.board!.total, 2);
  });

  test('取消勾选时库存未知也恢复成未知，不会凭空变成数字', () async {
    await db.db.update(
      'slots',
      {'qty': null},
      where: 'box_uid = ? AND row = ? AND col = ?',
      whereArgs: ['box-a', 0, 0],
    );
    final desk = WeldDesk(db: db, storageDir: dir);
    await desk.openHtml(html.path);
    final row = desk.rows.firstWhere((item) => item.matched);
    await desk.toggle(row, slot: slotOf(desk), checked: true);
    expect(await qtyOf(db, 'box-a', 0, 0), -3, reason: '未知按 0 扣');
    await desk.toggle(row, slot: slotOf(desk), checked: false);
    expect(await qtyOf(db, 'box-a', 0, 0), isNull);
  });

  test('importing 不存在的文件给中文错误，不崩', () async {
    final desk = WeldDesk(db: db, storageDir: dir);
    final ok = await desk.openHtml('${dir.path}/nope.html');
    expect(ok, isFalse);
    expect(desk.error, isNotNull);
    expect(desk.board, isNull);
  });

  test('行 hash / 板子 hash 在导入后稳定', () async {
    final desk = WeldDesk(db: db, storageDir: dir);
    await desk.openHtml(html.path);
    final keys = desk.board!.rows.map((row) => row.key).toList();
    final boardKey = desk.board!.key;
    final again = WeldDesk(db: db, storageDir: dir);
    await again.openHtml(html.path);
    expect(again.board!.rows.map((row) => row.key).toList(), keys);
    expect(again.board!.key, boardKey);
    expect(WeldBomRow(topRefs: const ['R1']).key, hasLength(16));
  });
}
