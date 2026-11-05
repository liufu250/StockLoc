import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:path_provider_platform_interface/path_provider_platform_interface.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';
import 'package:stockloc_mobile/data/local_database.dart';
import 'package:stockloc_mobile/pages/weld_page.dart';
import 'package:stockloc_mobile/session.dart';
import 'package:stockloc_mobile/theme.dart';
import 'package:stockloc_mobile/widgets.dart';

import 'weld_fixtures.dart';

/// 测试跑不到 Android 的 path_provider 插件：把「复制到应用私有目录」走真实代码。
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

/// 拦住 `SystemChrome.setPreferredOrientations`，按调用顺序记下来。
class _OrientationLog {
  final List<List<String>> calls = [];

  void install() {
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(SystemChannels.platform, (call) async {
          if (call.method == 'SystemChrome.setPreferredOrientations') {
            calls.add([for (final v in (call.arguments as List)) '$v']);
          }
          return null;
        });
    addTearDown(
      () => TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(SystemChannels.platform, null),
    );
  }

  List<String>? get last => calls.isEmpty ? null : calls.last;
}

// 三态：自动 = 空数组（交还系统）；锁定横屏只给 landscapeLeft（系统方向锁也能强转）；
// 锁定竖屏只给 portraitUp。
const List<String> _auto = [];
const List<String> _landscape = ['DeviceOrientation.landscapeLeft'];
const List<String> _portrait = ['DeviceOrientation.portraitUp'];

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

/// 本地库/文件 IO 在 fake async 里不会自己回来，得配 runAsync + pump。
Future<void> _settleIo(WidgetTester tester, {int rounds = 14}) async {
  for (var i = 0; i < rounds; i++) {
    await tester.runAsync(
      () => Future<void>.delayed(const Duration(milliseconds: 30)),
    );
    // 带时长的 pump：假时钟要往前走，220ms 的二级进出场动画才会结束
    await tester.pump(const Duration(milliseconds: 30));
  }
  await tester.pump(const Duration(milliseconds: 260));
}

Future<void> _pump(
  WidgetTester tester,
  LocalDatabase db,
  String path, {
  Size size = const Size(420, 900),
}) async {
  tester.view.physicalSize = size;
  tester.view.devicePixelRatio = 1;
  addTearDown(() {
    tester.view.resetPhysicalSize();
    tester.view.resetDevicePixelRatio();
  });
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
  await _settleIo(tester);
  // 等板子真的打开（真实 IO），别靠固定轮数
  for (var i = 0; i < 60; i++) {
    if (find.byKey(const ValueKey('weld-board-area')).evaluate().isNotEmpty) {
      break;
    }
    await tester.runAsync(
      () => Future<void>.delayed(const Duration(milliseconds: 25)),
    );
    await tester.pump(const Duration(milliseconds: 25));
  }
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
    dir = await Directory.systemTemp.createTemp('weld_layout');
    final original = PathProviderPlatform.instance;
    PathProviderPlatform.instance = _FakePathProvider(dir.path);
    addTearDown(() => PathProviderPlatform.instance = original);
    html = File('${dir.path}/board.html')
      ..writeAsStringSync(
        jlcHtml(
          designators: [
            {'des': 'R1', 'lc_code': 'C1', 'ft_name': 'R0603', 'cm': '10K'},
            {'des': 'R2', 'lc_code': 'C1', 'ft_name': 'R0603', 'cm': '10K'},
          ],
          comps: {
            'C1': {'value': '10K', 'Manufacturer Part': 'WAF1002'},
          },
        ),
      );
  });

  tearDown(() async {
    await db.close();
    if (dir.existsSync()) dir.deleteSync(recursive: true);
  });

  testWidgets('竖屏：3D 在上占 45%，下面是分段控件 + 内容区', (tester) async {
    await _pump(tester, db, html.path, size: const Size(412, 915));

    final page = tester.getSize(find.byType(WeldPage));
    final board = tester.getRect(find.byKey(const ValueKey('weld-board-area')));
    // 贴边：从屏幕最上、最左开始，整宽，没有卡片内边距和圆角白边
    expect(board.top, 0);
    expect(board.left, 0);
    expect(board.width, page.width);
    expect(board.height / page.height, closeTo(0.45, 0.02));

    // 分段控件常驻在 3D 下方，内容区紧随其后
    final segment = tester.getRect(
      find.byKey(const ValueKey('weld-mode-segment')),
    );
    final content = tester.getRect(find.byKey(const ValueKey('weld-content')));
    expect(segment.top, greaterThanOrEqualTo(board.bottom));
    expect(content.top, greaterThanOrEqualTo(segment.bottom));
    expect(content.height, greaterThan(0));
    expect(find.byKey(const ValueKey('weld-recommend-box')), findsOneWidget);
  });

  testWidgets('竖屏 840x1900：仍是上下，3D 整宽', (tester) async {
    await _pump(tester, db, html.path, size: const Size(840, 1900));

    final board = tester.getRect(find.byKey(const ValueKey('weld-board-area')));
    final content = tester.getRect(find.byKey(const ValueKey('weld-content')));
    expect(board.bottom, lessThan(content.top));
    expect(board.width, 840);
  });

  testWidgets('横屏 1600x720：3D 在左、内容区在右，不重叠', (tester) async {
    await _pump(tester, db, html.path, size: const Size(1600, 720));

    final page = tester.getSize(find.byType(WeldPage));
    final board = tester.getRect(find.byKey(const ValueKey('weld-board-area')));
    final content = tester.getRect(find.byKey(const ValueKey('weld-content')));
    expect(board.right, lessThanOrEqualTo(content.left));
    expect(board.top, 0);
    expect(board.width, greaterThanOrEqualTo(480));
    expect(board.width, greaterThan(content.width));
    // 6:4，且 3D 垂直拉满（上下不留黑边）
    expect(board.width / page.width, closeTo(0.6, 0.01));
    expect(content.width / page.width, closeTo(0.4, 0.01));
    expect(board.height, page.height);
  });

  testWidgets('方向按钮三态：自动 → 横屏 → 竖屏 → 自动', (tester) async {
    final log = _OrientationLog()..install();
    await _pump(tester, db, html.path, size: const Size(420, 900));
    expect(log.calls, isEmpty, reason: '默认「自动」：不写死方向');

    await tester.tap(find.byTooltip('横屏显示'));
    await tester.pump();
    expect(log.last, _landscape);
    expect(find.byTooltip('竖屏显示'), findsOneWidget);

    await tester.tap(find.byTooltip('竖屏显示'));
    await tester.pump();
    expect(log.last, _portrait);
    expect(find.byTooltip('自动旋转'), findsOneWidget);

    await tester.tap(find.byTooltip('自动旋转'));
    await tester.pump();
    expect(log.last, _auto, reason: '空数组 = 交还给系统自动旋转');
    expect(find.byTooltip('横屏显示'), findsOneWidget);
  });

  testWidgets('离开焊接页交还系统方向（空数组，不是锁竖屏）', (tester) async {
    final log = _OrientationLog()..install();
    await _pump(tester, db, html.path);
    await tester.tap(find.byTooltip('横屏显示'));
    await tester.pump();
    expect(log.last, _landscape);

    await tester.pumpWidget(const SizedBox());
    expect(log.last, _auto);
  });

  testWidgets('板图胶囊：顶面 / 底面 两个按钮都在', (tester) async {
    await _pump(tester, db, html.path);
    expect(find.byTooltip('顶面'), findsOneWidget);
    expect(find.byTooltip('底面'), findsOneWidget);
  });

  testWidgets('横屏 + 全屏：板图铺满整个宽度，内容区收起', (tester) async {
    await _pump(tester, db, html.path, size: const Size(1600, 720));
    await tester.tap(find.byTooltip('板图全屏'));
    await tester.pump();

    final board = tester.getRect(find.byKey(const ValueKey('weld-board-area')));
    expect(board.width, greaterThan(1600 * 0.95));
    expect(find.byKey(const ValueKey('weld-content')), findsNothing);
  });

  testWidgets('进页面不自动转屏：旧版本存的 weld_landscape 也忽略', (tester) async {
    // 旧版本会记住横屏、进页面就转，用户按原坐标点哪里都没反应；现在一律按系统方向
    await tester.runAsync(() => db.setMetaValue('weld_landscape', '1'));
    final log = _OrientationLog()..install();
    await _pump(tester, db, html.path);
    expect(log.calls, isEmpty, reason: '进页面不该锁方向');
  });

  testWidgets('上次是竖屏：进页面不锁方向', (tester) async {
    await tester.runAsync(() => db.setMetaValue('weld_landscape', '0'));
    final log = _OrientationLog()..install();
    await _pump(tester, db, html.path);
    expect(log.calls, isEmpty);
  });

  testWidgets('3D 上只有小进度胶囊和右上角操作胶囊', (tester) async {
    await _pump(tester, db, html.path, size: const Size(412, 915));

    final board = tester.getRect(find.byKey(const ValueKey('weld-board-area')));
    final chip = tester.getRect(
      find.byKey(const ValueKey('weld-board-progress')),
    );
    expect(chip.width, 64);
    expect(chip.height, 26);
    expect(chip.left, closeTo(board.left + 8, 1));
    expect(chip.bottom, closeTo(board.bottom - 8, 1));
    // 进度：0 组已焊 / 1 组（这块板只有一行 BOM）
    expect(find.text('0/1'), findsOneWidget);

    // 右上角操作胶囊：3D / 横屏 / 刷新 / 全屏
    expect(find.text('3D'), findsOneWidget);
    expect(find.byTooltip('横屏显示'), findsOneWidget);
    expect(find.byTooltip('重新加载板图'), findsOneWidget);
    expect(find.byTooltip('板图全屏'), findsOneWidget);
  });
}
