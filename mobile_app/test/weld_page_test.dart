import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:path_provider_platform_interface/path_provider_platform_interface.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';
import 'package:stockloc_mobile/data/local_database.dart';
import 'package:stockloc_mobile/pages/weld_page.dart';
import 'package:stockloc_mobile/session.dart';
import 'package:stockloc_mobile/theme.dart';
import 'package:stockloc_mobile/widgets.dart';

import 'weld_fixtures.dart';

/// 测试跑不到 Android 的 path_provider 插件，替换平台实现让
/// 「把 HTML 复制到应用私有目录」走真实代码。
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

Future<void> _insertBox(LocalDatabase db) async {
  await db.db.insert('boxes', {
    'uid': 'box-a',
    'name': '电阻盒',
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
}

/// flutter_test 跑在 fake async 里：本地库/文件 IO 必须放到 runAsync 里跑，
/// 否则 `_boot` 里的 await 永远不会回来。
Future<void> _settleIo(WidgetTester tester, {int rounds = 8}) async {
  for (var i = 0; i < rounds; i++) {
    await tester.runAsync(
      () => Future<void>.delayed(const Duration(milliseconds: 40)),
    );
    await tester.pump();
  }
}

Future<void> _pumpPage(
  WidgetTester tester,
  LocalDatabase db,
  String path,
) async {
  final app = AppState()..booting = false;
  app.database = db;
  await tester.pumpWidget(
    AppScope(
      state: app,
      child: MaterialApp(
        theme: buildAppTheme(),
        home: Scaffold(
          body: WeldPage(
            initialBoardPath: path,
            boardBuilder: (context, htmlPath, onRowTapped) =>
                const SizedBox.expand(
                  key: ValueKey('fake-board'),
                  child: ColoredBox(color: Color(0xFF10151F)),
                ),
          ),
        ),
      ),
    ),
  );
  await _settleIo(tester, rounds: 12);
}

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
    await _insertBox(db);
    dir = await Directory.systemTemp.createTemp('weld_page');
    final original = PathProviderPlatform.instance;
    PathProviderPlatform.instance = _FakePathProvider(dir.path);
    addTearDown(() => PathProviderPlatform.instance = original);
    html = File('${dir.path}/board.html')
      ..writeAsStringSync(
        jlcHtml(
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
        ),
      );
  });

  tearDown(() async {
    await db.close();
    if (dir.existsSync()) dir.deleteSync(recursive: true);
  });

  testWidgets('加载板子：进度、板图占位、两条 BOM 行', (tester) async {
    await _pumpPage(tester, db, html.path);
    expect(find.byKey(const ValueKey('fake-board')), findsOneWidget);
    expect(find.text('已焊 0 / 总 2'), findsOneWidget);
    expect(find.text('R1 R2 R3'), findsOneWidget);
    expect(find.text('U1'), findsOneWidget);
    expect(find.byType(Checkbox), findsNWidgets(2));
  });

  testWidgets('搜索位号/参数/型号；筛选未焊/已匹配', (tester) async {
    await _pumpPage(tester, db, html.path);

    await tester.enterText(find.byType(TextField), 'nomatch');
    await tester.pump();
    expect(find.text('R1 R2 R3'), findsNothing);
    expect(find.text('U1'), findsOneWidget);

    await tester.enterText(find.byType(TextField), '');
    await tester.pump();
    expect(find.text('R1 R2 R3'), findsOneWidget);

    await tester.tap(find.text('未匹配'));
    await tester.pump();
    expect(find.text('U1'), findsOneWidget);
    expect(find.text('R1 R2 R3'), findsNothing);

    await tester.tap(find.text('已匹配'));
    await tester.pump();
    expect(find.text('R1 R2 R3'), findsOneWidget);
    expect(find.text('U1'), findsNothing);
  });

  testWidgets('推荐顺序：分组头 + 组内排序，未匹配行也在自己的秩里', (tester) async {
    // 再加一行 0402，验证小件排在最前
    final withSmall = File('${dir.path}/board2.html')
      ..writeAsStringSync(
        jlcHtml(
          designators: [
            {'des': 'R1', 'lc_code': 'C1', 'ft_name': 'R0603', 'cm': '10K'},
            {'des': 'U1', 'lc_code': 'C2', 'ft_name': 'SOP-8', 'cm': 'NOMATCH'},
            {'des': 'C9', 'lc_code': 'C3', 'ft_name': 'C0402', 'cm': '1uF'},
          ],
          comps: {
            'C1': {'value': '10K', 'Manufacturer Part': 'WAF1002'},
            'C2': {'value': 'NOMATCH', 'Manufacturer Part': 'NOMATCH'},
            'C3': {'value': '1uF', 'Manufacturer Part': 'SOME'},
          },
        ),
      );
    await _pumpPage(tester, db, withSmall.path);
    await tester.tap(find.text('推荐顺序'));
    await tester.pump();

    expect(find.textContaining('小封装优先'), findsOneWidget);
    expect(find.text('0402 · 1 颗'), findsOneWidget);
    expect(find.text('0603 · 1 颗'), findsOneWidget);
    // 第三组在折叠区外，滚一下才建出来
    await tester.drag(
      find.byWidgetPredicate(
        (widget) =>
            widget is ListView && widget.scrollDirection == Axis.vertical,
      ),
      const Offset(0, -260),
    );
    await tester.pump();
    expect(find.text('中等 IC · 1 颗'), findsOneWidget);
  });
}
