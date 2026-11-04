import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:path_provider_platform_interface/path_provider_platform_interface.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';
import 'package:stockloc_mobile/api.dart';
import 'package:stockloc_mobile/data/local_database.dart';
import 'package:stockloc_mobile/haptics.dart';
import 'package:stockloc_mobile/pages/weld_page.dart';
import 'package:stockloc_mobile/session.dart';
import 'package:stockloc_mobile/theme.dart';
import 'package:stockloc_mobile/widgets.dart';

import 'weld_fixtures.dart';

/// 假电脑：`/api/weld/exports` 回列表，文件按块慢慢吐（每块 400ms），
/// 好在下载过程中停下来看进度条。
class _SlowPcClient extends http.BaseClient {
  _SlowPcClient({required this.name, required this.body, this.chunk = 700});

  final String name;
  final List<int> body;
  final int chunk;

  @override
  Future<http.StreamedResponse> send(http.BaseRequest request) async {
    if (request.url.path == '/api/weld/exports') {
      final payload = utf8.encode(jsonEncode({
        'exports': [
          {'name': name, 'size': body.length},
        ],
      }));
      return http.StreamedResponse(
        Stream<List<int>>.value(payload),
        200,
        contentLength: payload.length,
        request: request,
      );
    }
    final controller = StreamController<List<int>>();
    () async {
      for (var i = 0; i < body.length; i += chunk) {
        controller.add(body.sublist(i, i + chunk > body.length ? body.length : i + chunk));
        await Future<void>.delayed(const Duration(milliseconds: 400));
      }
      await controller.close();
    }();
    return http.StreamedResponse(
      controller.stream,
      200,
      contentLength: body.length,
      request: request,
    );
  }
}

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
    // 带时长的 pump：假时钟要往前走，220ms 的二级进出场动画才会结束
    await tester.pump(const Duration(milliseconds: 40));
  }
  await tester.pump(const Duration(milliseconds: 260));
}

/// 3D 回传通道：测试里直接用它模拟「点了 3D 某个元件 / 空白」。
late void Function(List<String> refs) boardTap;

Future<void> _pumpPage(
  WidgetTester tester,
  LocalDatabase db,
  String path,
) async {
  // 焊接页是竖屏用的：默认的 800x600 是横屏，会走另一套布局
  tester.view.physicalSize = const Size(420, 900);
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
  await _settleIo(tester, rounds: 12);
  // 板子要复制到应用目录 + 解析（真实 IO）：并行跑测试时别靠固定轮数，
  // 等 3D 区真的出现再交回测试，否则偶发“板图没出来”。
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

Future<void> _toSearch(WidgetTester tester) async {
  await tester.tap(find.text('搜索'));
  await tester.pump();
  // 内容区是「右进右出」的 220ms 滑动，等它走完再点行
  await tester.pump(const Duration(milliseconds: 300));
  await _settleIo(tester, rounds: 2);
}

Future<void> _type(WidgetTester tester, String text) async {
  await tester.enterText(find.byKey(const ValueKey('weld-search-field')), text);
  await tester.pump(const Duration(milliseconds: 200));
  await tester.pump();
}


/// 拦住平台通道里的触感调用：返回的列表就是「震了几下」。
List<String> _mockHaptics(WidgetTester tester) {
  final calls = <String>[];
  tester.binding.defaultBinaryMessenger.setMockMethodCallHandler(
    SystemChannels.platform,
    (call) async {
      if (call.method == 'HapticFeedback.vibrate') {
        calls.add('${call.arguments}');
      }
      return null;
    },
  );
  addTearDown(
    () => tester.binding.defaultBinaryMessenger.setMockMethodCallHandler(
      SystemChannels.platform,
      null,
    ),
  );
  resetHapticThrottle();
  return calls;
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

  testWidgets('加载板子：3D + 常驻分段控件 + 推荐卡', (tester) async {
    await _pumpPage(tester, db, html.path);

    expect(find.byKey(const ValueKey('fake-board')), findsOneWidget);
    expect(find.byKey(const ValueKey('weld-mode-segment')), findsOneWidget);
    expect(find.byKey(const ValueKey('weld-recommend-box')), findsOneWidget);
    // 推荐卡：标题=值、用量、队列位置
    expect(find.text('10K'), findsWidgets);
    expect(find.text('3 颗'), findsOneWidget);
    expect(find.text('0/2'), findsOneWidget);
  });

  testWidgets('搜索：空查询列全部未焊组，输入过滤，清空恢复', (tester) async {
    await _pumpPage(tester, db, html.path);
    await _toSearch(tester);

    expect(find.text('共 2 组'), findsOneWidget);
    expect(find.byKey(const ValueKey('weld-row-R1')), findsOneWidget);
    expect(find.byKey(const ValueKey('weld-row-U1')), findsOneWidget);

    await _type(tester, 'nomatch');
    expect(find.text('共 1 组'), findsOneWidget);
    expect(find.byKey(const ValueKey('weld-row-R1')), findsNothing);
    expect(find.byKey(const ValueKey('weld-row-U1')), findsOneWidget);

    await _type(tester, '');
    expect(find.text('共 2 组'), findsOneWidget);
    expect(find.byKey(const ValueKey('weld-row-R1')), findsOneWidget);
  });

  testWidgets('四通道：位号 / 型号 / 封装 / 值都能搜到', (tester) async {
    await _pumpPage(tester, db, html.path);
    await _toSearch(tester);

    for (final query in ['R1', 'waf1002', 'sop', '10k']) {
      await _type(tester, query);
      expect(find.text('共 1 组'), findsOneWidget, reason: query);
    }
  });

  testWidgets('单击选中，再点同一行进二级；点别的行只切选中', (tester) async {
    await _pumpPage(tester, db, html.path);
    await _toSearch(tester);

    await tester.tap(find.byKey(const ValueKey('weld-row-R1')));
    await tester.pump();
    expect(
      find.byKey(const ValueKey('weld-detail-pane')),
      findsNothing,
      reason: '第一次点只选中',
    );

    await tester.tap(find.byKey(const ValueKey('weld-row-R1')));
    await tester.pumpAndSettle();
    expect(find.byKey(const ValueKey('weld-detail-pane')), findsOneWidget);
    expect(find.text('扣 3 个并标记这组已焊'), findsOneWidget);

    await tester.tap(find.text('返回'));
    await tester.pumpAndSettle();
    expect(find.byKey(const ValueKey('weld-detail-pane')), findsNothing);

    await tester.tap(find.byKey(const ValueKey('weld-row-U1')));
    await tester.pump();
    expect(
      find.byKey(const ValueKey('weld-detail-pane')),
      findsNothing,
      reason: '换一行只切选中',
    );
  });


  testWidgets('连点 10 次：每点一次只震一次，界面不卡（真机连震的回归）', (tester) async {
    final haptics = _mockHaptics(tester);
    await _pumpPage(tester, db, html.path);
    await _toSearch(tester);
    final base = haptics.length; // 切分段本身会震一下，不算在点击里

    for (var i = 0; i < 10; i++) {
      await tester.tap(
        find.byKey(ValueKey('weld-row-${i.isEven ? 'R1' : 'U1'}')),
      );
      // 节流按墙钟算：pump 只走假时钟，这里要真等
      await tester.runAsync(
        () => Future<void>.delayed(const Duration(milliseconds: 260)),
      );
      await tester.pump();
    }

    expect(
      haptics.length - base,
      10,
      reason: '震动次数 = 点击次数，不跟重建帧数走',
    );
    await tester.pumpAndSettle(
      const Duration(milliseconds: 16),
      EnginePhase.sendSemanticsUpdate,
      const Duration(seconds: 2),
    );
  });

  testWidgets('页面回传刚推过去的行：不再弹回去（防死循环 + 连震）', (tester) async {
    final haptics = _mockHaptics(tester);
    await _pumpPage(tester, db, html.path);
    await _toSearch(tester);

    await tester.tap(find.byKey(const ValueKey('weld-row-R1')));
    await tester.pump(const Duration(milliseconds: 200));
    final before = haptics.length;

    // 页面收到我们这一次点击后 60ms 会把这一行回传过来
    boardTap(const ['R1']);
    await tester.pump(const Duration(milliseconds: 200));
    boardTap(const ['R1']);
    await tester.pump(const Duration(milliseconds: 200));

    expect(haptics.length, before, reason: '驱动窗口内的回传直接忽略');
    expect(find.byKey(const ValueKey('weld-detail-pane')), findsNothing);
  });

  testWidgets('点 3D 元件：选中该组（不进二级）；点空白清选中', (tester) async {
    await _pumpPage(tester, db, html.path);
    await _toSearch(tester);

    boardTap(const ['R3']);
    await tester.pump();
    // 已经被 3D 选中：点一下就直接进二级
    await tester.tap(find.byKey(const ValueKey('weld-row-R1')));
    await tester.pumpAndSettle();
    expect(find.byKey(const ValueKey('weld-detail-pane')), findsOneWidget);
    await tester.tap(find.text('返回'));
    await tester.pumpAndSettle();

    boardTap(const []);
    await tester.pump();
    await tester.tap(find.byKey(const ValueKey('weld-row-R1')));
    await tester.pump();
    expect(
      find.byKey(const ValueKey('weld-detail-pane')),
      findsNothing,
      reason: '空白已清选中',
    );
  });

  testWidgets('搜索模式点 3D 空白：清选中与高亮，且只清一次', (tester) async {
    await _pumpPage(tester, db, html.path);
    await _toSearch(tester);

    await tester.tap(find.byKey(const ValueKey('weld-row-R1')));
    await tester.pump();
    weldClearFocusCount = 0;

    boardTap(const []);
    await tester.pump();
    expect(weldClearFocusCount, 1);

    // 没有选中了，再点空白不该重复清
    boardTap(const []);
    await tester.pump();
    expect(weldClearFocusCount, 1);
  });

  testWidgets('焊完的组落进「已焊接 N 组」：默认折叠，点开展开', (tester) async {
    await _pumpPage(tester, db, html.path);
    await tester.tap(find.text('完成，下一个'));
    await _settleIo(tester, rounds: 8);
    await _toSearch(tester);

    // 未焊列表里不再有 10K，末尾出现「已焊接 1 组」
    expect(find.byKey(const ValueKey('weld-row-R1')), findsNothing);
    final header = find.byKey(const ValueKey('weld-welded-header'));
    expect(header, findsOneWidget);
    expect(find.text('已焊接 1 组'), findsOneWidget);
    // 默认折叠
    expect(find.byKey(const ValueKey('weld-row-R1')), findsNothing);

    await tester.tap(header);
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 260));
    expect(find.byKey(const ValueKey('weld-row-R1')), findsOneWidget);
    expect(find.text('已焊'), findsOneWidget);
    // 展开状态记 meta
    final saved = await tester.runAsync(
      () => db.metaValue('weld.welded.open'),
    );
    expect(saved, '1');
  });

  testWidgets('搜索命中已焊组：分组自动展开并提示', (tester) async {
    await _pumpPage(tester, db, html.path);
    await tester.tap(find.text('完成，下一个'));
    await _settleIo(tester, rounds: 8);
    await _toSearch(tester);

    await _type(tester, '10K');
    expect(find.text('命中已焊组'), findsOneWidget);
    expect(find.byKey(const ValueKey('weld-row-R1')), findsOneWidget);
  });

  testWidgets('从电脑取导出文件：下载时页面上有进度条、已收/总字节和阶段名', (tester) async {
    final body = html.readAsBytesSync();
    final app = AppState()..booting = false;
    app.database = db;
    app.api = ApiClient(
      baseUrl: 'http://pc.local:8760',
      token: 'TOK',
      client: _SlowPcClient(
        name: 'InteractiveBOM_PCB1_2026-10-30.html',
        body: body,
        // 四块，每块 400ms（假时钟），够停下来看一眼进度条
        chunk: body.length ~/ 4 + 1,
      ),
    );

    // 真实 IO 和假定时器要一起推进：runAsync 让文件 IO 走，pump 推进假时钟
    Future<void> step(int rounds) async {
      for (var i = 0; i < rounds; i++) {
        await tester.runAsync(
          () => Future<void>.delayed(const Duration(milliseconds: 20)),
        );
        await tester.pump(const Duration(milliseconds: 200));
      }
    }

    await tester.pumpWidget(
      AppScope(
        state: app,
        child: MaterialApp(
          theme: buildAppTheme(),
          home: Scaffold(
            body: WeldPage(
              boardBuilder: (context, htmlPath, onRowTapped) =>
                  const SizedBox.expand(key: ValueKey('fake-board')),
            ),
          ),
        ),
      ),
    );
    await step(6);

    await tester.tap(find.text('导入 HTML'));
    await step(2);
    await tester.tap(find.text('从电脑取导出文件'));
    await step(2);
    await tester.tap(find.text('InteractiveBOM_PCB1_2026-10-30.html'));
    await step(2);

    // 下载进行中：不是只有一个转圈，而是阶段 + 字节数 + 百分比 + 进度条
    expect(find.text('下载中…'), findsOneWidget);
    expect(find.byType(LinearProgressIndicator), findsWidgets);
    expect(find.textContaining(' / '), findsWidgets);
    expect(find.textContaining('%'), findsWidgets);

    // 下完：板图出来、进度条收起
    await step(30);
    expect(find.byKey(const ValueKey('fake-board')), findsOneWidget);
    expect(find.text('下载中…'), findsNothing);
  });
}
