import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';
import 'package:stockloc_mobile/api.dart';
import 'package:stockloc_mobile/data/local_database.dart';
import 'package:stockloc_mobile/models.dart';
import 'package:stockloc_mobile/pages/box_grid_page.dart';
import 'package:stockloc_mobile/pages/pair_page.dart';
import 'package:stockloc_mobile/session.dart';
import 'package:stockloc_mobile/theme.dart';
import 'package:stockloc_mobile/widgets.dart';

String fixtureText(String name) => File('test/fixtures/$name').readAsStringSync();

Map<String, dynamic> fixtureJson(String name) =>
    Map<String, dynamic>.from(jsonDecode(fixtureText(name)) as Map);

/// 用 `boxes.json` + `grid.json` 造一份本地快照（widget 测试不连网）。
Future<LocalDatabase> seededLocal() async {
  final boxes = BoxList.fromJson(fixtureJson('boxes.json'));
  final grid = BoxGrid.fromJson(fixtureJson('grid.json'));
  final box = boxes.boxes.firstWhere((item) => item.uid == grid.boxUid);
  final db = await LocalDatabase.openInMemory();
  await db.applySnapshot({
    'api': 1,
    'cursor': 'hlc-1',
    'boxes': [
      {
        'uid': box.uid,
        'name': box.name,
        'rows': box.rows,
        'cols': box.cols,
        'blocks': box.blocks,
        'block_width': box.blockWidth,
        'cell_w': box.cellW,
        'cell_h': box.cellH,
        'note': box.note,
        'rect': [0, 0, 1, 1],
        'quad': null,
        'has_photo': false,
        'box_rev': box.boxRev,
      }
    ],
    'cells': [
      for (final cell in grid.cells.where((cell) => cell.has))
        {
          'box_uid': box.uid,
          'row': cell.row,
          'col': cell.col,
          'deleted': false,
          'cell': {
            'pn': cell.pn,
            'qty': cell.qty,
            'note': cell.note,
            'spec': '',
            'voltage': '',
          },
        }
    ],
    'parts': [
      {
        'pn': '10K',
        'name': '贴片电阻',
        'name_text': '电阻 › 贴片电阻',
        'unit': '个',
      },
      {
        'pn': '22uF 0805',
        'name': '贴片电容',
        'name_text': '电容 › 贴片电容',
        'unit': '个',
      },
      {
        'pn': '100nF',
        'name': '贴片电容',
        'name_text': '电容 › 贴片电容',
        'unit': '个',
      },
    ],
    'pending': [],
    'bom': [],
  });
  return db;
}

Future<AppState> _pairedState(String fixture) async {
  final state = AppState()..booting = false;
  state.database = await seededLocal();
  state.session = Session(
    baseUrl: 'http://127.0.0.1:8760',
    token: 'TOK',
    tokenId: '3f9a1c2e',
    serverName: '库位管家 StockLoc',
    api: 1,
    deviceName: 'Pixel 8',
    pairedAt: '2026-10-31T04:36:17Z',
  );
  state.api = ApiClient(
    baseUrl: 'http://127.0.0.1:8760',
    token: 'TOK',
    client: MockClient(
      (_) async => http.Response(
        fixtureText(fixture),
        200,
        headers: {'content-type': 'application/json; charset=utf-8'},
      ),
    ),
  );
  return state;
}

void main() {
  setUpAll(() {
    sqfliteFfiInit();
    // 无 isolate：SQLite 在测试的同一个 isolate 里跑，widget 测试不会卡在
    // FakeAsync 与后台 isolate 的等待上。
    databaseFactory = databaseFactoryFfiNoIsolate;
  });

  testWidgets('未配对时首屏是配对页，默认地址已填好', (tester) async {
    final state = AppState()..booting = false;
    await tester.pumpWidget(
      AppScope(
        state: state,
        child: MaterialApp(theme: buildAppTheme(), home: const PairPage()),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('库位管家 StockLoc'), findsOneWidget);
    expect(find.text('http://stockloc.local:8760'), findsOneWidget);
    expect(find.text('测试连接'), findsOneWidget);
    expect(find.text('配对'), findsWidgets);
    expect(find.text('扫码配对'), findsOneWidget);
    expect(find.byType(TextField), findsNWidgets(3));
  });

  testWidgets('库位图按 grid 响应画出格位（有料 + 空格位 + 分区）', (tester) async {
    final boxes = BoxList.fromJson(fixtureJson('boxes.json'));
    final state = await _pairedState('grid.json');
    addTearDown(state.database!.close);
    // 手机竖屏宽度：验证 8 列的格子里 label / 料号 / 数量三行都还在
    tester.view.physicalSize = const Size(1080, 1920);
    tester.view.devicePixelRatio = 3.0;
    addTearDown(tester.view.reset);

    await tester.pumpWidget(
      AppScope(
        state: state,
        child: MaterialApp(
          theme: buildAppTheme(),
          home: BoxGridPage(box: boxes.boxes.last),
        ),
      ),
    );
    // 本地库是真实异步（非 FakeAsync），先让它读完再渲染。
    await tester.pumpAndSettle();

    expect(find.text('100nF'), findsOneWidget);
    expect(find.text('10K'), findsOneWidget);
    expect(find.text('2-3'), findsOneWidget);
    expect(find.text('100'), findsOneWidget);
    expect(find.text('7 行 × 8 列 · 2 个分区'), findsOneWidget);
    expect(find.text('已放 3 格 · 空格 53 格 · 工作台左侧'), findsOneWidget);
  });
}
