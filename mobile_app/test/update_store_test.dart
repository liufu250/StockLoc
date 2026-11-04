// 已下载待安装包的复用：记录持久化、命中不重下、sha256/版本不匹配时清理、
// 文件被系统清掉时的提示，以及「重进 App 直接看到安装按钮」。
import 'dart:convert';
import 'dart:io';

import 'package:crypto/crypto.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/models.dart';
import 'package:stockloc_mobile/pages/settings_page.dart';
import 'package:stockloc_mobile/session.dart';
import 'package:stockloc_mobile/theme.dart';
import 'package:stockloc_mobile/update_store.dart';
import 'package:stockloc_mobile/widgets.dart';

String sha256Of(List<int> bytes) => sha256.convert(bytes).toString();

AppRelease releaseOf(
  List<int> bytes, {
  int versionCode = 5,
  String versionName = '1.0.4',
  String? sha,
}) =>
    AppRelease(
      hasUpdateMeta: true,
      versionName: versionName,
      versionCode: versionCode,
      size: bytes.length,
      sha256: sha ?? sha256Of(bytes),
      notes: '',
      publishedAt: '2026-10-31T12:00:00Z',
      downloadUrl: '/api/app/download/$versionCode',
    );

/// 直接返回给定结论的待安装包存取：避免 widget 测试里做真实文件 I/O。
class _StaticStore extends PendingUpdateStore {
  _StaticStore(this.result);

  final PendingApkResult result;

  @override
  Future<PendingApkResult> load() async => result;

  @override
  Future<void> discard(PendingUpdate record) async {}
}
void main() {
  late Directory dir;
  late PendingUpdateStore store;

  setUp(() async {
    dir = await Directory.systemTemp.createTemp('stockloc_pending');
    store = PendingUpdateStore(directory: () async => dir);
  });

  tearDown(() async {
    if (dir.existsSync()) await dir.delete(recursive: true);
  });

  Future<PendingUpdate> saveApk(
    List<int> bytes, {
    int versionCode = 5,
    String? sha,
  }) async {
    final file = File('${dir.path}/stockloc-$versionCode.apk')
      ..writeAsBytesSync(bytes);
    final record = PendingUpdate(
      versionCode: versionCode,
      versionName: '1.0.4',
      path: file.path,
      size: bytes.length,
      sha256: sha ?? sha256Of(bytes),
      downloadedAt: '2026-10-31T12:00:00.000',
    );
    await store.write(record);
    return record;
  }

  test('记录写进 updates/pending.json，读回来字段一致', () async {
    final bytes = utf8.encode('fake apk');
    await saveApk(bytes);

    final json = jsonDecode(
      await File('${dir.path}/pending.json').readAsString(),
    ) as Map;
    expect(json['version_code'], 5);
    expect(json['size'], bytes.length);
    expect(json['sha256'], sha256Of(bytes));

    final record = await store.read();
    expect(record, isNotNull);
    expect(record!.path, endsWith('stockloc-5.apk'));
  });

  test('命中：已经下过同一个包 → 直接可装，不再下载、不留 .part', () async {
    final bytes = List<int>.generate(4096, (i) => i % 256);
    final release = releaseOf(bytes);
    await saveApk(bytes);

    final result = await findReusableApk(store, release);
    expect(result.issue, isNull);
    expect(result.apk, isNotNull);
    expect(result.apk!.file.readAsBytesSync(), bytes);
    expect(result.apk!.record.versionCode, release.versionCode);
    // 复用本地文件，不会有下载中的临时文件
    expect(File('${result.apk!.file.path}.part').existsSync(), isFalse);
  });

  test('电脑上换了包（sha256 不同）→ 删掉本地包，允许重下', () async {
    final oldBytes = List<int>.generate(1024, (i) => i % 251);
    final newBytes = List<int>.generate(1024, (i) => i % 253);
    final record = await saveApk(oldBytes);

    final result = await findReusableApk(store, releaseOf(newBytes));
    expect(result.apk, isNull);
    expect(File(record.path).existsSync(), isFalse);
    expect(await store.read(), isNull);
  });

  test('版本对不上 → 清理旧包', () async {
    final bytes = List<int>.generate(512, (i) => i % 249);
    final record = await saveApk(bytes, versionCode: 4);

    final result =
        await findReusableApk(store, releaseOf(bytes, versionCode: 5));
    expect(result.apk, isNull);
    expect(File(record.path).existsSync(), isFalse);
  });

  test('装之前复核 sha256 不通过 → 删包清记录并给出提示', () async {
    final bytes = List<int>.generate(512, (i) => i % 247);
    final record = await saveApk(bytes, sha: 'deadbeef' * 8);

    final loaded = await store.load();
    expect(loaded.apk, isNotNull);
    final verified = await store.verify(loaded.apk!);
    expect(verified.apk, isNull);
    expect(verified.issue, contains('校验不通过'));
    expect(File(record.path).existsSync(), isFalse);
    expect(await store.read(), isNull);
  });

  test('文件被系统清掉 → 提示重新下载，并清掉记录', () async {
    final bytes = List<int>.generate(512, (i) => i % 241);
    final record = await saveApk(bytes);
    File(record.path).deleteSync();

    final result = await store.load();
    expect(result.apk, isNull);
    expect(result.issue, contains('安装包没了'));
    expect(await store.read(), isNull);
  });

  test('文件长度对不上（写到一半被清理）→ 清理并提示重下', () async {
    final bytes = List<int>.generate(4096, (i) => i % 239);
    final record = await saveApk(bytes);
    File(record.path).writeAsBytesSync(bytes.sublist(0, 100));

    final result = await store.load();
    expect(result.apk, isNull);
    expect(result.issue, contains('不完整'));
    expect(File(record.path).existsSync(), isFalse);
  });

  testWidgets('重进 App（设置页启动）时，本地有下好的包就直接显示安装按钮', (tester) async {
    final root = Directory.systemTemp.createTempSync('stockloc_pending_ui');
    final bytes = List<int>.generate(2048, (i) => i % 233);
    final file = File('${root.path}/stockloc-5.apk')
      ..writeAsBytesSync(bytes);
    final record = PendingUpdate(
      versionCode: 5,
      versionName: '1.0.4',
      path: file.path,
      size: bytes.length,
      sha256: sha256Of(bytes),
      downloadedAt: '2026-10-31T12:00:00.000',
    );
    final store =
        _StaticStore(PendingApkResult.ready(PendingApk(record, file)));
    addTearDown(() {
      try {
        if (root.existsSync()) root.deleteSync(recursive: true);
      } on FileSystemException {
        // Windows 上偶尔还有句柄没释放，临时目录留给系统清理
      }
    });

    final state = AppState()
      ..booting = false
      ..versionName = '1.0.3'
      ..versionCode = 4
      ..session = Session(
        baseUrl: 'http://127.0.0.1:8760',
        token: 'TOK',
        tokenId: '3f9a1c2e',
        serverName: '库位管家 StockLoc',
        api: 1,
        deviceName: 'Pixel 8',
        pairedAt: '2026-10-31T04:36:17Z',
      );

    await tester.pumpWidget(
      AppScope(
        state: state,
        child: MaterialApp(
          theme: buildAppTheme(),
          home: SettingsPage(store: store),
        ),
      ),
    );
    await tester.pump(); // 等 _restorePending 的 async 回调 setState

    // 设置页在「版本与更新」前面还有画质等卡片，安装按钮可能在首屏之外
    await tester.scrollUntilVisible(
      find.text('安装更新（1.0.4）'),
      240,
      scrollable: find.byType(Scrollable).first,
    );

    // 没有再走「检查更新 → 下载」：按钮直接就是安装已下好的包
    expect(find.text('安装更新（1.0.4）'), findsOneWidget);
    expect(find.textContaining('安装包已经下载好了'), findsOneWidget);
    expect(find.text('待安装 1.0.4'), findsOneWidget);
  });
}
