import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:path_provider_platform_interface/path_provider_platform_interface.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';
import 'package:stockloc_mobile/data/local_database.dart';
import 'package:stockloc_mobile/pages/home_page.dart';
import 'package:stockloc_mobile/pages/weld_page.dart';
import 'package:stockloc_mobile/session.dart';
import 'package:stockloc_mobile/theme.dart';
import 'package:stockloc_mobile/widgets.dart';

class _FakePathProvider extends PathProviderPlatform {
  _FakePathProvider(this.root);
  final String root;
  @override
  Future<String?> getApplicationSupportPath() async => root;
  @override
  Future<String?> getApplicationDocumentsPath() async => root;
  @override
  Future<String?> getApplicationCachePath() async => root;
  @override
  Future<String?> getTemporaryPath() async => root;
  @override
  Future<String?> getLibraryPath() async => root;
  @override
  Future<String?> getDownloadsPath() async => root;
}

Future<void> _settleIo(WidgetTester tester, {int rounds = 12}) async {
  for (var i = 0; i < rounds; i++) {
    await tester.runAsync(
      () => Future<void>.delayed(const Duration(milliseconds: 25)),
    );
    await tester.pump();
  }
}

void main() {
  setUpAll(() {
    sqfliteFfiInit();
    databaseFactory = databaseFactoryFfi;
  });

  late LocalDatabase db;
  late Directory dir;

  setUp(() async {
    db = await LocalDatabase.openInMemory();
    await db.db.delete('slots');
    await db.db.delete('boxes');
    await db.db.insert('boxes', {
      'uid': 'box-a',
      'name': '元件盒 A',
      'rows': 1,
      'cols': 4,
      'blocks': 1,
      'cell_w': 25.0,
      'cell_h': 22.0,
    });
    await db.db.insert('slots', {
      'box_uid': 'box-a',
      'row': 0,
      'col': 0,
      'label': '1-1',
      'cell_number': 1,
      'pn': '10K',
      'qty': 10.0,
      'spec': '0603',
    });
    dir = await Directory.systemTemp.createTemp('home_nav');
    final original = PathProviderPlatform.instance;
    PathProviderPlatform.instance = _FakePathProvider(dir.path);
    addTearDown(() => PathProviderPlatform.instance = original);
  });

  tearDown(() async {
    await db.close();
    if (dir.existsSync()) dir.deleteSync(recursive: true);
  });

  testWidgets('竖屏只有底部页签，横屏只有左侧栏（宽 88）', (tester) async {
    tester.view.devicePixelRatio = 1;
    tester.view.physicalSize = const Size(412, 915);
    addTearDown(() {
      tester.view.resetPhysicalSize();
      tester.view.resetDevicePixelRatio();
    });

    final app = AppState()..booting = false;
    app.database = db;
    await tester.pumpWidget(
      AppScope(
        state: app,
        child: MaterialApp(theme: buildAppTheme(), home: const HomeShell()),
      ),
    );
    await _settleIo(tester);

    // 竖屏：导航只出现在底部
    expect(find.byKey(const ValueKey('home-tabbar')), findsOneWidget);
    expect(find.byKey(const ValueKey('home-rail')), findsNothing);
    expect(find.text('库位管家'), findsOneWidget);

    // 横屏：导航只在左侧栏
    tester.view.physicalSize = const Size(915, 412);
    await tester.pump();
    await _settleIo(tester);

    expect(find.byKey(const ValueKey('home-rail')), findsOneWidget);
    expect(find.byKey(const ValueKey('home-tabbar')), findsNothing);
    expect(
      tester.getSize(find.byKey(const ValueKey('home-rail'))).width,
      closeTo(88, 4),
    );
    expect(
      tester.getRect(find.byKey(const ValueKey('home-content'))).left,
      closeTo(88, 2),
    );

    // 左栏切页签
    await tester.tap(find.text('焊接'));
    await tester.pump();
    await _settleIo(tester);
    expect(find.byType(WeldPage), findsOneWidget);
  });
}
