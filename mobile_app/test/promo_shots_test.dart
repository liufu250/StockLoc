/// 宣传图用的手机端截图：真实页面 + 真实本地库（内存库 + 演示快照）。
///
/// 跑法：`flutter test --update-goldens --timeout 90s test/promo_shots_test.dart`
/// 产物：`test/promo/*.png`（390×844 逻辑像素 ×3 = 1170×2532）。
library;

import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:path_provider_platform_interface/path_provider_platform_interface.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';
import 'package:stockloc_mobile/cloud/cloud_session.dart';
import 'package:stockloc_mobile/data/local_database.dart';
import 'package:stockloc_mobile/pages/box_grid_page.dart';
import 'package:stockloc_mobile/pages/home_page.dart';
import 'package:stockloc_mobile/session.dart';
import 'package:stockloc_mobile/theme.dart';
import 'package:stockloc_mobile/widgets.dart';

const double _dpr = 3;
final Size _logical = const Size(390, 844);
const String _fontDir = r'C:\Windows\Fonts';
const String _iconFont =
    r'C:\src\flutter\bin\cache\artifacts\material_fonts\materialicons-regular.otf';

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

Future<void> _loadFont(String family, String path) async {
  final file = File(path);
  expect(file.existsSync(), isTrue, reason: '缺字体：$path');
  final loader = FontLoader(family)
    ..addFont(
      Future<ByteData>.value(ByteData.sublistView(file.readAsBytesSync())),
    );
  await loader.load();
}

Future<void> _settle(WidgetTester tester, {int rounds = 24}) async {
  for (var i = 0; i < rounds; i++) {
    await tester.runAsync(
      () => Future<void>.delayed(const Duration(milliseconds: 20)),
    );
    await tester.pump();
  }
}

ThemeData _promoTheme() {
  final base = buildAppTheme();
  return base.copyWith(
    textTheme: base.textTheme.apply(fontFamily: 'Promo'),
    primaryTextTheme: base.primaryTextTheme.apply(fontFamily: 'Promo'),
  );
}

// ---------------------------------------------------------------- 演示数据

class _Part {
  const _Part(this.pn, this.name, this.spec, this.voltage, this.lcsc,
      [this.tolerance = '']);
  final String pn;
  final String name; // 「大类 › 小类」
  final String spec;
  final String voltage;
  final String lcsc;
  final String tolerance;
}

const List<_Part> _parts = [
  _Part('10K', '电阻 › 贴片电阻', '0603', '', 'C25804', '1%'),
  _Part('4K7', '电阻 › 贴片电阻', '0603', '', 'C23162', '1%'),
  _Part('1K', '电阻 › 贴片电阻', '0603', '', 'C21190', '1%'),
  _Part('100R', '电阻 › 贴片电阻', '0603', '', 'C22775', '1%'),
  _Part('22R', '电阻 › 贴片电阻', '0805', '', 'C17561', '1%'),
  _Part('1M', '电阻 › 贴片电阻', '0603', '', 'C22935', '1%'),
  _Part('2K2', '电阻 › 贴片电阻', '0805', '', 'C25879', '1%'),
  _Part('100nF', '电容 › 贴片电容(MLCC)', '0603', '50V', 'C14663', '±10%'),
  _Part('1uF', '电容 › 贴片电容(MLCC)', '0603', '25V', 'C15849', '±10%'),
  _Part('10uF', '电容 › 贴片电容(MLCC)', '0805', '16V', 'C15850', '±20%'),
  _Part('22pF', '电容 › 贴片电容(MLCC)', '0603', '50V', 'C1804', '±5%'),
  _Part('4u7', '电容 › 贴片电容(MLCC)', '0805', '25V', 'C1779', '±10%'),
  _Part('SS34', '二极管 › 肖特基二极管', 'SMA', '40V', 'C8678'),
  _Part('1N4148W', '二极管 › 开关二极管', 'SOD-123', '100V', 'C81598'),
  _Part('B5819W', '二极管 › 肖特基二极管', 'SOD-123', '40V', 'C8598'),
  _Part('AO3400', '三极管 › MOS管', 'SOT-23', '30V', 'C20917'),
  _Part('2N7002', '三极管 › MOS管', 'SOT-23', '60V', 'C8545'),
  _Part('ESP32-C3-MINI-1', '其他 › 无线模块', 'SMD', '3.3V', 'C2934560'),
  _Part('AMS1117-3.3', '电源管理 › 线性稳压器(LDO)', 'SOT-223', '3.3V', 'C6186'),
  _Part('CH340C', '接口 › USB转串口', 'SOP-16', '3.3V', 'C84681'),
  _Part('NE5532', '运放 › 双运放', 'SOP-8', '±15V', 'C7972'),
  _Part('排针 2.54 单排', '连接器 › 排针', '1×40P', '', 'C2214'),
  _Part('XH2.54-4P', '连接器 › 线对板', '4P', '250V', 'C2015'),
  _Part('Type-C 16P', '连接器 › USB连接器', '母座', '', 'C2765186'),
  _Part('M3×8 螺丝', '五金 › 螺丝', '304不锈钢', '', ''),
  _Part('M3 螺母', '五金 › 螺母', '304不锈钢', '', ''),
  _Part('铜柱 M3×10', '五金 › 铜柱', '六角', '', ''),
  _Part('船型开关', '开关 › 船型开关', 'KCD1', '250V', ''),
  _Part('轻触开关', '开关 › 轻触开关', '6×6', '12V', ''),
  _Part('DC 座 5.5×2.1', '连接器 › DC电源座', '母座', '24V', ''),
];

/// 一盒的填充：(行, 列, 料号, 数量)
const List<List<Object>> _boxA = [
  [0, 0, '10K', 480], [0, 1, '4K7', 320], [0, 2, '1K', 500],
  [0, 3, '100R', 260], [0, 4, '22R', 120], [0, 5, '1M', 90],
  [0, 6, '2K2', 200], [1, 0, '100nF', 300], [1, 1, '1uF', 250],
  [1, 2, '10uF', 180], [1, 3, '22pF', 60], [1, 4, '4u7', 140],
  [2, 0, 'SS34', 100], [2, 1, '1N4148W', 150], [2, 2, 'B5819W', 80],
  [3, 0, 'AO3400', 70], [3, 1, '2N7002', 90], [4, 0, 'ESP32-C3-MINI-1', 2],
  [4, 1, 'AMS1117-3.3', 40], [4, 2, 'CH340C', 16], [4, 3, 'NE5532', 8],
];

const List<List<Object>> _boxB = [
  [0, 0, '排针 2.54 单排', 6], [0, 1, 'XH2.54-4P', 24],
  [0, 2, 'Type-C 16P', 12], [1, 0, 'M3×8 螺丝', 100],
  [1, 1, 'M3 螺母', 100], [1, 2, '铜柱 M3×10', 40],
  [2, 0, '船型开关', 10], [2, 1, '轻触开关', 60],
  [2, 2, 'DC 座 5.5×2.1', 8],
];

Map<String, dynamic> _promoSnapshot() {
  Map<String, dynamic> box(String uid, String name, int rows, int cols,
          int blocks, String note) =>
      {
        'uid': uid,
        'deleted': false,
        'name': name,
        'rows': rows,
        'cols': cols,
        'blocks': blocks,
        'block_width': 4,
        'cell_w': 25.0,
        'cell_h': 22.0,
        'note': note,
        'rect': [0, 0, 1, 1],
        'quad': null,
        'has_photo': false,
        'box_rev': 'rev-$uid',
      };

  Map<String, dynamic> cell(String boxUid, int row, int col, String pn, num qty,
          String spec, String voltage) =>
      {
        'box_uid': boxUid,
        'row': row,
        'col': col,
        'deleted': false,
        'cell': {
          'pn': pn,
          'qty': qty,
          'note': '',
          'spec': spec,
          'voltage': voltage,
        },
      };

  final parts = _parts
      .map((p) => {
            'pn': p.pn,
            'deleted': false,
            'name': p.name.split(' › ').last,
            'name_text': p.name,
            'spec': p.spec,
            'voltage': p.voltage,
            'unit': '个',
            'note': '',
            'lcsc': p.lcsc,
            'dielectric': '',
            'tolerance': p.tolerance,
            'link': '',
          })
      .toList();

  final specOf = {for (final p in _parts) p.pn: p};
  final cells = <Map<String, dynamic>>[];
  for (final row in _boxA) {
    final p = specOf[row[2]]!;
    cells.add(cell('box-a', row[0] as int, row[1] as int, p.pn, row[3] as num,
        p.spec, p.voltage));
  }
  for (final row in _boxB) {
    final p = specOf[row[2]]!;
    cells.add(cell('box-b', row[0] as int, row[1] as int, p.pn, row[3] as num,
        p.spec, p.voltage));
  }

  return {
    'api': 1,
    'schema': 2,
    'device': 'a1b2c3d4e5f6',
    'db_uuid': 'db-uuid',
    'app_version': '1.9.0',
    'server_time': '2026-11-09T08:00:00Z',
    'cursor': 'hlc-1000',
    'boxes': [
      box('box-a', 'A 盒 · 贴片料', 8, 7, 1, '工作台左侧'),
      box('box-b', 'B 盒 · 五金接插', 7, 4, 1, '抽屉第二层'),
      box('box-c', 'C 盒 · 0603 备料', 8, 7, 2, '按阻值排'),
    ],
    'cells': cells,
    'parts': parts,
    'pending': const [],
    'bom': const [],
    'counts': {
      'boxes': 3,
      'cells': cells.length,
      'parts': parts.length,
      'pending': 0,
      'bom': 0,
    },
    'bytes_hint': 4096,
  };
}

Future<AppState> _pumpApp(WidgetTester tester, LocalDatabase db, Widget home) async {
  tester.view.devicePixelRatio = _dpr;
  tester.view.physicalSize = _logical * _dpr;
  // 底下留出 34 逻辑像素：真机上那是手势条的位置，截图里也要留，
  // 否则底部页签会被裁在画面边缘上。
  tester.view.padding = const FakeViewPadding(bottom: 34 * _dpr);
  addTearDown(() {
    tester.view.resetPhysicalSize();
    tester.view.resetDevicePixelRatio();
    tester.view.resetPadding();
  });
  final app = AppState()..booting = false;
  app.database = db;
  app.conn = ConnState.online;
  app.mode = SyncMode.lan;
  await tester.pumpWidget(
    AppScope(
      state: app,
      child: MaterialApp(
        theme: _promoTheme(),
        debugShowCheckedModeBanner: false,
        home: home,
      ),
    ),
  );
  await _settle(tester);
  return app;
}

void main() {
  setUpAll(() async {
    sqfliteFfiInit();
    databaseFactory = databaseFactoryFfi;
    await _loadFont('Promo', '$_fontDir\\simhei.ttf');
    await _loadFont('MaterialIcons', _iconFont);
  });

  Future<LocalDatabase> openDb(WidgetTester tester) async {
    final dir = Directory.systemTemp.createTempSync('promo_shots');
    final original = PathProviderPlatform.instance;
    PathProviderPlatform.instance = _FakePathProvider(dir.path);
    addTearDown(() => PathProviderPlatform.instance = original);
    late LocalDatabase db;
    await tester.runAsync(() async {
      db = await LocalDatabase.openInMemory();
      await db.applySnapshot(_promoSnapshot());
    });
    return db;
  }

  testWidgets('宣传图：首页搜索', (tester) async {
    final db = await openDb(tester);
    await _pumpApp(tester, db, const HomeShell());
    await expectLater(
      find.byType(MaterialApp),
      matchesGoldenFile('promo/phone_home.png'),
    );
  });

  testWidgets('宣传图：格位图', (tester) async {
    final db = await openDb(tester);
    final boxes = await tester.runAsync(() => db.boxes());
    final boxA = boxes!.firstWhere((b) => b.name.contains('A 盒'));
    await _pumpApp(
      tester,
      db,
      Scaffold(body: SafeArea(child: BoxGridPage(box: boxA))),
    );
    await expectLater(
      find.byType(MaterialApp),
      matchesGoldenFile('promo/phone_grid.png'),
    );
  });

  testWidgets('宣传图：待入库', (tester) async {
    final db = await openDb(tester);
    await tester.runAsync(() async {
      await db.addPending(
        pn: '100nF',
        qty: 200,
        spec: '0603',
        name: '贴片电容(MLCC)',
        lcsc: 'C14663',
      );
      await db.addPending(
        pn: '10K',
        qty: 100,
        spec: '0603',
        name: '贴片电阻',
        lcsc: 'C25804',
      );
      await db.addPending(
        pn: 'SS34',
        qty: 100,
        spec: 'SMA',
        name: '肖特基二极管',
        lcsc: 'C8678',
      );
      await db.addPending(
        pn: 'ESP32-C3-MINI-1',
        qty: 2,
        spec: 'SMD',
        name: '无线模块',
        lcsc: 'C2934560',
      );
      await db.addPending(
        pn: 'AMS1117-3.3',
        qty: 40,
        spec: 'SOT-223',
        name: '线性稳压器(LDO)',
        lcsc: 'C6186',
      );
      await db.addPending(
        pn: 'CH340C',
        qty: 16,
        spec: 'SOP-16',
        name: 'USB转串口',
        lcsc: 'C84681',
      );
      await db.addPending(
        pn: '排针 2.54 单排',
        qty: 5,
        spec: '1×40P',
        name: '排针',
        lcsc: 'C2214',
      );
    });
    await _pumpApp(tester, db, const HomeShell(initialIndex: 2));
    await expectLater(
      find.byType(MaterialApp),
      matchesGoldenFile('promo/phone_pending.png'),
    );
  });
}
