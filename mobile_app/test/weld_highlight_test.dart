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

Future<void> _settleIo(WidgetTester tester, {int rounds = 14}) async {
  for (var i = 0; i < rounds; i++) {
    await tester.runAsync(
      () => Future<void>.delayed(const Duration(milliseconds: 30)),
    );
    await tester.pump(const Duration(milliseconds: 30));
  }
  await tester.pump(const Duration(milliseconds: 260));
}

/// 等断言链跑完：触发定时器 → 计数 →（必要时）200ms 重试 → 再计数。
Future<void> _assertSettle(WidgetTester tester) async {
  await tester.pump(const Duration(milliseconds: 320));
  for (var i = 0; i < 12; i++) {
    await tester.pump(const Duration(milliseconds: 50));
  }
}

/// 3D 回传通道：测试里用它模拟「页面点了一行 / 点了空白」。
late void Function(List<String> refs) boardTap;

/// 假板图：页面认为亮着的位号（真机上就是页面自己的选中行）。
late List<String> shown;

/// 断言里「计数」调用了几次（每个场景都应 ≤2）。
int countCalls = 0;

Future<void> _pump(WidgetTester tester, LocalDatabase db, String path) async {
  tester.view.physicalSize = const Size(412, 915);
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
            boardBuilder: (context, htmlPath, onRowTapped) {
              boardTap = onRowTapped;
              return const SizedBox.expand(
                key: ValueKey('fake-board'),
                child: ColoredBox(color: Color(0xFF10151F)),
              );
            },
          ),
        ),
      ),
    ),
  );
  await _settleIo(tester);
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
    weldFocusCount = 0;
    weldFocusRefs = const [];
    weldClearFocusCount = 0;
    weldTestBoardReady = true;
    shown = <String>[];
    countCalls = 0;
    weldTestHighlightCount = (refs) async {
      countCalls++;
      return refs.where(shown.contains).length;
    };
    weldTestFocusRefs = (refs) async {
      shown = List<String>.from(refs);
    };
    weldTestClearHighlight = () async {
      shown = <String>[];
    };

    db = await LocalDatabase.openInMemory();
    await db.db.insert('boxes', {
      'uid': 'box-a',
      'name': '电阻盒',
      'rows': 2,
      'cols': 4,
      'blocks': 1,
      'cell_w': 25.0,
      'cell_h': 22.0,
    });
    await db.db.insert('slots', {
      'box_uid': 'box-a',
      'row': 0,
      'col': 0,
      'label': 'A-1-1',
      'cell_number': 1,
      'pn': '10K',
      'qty': 12.0,
      'spec': '0603',
    });

    dir = await Directory.systemTemp.createTemp('weld_highlight');
    final original = PathProviderPlatform.instance;
    PathProviderPlatform.instance = _FakePathProvider(dir.path);
    addTearDown(() => PathProviderPlatform.instance = original);
    html = File('${dir.path}/board.html')
      ..writeAsStringSync(
        jlcHtml(
          designators: [
            {'des': 'R1', 'lc_code': 'C1', 'ft_name': 'R0603', 'cm': '10K'},
            {'des': 'R2', 'lc_code': 'C1', 'ft_name': 'R0603', 'cm': '10K'},
            {'des': 'C1', 'lc_code': 'C2', 'ft_name': 'C0603', 'cm': '100nF'},
          ],
          comps: {
            'C1': {'value': '10K', 'Manufacturer Part': 'WAF1002'},
            'C2': {'value': '100nF', 'Manufacturer Part': 'CL10B'},
          },
        ),
      );
  });

  tearDown(() async {
    weldTestBoardReady = false;
    weldTestHighlightCount = null;
    weldTestFocusRefs = null;
    weldTestClearHighlight = null;
    await db.close();
    if (dir.existsSync()) dir.deleteSync(recursive: true);
  });

  testWidgets('进推荐模式：先把真值推上去，页面亮着的就是这一组', (tester) async {
    await _pump(tester, db, html.path);

    // 推荐第一组 = R1/R2（10K）
    expect(weldFocusRefs, ['R1', 'R2']);
    expect(shown, ['R1', 'R2'], reason: '进页面就该亮着，不用等用户操作');
    expect(weldFocusCount, lessThanOrEqualTo(2), reason: '进页面最多推两次（打开 + 就绪）');
    expect(find.byKey(const ValueKey('weld-highlight-retry')), findsNothing);
  });

  testWidgets('页面把选中清空（回传空 refs）：自动补回来，≤2 次计数、1 次重推', (tester) async {
    await _pump(tester, db, html.path);
    final focusBefore = weldFocusCount;
    countCalls = 0;

    shown = <String>[]; // 页面自己把高亮弄丢了
    boardTap(const []);
    await _assertSettle(tester);

    expect(shown, ['R1', 'R2'], reason: '推荐组必须重新亮回来');
    expect(weldFocusCount - focusBefore, 1, reason: '一次 focus 就够，不要死循环');
    expect(countCalls, lessThanOrEqualTo(2), reason: '断言 + 1 次重试，最多数两回');
    expect(find.byKey(const ValueKey('weld-highlight-retry')), findsNothing);
  });

  testWidgets('屏幕尺寸变化（旋转/WebView 尺寸变）：300ms 后补高亮', (tester) async {
    await _pump(tester, db, html.path);
    final focusBefore = weldFocusCount;
    countCalls = 0;

    shown = <String>[];
    tester.view.physicalSize = const Size(915, 412);
    await tester.pump();
    await _assertSettle(tester);

    expect(shown, ['R1', 'R2'], reason: 'resize 后高亮要自己回来');
    expect(weldFocusCount - focusBefore, 1);
    expect(countCalls, lessThanOrEqualTo(2));
  });

  testWidgets('从后台回到前台（resumed）：补高亮', (tester) async {
    await _pump(tester, db, html.path);
    final focusBefore = weldFocusCount;
    countCalls = 0;

    shown = <String>[];
    final message = const StringCodec().encodeMessage(
      'AppLifecycleState.resumed',
    );
    await tester.binding.defaultBinaryMessenger.handlePlatformMessage(
      'flutter/lifecycle',
      message,
      (_) {},
    );
    await _assertSettle(tester);

    expect(shown, ['R1', 'R2'], reason: '回前台后高亮要还在');
    expect(weldFocusCount - focusBefore, 1);
    expect(countCalls, lessThanOrEqualTo(2));
  });

  testWidgets('推进到下一组：先换真值再点亮，不会停在旧组', (tester) async {
    await _pump(tester, db, html.path);
    expect(shown, ['R1', 'R2']);

    await tester.tap(find.text('完成，下一个'));
    await _settleIo(tester, rounds: 10);
    await _assertSettle(tester);

    expect(shown, ['C1'], reason: '新的推荐组是 100nF（C1）');
    expect(weldFocusRefs, ['C1']);
    expect(find.text('100nF'), findsWidgets);
  });

  testWidgets('重试后仍不行：顶部出现「高亮失败，点此重试」，点了会再断言', (tester) async {
    // 页面永远说自己一颗都没亮
    weldTestHighlightCount = (refs) async {
      countCalls++;
      return 0;
    };
    weldTestFocusRefs = (refs) async {};
    await _pump(tester, db, html.path);

    shown = <String>[];
    countCalls = 0;
    boardTap(const []);
    await _assertSettle(tester);

    expect(find.byKey(const ValueKey('weld-highlight-retry')), findsOneWidget);
    expect(find.text('高亮失败，点此重试'), findsOneWidget);
    expect(countCalls, lessThanOrEqualTo(2), reason: '一次断言最多数两回');

    final callsBefore = countCalls;
    await tester.tap(find.text('高亮失败，点此重试'));
    await _assertSettle(tester);
    expect(countCalls, greaterThan(callsBefore), reason: '点一下要重新断言');
    expect(find.text('高亮失败，点此重试'), findsOneWidget, reason: '还是失败就不许装没事');
  });
}
