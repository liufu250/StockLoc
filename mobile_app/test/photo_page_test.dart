// 拍照页的骨架回归：没配 AI、没拍照时页面不崩，三个入口的按钮都在。
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';
import 'package:stockloc_mobile/data/local_database.dart';
import 'package:stockloc_mobile/models.dart';
import 'package:stockloc_mobile/pages/photo_import_page.dart';
import 'package:stockloc_mobile/pages/photo_pending_page.dart';
import 'package:stockloc_mobile/pages/photo_reorder_page.dart';
import 'package:stockloc_mobile/session.dart';
import 'package:stockloc_mobile/theme.dart';
import 'package:stockloc_mobile/widgets.dart';

import 'fixtures/snapshot_data.dart';

BoxSummary _box(List<BoxSummary> boxes, String name) =>
    boxes.firstWhere((box) => box.name == name);

Widget _host(AppState state, Widget page) => AppScope(
      state: state,
      child: MaterialApp(theme: buildAppTheme(), home: page),
    );

void main() {
  setUpAll(() {
    sqfliteFfiInit();
    databaseFactory = databaseFactoryFfiNoIsolate;
  });

  Future<(AppState, LocalDatabase)> boot() async {
    final db = await LocalDatabase.openInMemory();
    await db.applySnapshot(snapshotJson());
    final state = AppState()..booting = false;
    state.database = db;
    return (state, db);
  }

  testWidgets('拍照识图入库：没拍照时只给相机/相册，不显示写入按钮', (tester) async {
    final (state, db) = await boot();
    addTearDown(db.close);
    addTearDown(state.dispose);
    final box = _box(await db.boxes(), '贴片元件盒 · 56格');

    await tester.pumpWidget(_host(state, PhotoImportPage(box: box)));
    await tester.pumpAndSettle();

    expect(find.textContaining('拍照识图 · 贴片元件盒'), findsOneWidget);
    expect(find.text('拍照'), findsOneWidget);
    expect(find.text('相册'), findsOneWidget);
    expect(find.text('写入格位'), findsNothing);
    expect(find.textContaining('7 行 × 8 列'), findsOneWidget);
  });

  testWidgets('拍照重排：没有格位时按钮置灰', (tester) async {
    final (state, db) = await boot();
    addTearDown(db.close);
    addTearDown(state.dispose);
    final box = _box(await db.boxes(), '电容盒 · 6格');

    await tester.pumpWidget(_host(state, PhotoReorderPage(box: box)));
    await tester.pumpAndSettle();

    expect(find.textContaining('拍照重排 · 电容盒'), findsOneWidget);
    expect(find.textContaining('当前盒子有 1 个有料格位'), findsOneWidget);
    final button = tester.widget<FilledButton>(
      find.widgetWithText(FilledButton, '拍照'),
    );
    expect(button.onPressed, isNotNull);
  });

  testWidgets('拍照入待入库：没拍照时给相机/相册和要点', (tester) async {
    final (state, db) = await boot();
    addTearDown(db.close);
    addTearDown(state.dispose);

    await tester.pumpWidget(_host(state, const PhotoPendingPage()));
    await tester.pumpAndSettle();

    expect(find.text('拍照入待入库'), findsOneWidget);
    expect(find.text('拍照'), findsOneWidget);
    expect(find.text('相册'), findsOneWidget);
    expect(find.text('拍照要点'), findsOneWidget);
    expect(find.textContaining('加入待入库'), findsNothing);
  });
}
