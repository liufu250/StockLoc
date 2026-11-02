import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';
import 'package:stockloc_mobile/data/local_database.dart';
import 'package:stockloc_mobile/pages/slot_page.dart';
import 'package:stockloc_mobile/session.dart';
import 'package:stockloc_mobile/theme.dart';
import 'package:stockloc_mobile/widgets.dart';

import 'fixtures/snapshot_data.dart';

void main() {
  setUpAll(() {
    sqfliteFfiInit();
    databaseFactory = databaseFactoryFfiNoIsolate;
  });

  testWidgets('离线打开格位、改数量并保存：本地立刻生效 + 发件箱 1 条', (tester) async {
    final db = await LocalDatabase.openInMemory();
    addTearDown(db.close);
    await db.applySnapshot(snapshotJson());
    final uid = (await db.boxes())
        .firstWhere((box) => box.name == '贴片元件盒 · 56格')
        .uid;
    await db.cacheSlotBase(uid, 0, 6, {
      'pn': 'h-pn',
      'qty': 'h-qty',
      'note': null,
      'spec': null,
      'voltage': null,
      '*': null,
    });

    final state = AppState()..booting = false;
    state.database = db;
    // 没有 api / sync：完全断网。

    await tester.pumpWidget(
      AppScope(
        state: state,
        child: MaterialApp(
          theme: buildAppTheme(),
          home: SlotPage(boxUid: uid, row: 0, col: 6, label: '2-3'),
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('10K'), findsWidgets);
    expect(find.text('100'), findsWidgets);
    expect(find.textContaining('离线：修改先存到本机'), findsOneWidget);

    await tester.tap(find.text('编辑这一格'));
    await tester.pumpAndSettle();

    // 第 2 个输入框是数量（第 1 个是料号）。
    final qtyField = find.byType(TextField).at(1);
    await tester.enterText(qtyField, '80');
    await tester.ensureVisible(find.text('保存到本机'));
    await tester.tap(find.text('保存到本机'));
    await tester.pumpAndSettle();

    final detail = await db.slotDetail(uid, 0, 6);
    expect(detail!.cell!.qty, 80);
    expect((await db.outbox()).single.kind, 'cell_patch');
    expect(find.text('80'), findsWidgets);
    expect(find.textContaining('已保存到本机'), findsOneWidget);

    state.dispose();
  });

  testWidgets('离线清空格位：本地变空 + DELETE 进发件箱', (tester) async {
    final db = await LocalDatabase.openInMemory();
    addTearDown(db.close);
    await db.applySnapshot(snapshotJson());
    final uid = (await db.boxes())
        .firstWhere((box) => box.name == '贴片元件盒 · 56格')
        .uid;

    final state = AppState()..booting = false;
    state.database = db;

    await tester.pumpWidget(
      AppScope(
        state: state,
        child: MaterialApp(
          theme: buildAppTheme(),
          home: SlotPage(boxUid: uid, row: 0, col: 6, label: '2-3'),
        ),
      ),
    );
    await tester.pumpAndSettle();

    await tester.tap(find.text('清空'));
    await tester.pumpAndSettle();
    await tester.tap(find.widgetWithText(TextButton, '清空'));
    await tester.pumpAndSettle();

    expect((await db.slotDetail(uid, 0, 6))!.isEmpty, isTrue);
    expect((await db.outbox()).single.kind, 'cell_delete');

    state.dispose();
  });
}
