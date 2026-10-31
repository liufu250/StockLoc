import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:stockloc_mobile/api.dart';
import 'package:stockloc_mobile/models.dart';
import 'package:stockloc_mobile/pages/box_grid_page.dart';
import 'package:stockloc_mobile/pages/pair_page.dart';
import 'package:stockloc_mobile/session.dart';
import 'package:stockloc_mobile/theme.dart';
import 'package:stockloc_mobile/widgets.dart';

String fixtureText(String name) => File('test/fixtures/$name').readAsStringSync();

Map<String, dynamic> fixtureJson(String name) =>
    Map<String, dynamic>.from(jsonDecode(fixtureText(name)) as Map);

AppState _pairedState(String fixture) {
  final state = AppState()..booting = false;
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
    final state = _pairedState('grid.json');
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
    await tester.pumpAndSettle();

    expect(find.text('100nF'), findsOneWidget);
    expect(find.text('10K'), findsOneWidget);
    expect(find.text('2-3'), findsOneWidget);
    expect(find.text('100'), findsOneWidget);
    expect(find.text('7 行 × 8 列 · 2 个分区'), findsOneWidget);
    expect(find.text('已放 3 格 · 空格 53 格 · 工作台左侧'), findsOneWidget);
  });
}
