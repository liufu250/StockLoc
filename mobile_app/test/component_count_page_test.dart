// 拍照数个数的界面回归：页面骨架、格位右上角的入口、空格位置灰。
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';
import 'package:stockloc_mobile/data/local_database.dart';
import 'package:stockloc_mobile/pages/component_count_page.dart';
import 'package:stockloc_mobile/pages/slot_page.dart';
import 'package:stockloc_mobile/session.dart';
import 'package:stockloc_mobile/theme.dart';
import 'package:stockloc_mobile/widgets.dart';

import 'fixtures/snapshot_data.dart';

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

  testWidgets('没拍照时只给相机/相册和要点，不显示填入数量', (tester) async {
    final (state, db) = await boot();
    addTearDown(db.close);
    addTearDown(state.dispose);

    await tester.pumpWidget(_host(state, const ComponentCountPage(pn: '10K')));
    await tester.pumpAndSettle();

    expect(find.text('数个数 · 10K'), findsOneWidget);
    expect(find.text('拍照'), findsOneWidget);
    expect(find.text('相册'), findsOneWidget);
    expect(find.text('拍摄要点'), findsOneWidget);
    expect(find.textContaining('填入数量'), findsNothing);
    // 没配 AI、没联网也能进来，说明这条链路不依赖电脑。
    expect(find.textContaining('无法识别'), findsNothing);
  });

  testWidgets('格位右上角有拍照数个数：有料可点，点开是数个数页', (tester) async {
    final (state, db) = await boot();
    addTearDown(db.close);
    addTearDown(state.dispose);
    final uid = (await db.boxes())
        .firstWhere((box) => box.name == '贴片元件盒 · 56格')
        .uid;

    await tester.pumpWidget(
      _host(state, SlotPage(boxUid: uid, row: 0, col: 6, label: '2-3')),
    );
    await tester.pumpAndSettle();

    final camera = find.widgetWithIcon(IconButton, Icons.photo_camera_outlined);
    expect(camera, findsOneWidget);
    expect(tester.widget<IconButton>(camera).onPressed, isNotNull);

    await tester.tap(camera);
    await tester.pumpAndSettle();

    expect(find.text('数个数 · 10K'), findsOneWidget);
    expect(find.text('拍照'), findsOneWidget);
  });

  testWidgets('空格位的相机按钮置灰', (tester) async {
    final (state, db) = await boot();
    addTearDown(db.close);
    addTearDown(state.dispose);
    final uid = (await db.boxes())
        .firstWhere((box) => box.name == '贴片元件盒 · 56格')
        .uid;

    await tester.pumpWidget(
      _host(state, SlotPage(boxUid: uid, row: 1, col: 1)),
    );
    await tester.pumpAndSettle();

    final camera = find.widgetWithIcon(IconButton, Icons.photo_camera_outlined);
    expect(camera, findsOneWidget);
    expect(tester.widget<IconButton>(camera).onPressed, isNull);
  });
}
