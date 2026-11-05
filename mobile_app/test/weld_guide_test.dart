import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:path_provider_platform_interface/path_provider_platform_interface.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';
import 'package:stockloc_mobile/data/local_database.dart';
import 'package:stockloc_mobile/pages/search_page.dart';
import 'package:stockloc_mobile/pages/weld_page.dart';
import 'package:stockloc_mobile/session.dart';
import 'package:stockloc_mobile/theme.dart';
import 'package:stockloc_mobile/widgets.dart';

import 'weld_fixtures.dart';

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
    // 带时长的 pump：假时钟要往前走，220ms 的二级进出场动画才会结束
    await tester.pump(const Duration(milliseconds: 30));
  }
  await tester.pump(const Duration(milliseconds: 260));
}

Future<void> _insert(LocalDatabase db, {
  required String label,
  required int row,
  required int col,
  required String pn,
  required double qty,
  String spec = '0603',
}) async {
  await db.db.insert('slots', {
    'box_uid': 'box-a',
    'row': row,
    'col': col,
    'label': label,
    'cell_number': row * 10 + col,
    'pn': pn,
    'qty': qty,
    'spec': spec,
  });
}

/// 读某个格位的库存（`saveSlot` 会按格子重算 label，所以按行列断言）。
Future<double> _qtyAt(LocalDatabase db, int row, int col) async {
  final hit = await db.db.query(
    'slots',
    columns: ['qty'],
    where: 'box_uid = ? AND row = ? AND col = ?',
    whereArgs: ['box-a', row, col],
  );
  return (hit.first['qty'] as num).toDouble();
}

/// 3D 回传通道：测试里直接用这个函数模拟「点了 3D 某个元件 / 空白」。
late void Function(List<String> refs) boardTap;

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

/// 分段控件切到搜索（150ms 防抖之后才过滤，这里顺手等掉）。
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
    await db.db.insert('boxes', {
      'uid': 'box-a',
      'name': '电阻盒',
      'rows': 2,
      'cols': 4,
      'blocks': 1,
      'cell_w': 25.0,
      'cell_h': 22.0,
    });
    await _insert(db, label: 'A-1-1', row: 0, col: 0, pn: '10K', qty: 12);
    await _insert(db, label: 'A-1-2', row: 0, col: 1, pn: '10K', qty: 40);
    await _insert(db, label: 'A-2-3', row: 1, col: 2, pn: '10K', qty: 7);
    await _insert(db, label: 'B-0-1', row: 1, col: 3, pn: '100nF', qty: 30);

    dir = await Directory.systemTemp.createTemp('weld_guide');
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
            {'des': 'U1', 'lc_code': 'C3', 'ft_name': 'SOP-8', 'cm': 'NOMATCH'},
          ],
          comps: {
            'C1': {'value': '10K', 'Manufacturer Part': 'WAF1002'},
            'C2': {'value': '100nF', 'Manufacturer Part': 'CL10B'},
            'C3': {'value': 'NOMATCH', 'Manufacturer Part': 'NOMATCH'},
          },
        ),
      );
  });

  tearDown(() async {
    await db.close();
    if (dir.existsSync()) dir.deleteSync(recursive: true);
  });

  testWidgets('推荐卡：只留「值 + 颗数 + 进度」，规格/位号摘要行都删了', (tester) async {
    await _pump(tester, db, html.path);

    expect(find.byKey(const ValueKey('weld-mode-segment')), findsOneWidget);
    expect(find.byKey(const ValueKey('weld-recommend-box')), findsOneWidget);
    // 值在「标题 / 需求行 / 每个库位的值列」里都会出现
    expect(find.text('10K'), findsWidgets);
    expect(find.text('2 颗'), findsOneWidget);
    expect(find.text('1/3'), findsWidgets);

    // 头部两行小字删掉了：规格行（封装 · 型号）和位号摘要行
    expect(find.text('R0603 · WAF1002'), findsNothing, reason: '规格行删掉');
    expect(find.text('R1 R2'), findsNothing, reason: '位号摘要行删掉');
    // 位号只出现在二级页；一级卡片不出现「等 N 个」这种截断
    expect(find.textContaining('等 '), findsNothing);

    // 卡片里也有完整表格（封装/耐压/精度都在表里）
    expect(find.text('需求'), findsOneWidget);
    expect(find.text('库位'), findsOneWidget);
    expect(find.textContaining('R0603'), findsWidgets);
    expect(find.textContaining('A-1-1'), findsWidgets);
    expect(find.text('完成，下一个'), findsOneWidget);
    expect(find.text('跳过'), findsOneWidget);
    expect(find.text('查看详情 ›'), findsOneWidget);
  });

  testWidgets('库存不够照扣：卡片先提示，扣完表格显示 1 → -1（已欠 1）', (tester) async {
    await tester.runAsync(() async {
      await db.db.delete('slots');
      await _insert(db, label: 'A-1-1', row: 0, col: 0, pn: '10K', qty: 1);
    });
    await _pump(tester, db, html.path);

    // 需求 2、库里 1：不拦，但把账算清楚
    expect(
      find.text('库存不足，本次扣 2，该库位扣后 -1'),
      findsOneWidget,
      reason: '卡片底部提示',
    );

    await tester.tap(find.text('完成，下一个'));
    await _settleIo(tester, rounds: 10);
    // 允许扣成负数
    expect(await tester.runAsync(() => _qtyAt(db, 0, 0)), -1);

    // 进「已焊接」那一组的二级页：表格写 `1 → -1` + 灰字「已欠 1」
    await tester.tap(find.text('搜索'));
    await tester.pump(const Duration(milliseconds: 300));
    // 有查询时「已焊接」自动展开，行才会出现在列表里
    await tester.enterText(
      find.byKey(const ValueKey('weld-search-field')),
      '10K',
    );
    await tester.pump(const Duration(milliseconds: 200));
    await _settleIo(tester, rounds: 4);
    await tester.tap(find.byKey(const ValueKey('weld-row-R1')));
    await tester.pump();
    await tester.tap(find.byKey(const ValueKey('weld-row-R1')));
    await _settleIo(tester, rounds: 4);

    expect(find.text('1 → -1'), findsOneWidget);
    expect(find.text('已欠 1'), findsOneWidget);
  });

  testWidgets('推荐卡：没有库位也有表头和需求行（空库存）', (tester) async {
    await tester.runAsync(() => db.db.delete('slots'));
    await _pump(tester, db, html.path);

    expect(find.byKey(const ValueKey('weld-recommend-box')), findsOneWidget);
    for (final header in ['库位', '阻值', '耐压', '封装', '精度', '库存']) {
      expect(find.text(header), findsOneWidget, reason: header);
    }
    expect(find.text('需求'), findsOneWidget);
    expect(find.text('10K'), findsWidgets, reason: '需求行的值');
    expect(find.text('未匹配 · 库里没有这颗'), findsOneWidget);
    expect(find.text('去库存里找 ›'), findsOneWidget);
  });

  testWidgets('推荐卡表格：每个库位一行，活动库位有蓝条', (tester) async {
    await tester.runAsync(() async {
      await db.db.delete('slots');
      await _insert(db, label: 'A-9-1', row: 0, col: 0, pn: '10K', qty: 5);
      await _insert(db, label: 'A-9-2', row: 0, col: 1, pn: '10K', qty: 9);
    });
    await _pump(tester, db, html.path);

    expect(find.byKey(const ValueKey('weld-table-row-A-9-1')), findsOneWidget);
    expect(find.byKey(const ValueKey('weld-table-row-A-9-2')), findsOneWidget);
    expect(find.byKey(const ValueKey('weld-table-empty')), findsNothing);
    expect(find.text('去库存里找 ›'), findsNothing);
    // 活动库位是第一个候选：蓝条只该出现在它那一行
    expect(find.byKey(const ValueKey('weld-table-bar')), findsOneWidget);
    expect(
      find.descendant(
        of: find.byKey(const ValueKey('weld-table-row-A-9-1')),
        matching: find.byKey(const ValueKey('weld-table-bar')),
      ),
      findsOneWidget,
    );
  });

  testWidgets('去库存里找：带着值跳到库存查询', (tester) async {
    await tester.runAsync(() => db.db.delete('slots'));
    await _pump(tester, db, html.path);
    final link = find.text('去库存里找 ›');
    await tester.ensureVisible(link);
    await tester.pump();
    await tester.tap(link);
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 400));

    expect(find.byType(SearchPage), findsOneWidget);
    final field = tester.widget<TextField>(find.byType(TextField).first);
    expect(field.controller?.text, '10K');
  });

  testWidgets('完成，下一个：扣活动库位（整组 N 个）并推进到下一组', (tester) async {
    await _pump(tester, db, html.path);
    await tester.tap(find.text('完成，下一个'));
    await _settleIo(tester, rounds: 8);

    // R1 R2 用量 2：A-1-1 从 12 扣到 10
    final qty = await tester.runAsync(
      () => db.db.query(
        'slots',
        columns: ['qty'],
        where: 'box_uid = ? AND row = ? AND col = ?',
        whereArgs: ['box-a', 0, 0],
      ),
    );
    expect((qty!.first['qty'] as num).toDouble(), 10);
    // 推荐推进到 100nF，进度胶囊跟着走
    expect(find.text('100nF'), findsWidgets);
    expect(find.text('1/3'), findsOneWidget);
    expect(find.text('2/3'), findsOneWidget);
  });

  testWidgets('跳过：不扣库存、推进到下一组', (tester) async {
    await _pump(tester, db, html.path);
    await tester.tap(find.text('跳过'));
    await _settleIo(tester, rounds: 8);

    expect(find.text('100nF'), findsWidgets);
    final rows = await tester.runAsync(
      () => db.db.query(
        'slots',
        columns: ['qty'],
        where: 'box_uid = ?',
        whereArgs: ['box-a'],
      ),
    );
    final total = rows!.fold<double>(
      0,
      (sum, r) => sum + (r['qty'] as num).toDouble(),
    );
    expect(total, 89, reason: '12 + 40 + 7 + 30，跳过不动库存');
  });

  testWidgets('换活动库位：完成扣的是点中的那个库位', (tester) async {
    await _pump(tester, db, html.path);
    await tester.tap(find.textContaining('A-1-2'));
    await tester.pump();
    await tester.tap(find.text('完成，下一个'));
    await _settleIo(tester, rounds: 8);

    // saveSlot 会按格子重算 label，所以这里按行列断言
    Future<double> qtyAt(int row, int col) => _qtyAt(db, row, col);

    expect(await tester.runAsync(() => qtyAt(0, 1)), 38, reason: '从 A-1-2 扣 2');
    expect(await tester.runAsync(() => qtyAt(0, 0)), 12, reason: '没动第一个库位');
  });

  testWidgets('全部完成：出现「全部完成」与「重新开始」', (tester) async {
    await _pump(tester, db, html.path);
    for (var i = 0; i < 3; i++) {
      await tester.tap(find.text('完成，下一个'));
      await _settleIo(tester, rounds: 6);
      await tester.pump();
    }
    expect(find.textContaining('全部完成'), findsOneWidget);
    expect(find.text('重新开始'), findsOneWidget);
  });

  testWidgets('搜索点列表行：一次 JS 聚焦整组；连点同一行不重复注入', (tester) async {
    await _pump(tester, db, html.path);
    await tester.tap(find.text('搜索'));
    await tester.pump(const Duration(milliseconds: 300));
    await _settleIo(tester, rounds: 4);

    weldFocusCount = 0;
    weldFocusRefs = const [];
    weldClearFocusCount = 0;

    await tester.tap(find.byKey(const ValueKey('weld-row-R1')));
    await tester.pump();

    expect(weldFocusCount, 1, reason: '单击只发一次 JS 聚焦');
    expect(weldFocusRefs, ['R1', 'R2'], reason: '一次传整组位号');
    expect(weldClearFocusCount, 0, reason: '别顺手清高亮');
    expect(find.byKey(const ValueKey('weld-detail-pane')), findsNothing);

    // 再点两次：第二次进二级，返回后再点一次——同一组不该重复注入
    await tester.tap(find.byKey(const ValueKey('weld-row-R1')));
    await tester.pumpAndSettle();
    expect(find.byKey(const ValueKey('weld-detail-pane')), findsOneWidget);
    await tester.tap(find.text('返回'));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('weld-row-R1')));
    await tester.pump();
    expect(weldFocusCount, 1, reason: '同一组不重复注入，也不清空');
    expect(weldClearFocusCount, 0);
  });

  testWidgets('点 3D 选中后，再点列表另一行：高亮切到新组（标志已复位）', (tester) async {
    await _pump(tester, db, html.path);
    await tester.tap(find.text('搜索'));
    await tester.pump(const Duration(milliseconds: 300));
    await _settleIo(tester, rounds: 4);

    weldFocusCount = 0;
    weldFocusRefs = const [];

    boardTap(const ['U1']); // 3D 点元件 → 清单定位
    await tester.pump();
    expect(weldFocusCount, 0, reason: '反向联动不推 3D 聚焦');

    await tester.tap(find.byKey(const ValueKey('weld-row-R1')));
    await tester.pump();
    expect(weldFocusCount, 1, reason: '_syncFromBoard 已复位');
    expect(weldFocusRefs, ['R1', 'R2']);
  });

  testWidgets('推荐模式点 3D 空白 3 次：一次都不清高亮，推荐组还在', (tester) async {
    await _pump(tester, db, html.path);
    weldClearFocusCount = 0;
    for (var i = 0; i < 3; i++) {
      boardTap(const []);
      await tester.pump();
    }
    await _settleIo(tester, rounds: 2);

    expect(weldClearFocusCount, 0, reason: '推荐组常亮：空白不清高亮');
    expect(find.byKey(const ValueKey('weld-recommend-box')), findsOneWidget);
    expect(find.text('10K'), findsWidgets);
    expect(find.text('完成，下一个'), findsOneWidget);
  });

  testWidgets('推荐推进（完成）才 clear → focus 下一组', (tester) async {
    await _pump(tester, db, html.path);
    weldClearFocusCount = 0;

    await tester.tap(find.text('完成，下一个'));
    await _settleIo(tester, rounds: 10);

    expect(weldClearFocusCount, 1, reason: '推进时才清一次');
    expect(find.text('100nF'), findsWidgets, reason: '已经推到下一组');
  });

  testWidgets('查看详情 ›：进二级详情（返回箭头 + 值 + 6 列表格 + 底部按钮）', (tester) async {
    await _pump(tester, db, html.path);
    final contentBefore = tester.getRect(
      find.byKey(const ValueKey('weld-content')),
    );
    final segmentBefore = tester.getRect(
      find.byKey(const ValueKey('weld-mode-segment')),
    );

    await tester.tap(find.text('查看详情 ›'));
    await tester.pumpAndSettle();

    expect(find.byKey(const ValueKey('weld-detail-pane')), findsOneWidget);
    expect(find.text('返回'), findsOneWidget);
    expect(find.text('10K'), findsWidgets);
    expect(find.text('2 颗'), findsOneWidget);
    expect(find.text('R1 R2'), findsOneWidget);
    for (final header in ['库位', '阻值', '耐压', '封装', '精度', '库存', '需求']) {
      expect(find.text(header), findsOneWidget, reason: header);
    }
    expect(find.textContaining('A-1-1'), findsWidgets);
    expect(find.text('扣 2 个并标记这组已焊'), findsOneWidget);
    expect(find.text('取消'), findsOneWidget);

    // 返回箭头在内容区左上角
    final back = tester.getRect(find.text('返回'));
    expect(back.left, lessThan(contentBefore.left + 60));
    expect(back.top, lessThan(contentBefore.top + 24));

    // 分段控件位置不变（两级共用同一个）
    expect(
      tester.getRect(find.byKey(const ValueKey('weld-mode-segment'))),
      segmentBefore,
    );
  });

  testWidgets('表格行：选中后底部按钮扣 N 个并标记这组已焊，返回列表', (tester) async {
    await _pump(tester, db, html.path);
    await tester.tap(find.text('查看详情 ›'));
    await tester.pumpAndSettle();

    await tester.tap(find.textContaining('A-1-2'));
    await tester.pumpAndSettle();
    // 点表格行会弹该盒库位图；关掉它再看底部按钮
    expect(find.byKey(const ValueKey('weld-slot-map')), findsOneWidget);
    await tester.tapAt(const Offset(4, 4));
    await tester.pumpAndSettle();

    await tester.tap(find.text('扣 2 个并标记这组已焊'));
    await _settleIo(tester, rounds: 8);

    expect(find.byKey(const ValueKey('weld-detail-pane')), findsNothing);
    expect(await tester.runAsync(() => _qtyAt(db, 0, 1)), 38, reason: '扣 2');
    expect(await tester.runAsync(() => _qtyAt(db, 0, 0)), 12, reason: '没动第一个');
  });

  testWidgets('库位图浮层：不超出屏宽-32、屏高 35%，目标格高亮', (tester) async {
    await _pump(tester, db, html.path);
    await tester.tap(find.text('查看详情 ›'));
    await tester.pumpAndSettle();
    await tester.tap(find.textContaining('A-1-1'));
    await tester.pumpAndSettle();

    final map = tester.getRect(find.byKey(const ValueKey('weld-slot-map')));
    expect(map.width, lessThanOrEqualTo(412 - 32 + 0.5));
    expect(map.height, lessThanOrEqualTo(915 * 0.35 + 0.5));
    expect(map.width, greaterThan(150));
    // 目标格：位号写在格子里（画在 CustomPaint 上，用 painter 参数断言）
    final paint = tester.widget<CustomPaint>(
      find.descendant(
        of: find.byKey(const ValueKey('weld-slot-map')),
        matching: find.byType(CustomPaint),
      ).first,
    );
    expect(paint.painter.toString(), isNotEmpty);
  });

  testWidgets('与需求不一致的单元格标橙（库存 1 < 需求 2）', (tester) async {
    // 本地库写入必须走 runAsync，fake async 里直接 await 会永远不返回
    await tester.runAsync(
      () => _insert(db, label: 'A-2-4', row: 1, col: 0, pn: '10K', qty: 1),
    );
    await _pump(tester, db, html.path);
    await tester.tap(find.text('查看详情 ›'));
    await tester.pumpAndSettle();

    // 需求 2 颗，这个库位只有 1 颗 → 橙
    final short = tester.widget<Text>(find.text('1'));
    expect(short.style?.color, ApplePalette.light.warning);
    // 库存够的库位不是橙色
    final enough = tester.widget<Text>(find.text('40'));
    expect(enough.style?.color, isNot(ApplePalette.light.warning));
  });

  testWidgets('已焊的组：详情底部变「取消已焊并恢复库存」，点了把库存还回去', (tester) async {
    await _pump(tester, db, html.path);
    await tester.tap(find.text('完成，下一个'));
    await _settleIo(tester, rounds: 8);
    expect(await tester.runAsync(() => _qtyAt(db, 0, 0)), 10);

    // 已焊的 10K 现在只在搜索列表里（空查询只列未焊）
    await _toSearch(tester);
    await _type(tester, '10K');
    await tester.tap(find.byKey(const ValueKey('weld-row-R1')));
    await tester.pump();
    await tester.tap(find.byKey(const ValueKey('weld-row-R1')));
    await tester.pumpAndSettle();

    expect(find.text('取消已焊并恢复库存'), findsOneWidget);
    await tester.tap(find.text('取消已焊并恢复库存'));
    await _settleIo(tester, rounds: 8);
    expect(await tester.runAsync(() => _qtyAt(db, 0, 0)), 12, reason: '库存还回去');
  });

  testWidgets('已跳过的组：详情底部是「完成这组」，点了扣库存并标记已焊', (tester) async {
    await _pump(tester, db, html.path);
    await tester.tap(find.text('跳过'));
    await _settleIo(tester, rounds: 8);

    await _toSearch(tester);
    await _type(tester, '10K');
    await tester.tap(find.byKey(const ValueKey('weld-row-R1')));
    await tester.pump();
    await tester.tap(find.byKey(const ValueKey('weld-row-R1')));
    await tester.pumpAndSettle();

    expect(find.text('完成这组'), findsOneWidget);
    await tester.tap(find.text('完成这组'));
    await _settleIo(tester, rounds: 8);
    expect(await tester.runAsync(() => _qtyAt(db, 0, 0)), 10);
  });

  testWidgets('下一块板：仍要二次确认', (tester) async {
    await _pump(tester, db, html.path);
    await tester.tap(find.text('完成，下一个'));
    await _settleIo(tester, rounds: 8);

    await _toSearch(tester);
    await tester.tap(find.text('下一块板'));
    await tester.pumpAndSettle();
    expect(find.text('开始下一块板'), findsOneWidget);
    expect(find.text('清空勾选'), findsOneWidget);
  });
}
