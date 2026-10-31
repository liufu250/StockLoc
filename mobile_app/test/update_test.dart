// OTA 自更新：版本比较、接口路径与 401、download_url 拼接、sha256 校验、
// 下载（进度 / 断点续传 / 服务端不认 Range）。
import 'dart:convert';
import 'dart:io';

import 'package:crypto/crypto.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:path_provider_platform_interface/path_provider_platform_interface.dart';
import 'package:stockloc_mobile/api.dart';
import 'package:stockloc_mobile/models.dart';
import 'package:stockloc_mobile/update.dart';

Map<String, dynamic> fixture(String name) =>
    jsonDecode(File('test/fixtures/$name').readAsStringSync())
        as Map<String, dynamic>;

http.Response jsonResponse(String name, [int status = 200]) => http.Response(
  File('test/fixtures/$name').readAsStringSync(),
  status,
  headers: {'content-type': 'application/json; charset=utf-8'},
);

String sha256Of(List<int> bytes) => sha256.convert(bytes).toString();

AppRelease releaseOf(List<int> bytes, {int versionCode = 2, String? sha}) =>
    AppRelease(
      hasUpdateMeta: true,
      versionName: '1.0.1',
      versionCode: versionCode,
      size: bytes.length,
      sha256: sha ?? sha256Of(bytes),
      notes: '',
      publishedAt: '2026-10-31T12:00:00Z',
      downloadUrl: '/api/app/download/$versionCode',
    );

/// 假路径提供者：Windows 上测试跑不到 Android 插件，只能替换平台实现，
/// 用来验证 OTA 目录确实取的是 ApplicationSupport 而不是 cache。
class _FakePathProvider extends PathProviderPlatform {
  _FakePathProvider({required this.support, required this.cache});

  final String support;
  final String cache;

  @override
  Future<String?> getApplicationSupportPath() async => support;

  @override
  Future<String?> getApplicationDocumentsPath() async => support;

  @override
  Future<String?> getApplicationCachePath() async => cache;

  @override
  Future<String?> getTemporaryPath() async => cache;

  @override
  Future<String?> getLibraryPath() async => support;

  @override
  Future<String?> getDownloadsPath() async => support;
}

/// 按小块吐字节的假客户端：模拟服务端按 256 KB / TCP 分片发流。
class _ChunkedClient extends http.BaseClient {
  _ChunkedClient(this.chunks, {required this.contentLength, this.onChunk});

  final List<List<int>> chunks;
  final int contentLength;
  final void Function()? onChunk;

  @override
  Future<http.StreamedResponse> send(http.BaseRequest request) async {
    Stream<List<int>> body() async* {
      for (final chunk in chunks) {
        onChunk?.call();
        yield chunk;
      }
    }

    return http.StreamedResponse(
      body(),
      200,
      contentLength: contentLength,
      request: request,
    );
  }
}

void main() {
  const base = 'http://192.168.1.5:8760';

  group('版本比较（只有 version_code 更大才算更新）', () {
    final release = AppRelease.fromJson(fixture('app_latest.json'));

    test('接口字段解析', () {
      expect(release.hasUpdateMeta, isTrue);
      expect(release.versionName, '1.0.1');
      expect(release.versionCode, 2);
      expect(release.size, 52000000);
      expect(release.sizeText, '49.6 MB');
      expect(release.downloadUrl, '/api/app/download/2');
    });

    test('本机 code 1 → 有更新；本机 2 / 3 → 没有', () {
      expect(release.isNewerThan(1), isTrue);
      expect(release.isNewerThan(2), isFalse);
      expect(release.isNewerThan(3), isFalse);
    });

    test('电脑上还没发布时 has_update_meta=false，不比版本', () {
      final none = AppRelease.fromJson(fixture('app_latest_none.json'));
      expect(none.hasUpdateMeta, isFalse);
      expect(none.isNewerThan(0), isFalse);
    });
  });

  group('GET /api/app/latest', () {
    test('带 token、路径正确', () async {
      late http.Request seen;
      final api = ApiClient(
        baseUrl: base,
        token: 'TOK',
        client: MockClient((request) async {
          seen = request;
          return jsonResponse('app_latest.json');
        }),
      );
      final release = await api.latestAppRelease();
      expect(seen.url.toString(), '$base/api/app/latest');
      expect(seen.headers['Authorization'], 'Bearer TOK');
      expect(release.versionCode, 2);
    });

    test('401 → unauthorized，并且通知上层回配对页', () async {
      var unauthorized = 0;
      final api = ApiClient(
        baseUrl: base,
        token: 'TOK',
        client: MockClient(
          (_) async => jsonResponse('error_unauthorized.json', 401),
        ),
        onUnauthorized: () => unauthorized++,
      );
      await expectLater(
        api.latestAppRelease(),
        throwsA(
          isA<ApiException>().having((e) => e.code, 'code', 'unauthorized'),
        ),
      );
      expect(unauthorized, 1);
    });

    test('下载接口 401 也一样（token 失效不能静默）', () async {
      var unauthorized = 0;
      final api = ApiClient(
        baseUrl: base,
        token: 'TOK',
        client: MockClient(
          (_) async => jsonResponse('error_unauthorized.json', 401),
        ),
        onUnauthorized: () => unauthorized++,
      );
      await expectLater(
        api.openDownload('/api/app/download/2'),
        throwsA(
          isA<ApiException>().having((e) => e.code, 'code', 'unauthorized'),
        ),
      );
      expect(unauthorized, 1);
    });
  });

  test('download_url 是相对路径，拼成 base_url 绝对地址', () {
    final api = ApiClient(baseUrl: '192.168.1.5', token: 'TOK');
    expect(
      api.url('/api/app/download/2'),
      'http://192.168.1.5:8760/api/app/download/2',
    );
  });

  group('sha256 校验', () {
    test('一致就通过', () async {
      final dir = await Directory.systemTemp.createTemp('stockloc_sha_ok');
      addTearDown(() => dir.delete(recursive: true));
      final bytes = utf8.encode('real apk');
      final apk = File('${dir.path}/a.apk')..writeAsBytesSync(bytes);
      await verifyApkSha256(apk, sha256Of(bytes).toUpperCase());
      expect(apk.existsSync(), isTrue);
    });

    test('不一致 → 删掉文件并抛 UpdateException(sha256)', () async {
      final dir = await Directory.systemTemp.createTemp('stockloc_sha_bad');
      addTearDown(() => dir.delete(recursive: true));
      final apk = File('${dir.path}/a.apk')
        ..writeAsBytesSync(utf8.encode('下载了一半的包'));
      await expectLater(
        verifyApkSha256(apk, sha256Of(utf8.encode('真正的包'))),
        throwsA(isA<UpdateException>().having((e) => e.code, 'code', 'sha256')),
      );
      // 校验不过就删掉，不能把坏包交给系统安装器
      expect(apk.existsSync(), isFalse);
    });
  });

  group('下载 APK', () {
    test('成功：写进 updates/ 目录、报进度、校验后 .part 不留下', () async {
      final dir = await Directory.systemTemp.createTemp('stockloc_dl_ok');
      addTearDown(() => dir.delete(recursive: true));
      final bytes = List<int>.generate(4096, (i) => i % 256);
      final progress = <DownloadProgress>[];
      final api = ApiClient(
        baseUrl: base,
        token: 'TOK',
        client: MockClient((request) async {
          expect(request.headers['Range'], isNull);
          expect(request.url.path, '/api/app/download/2');
          expect(request.headers['Authorization'], 'Bearer TOK');
          return http.Response.bytes(
            bytes,
            200,
            headers: {'content-length': '${bytes.length}'},
          );
        }),
      );

      final file = await ApkDownloader(
        api,
        directory: () async => dir,
      ).download(releaseOf(bytes), onProgress: progress.add);

      expect(file.path, '${dir.path}/stockloc-2.apk');
      expect(file.lengthSync(), bytes.length);
      expect(File('${file.path}.part').existsSync(), isFalse);
      expect(progress.last.received, bytes.length);
      expect(progress.last.fraction, 1.0);
      expect(
        progress.last.text,
        startsWith(
          '${formatBytes(bytes.length)} / ${formatBytes(bytes.length)}（100%）',
        ),
      );
    });

    test('断点续传：有 .part 就带 Range，206 接着写', () async {
      final dir = await Directory.systemTemp.createTemp('stockloc_dl_resume');
      addTearDown(() => dir.delete(recursive: true));
      final bytes = List<int>.generate(1000, (i) => i % 251);
      // 上次下到 400 字节就断了
      File('${dir.path}/stockloc-2.apk.part')
          .writeAsBytesSync(bytes.sublist(0, 400));

      var requests = 0;
      final api = ApiClient(
        baseUrl: base,
        token: 'TOK',
        client: MockClient((request) async {
          requests++;
          expect(request.headers['Range'], 'bytes=400-');
          final rest = bytes.sublist(400);
          return http.Response.bytes(
            rest,
            206,
            headers: {'content-length': '${rest.length}'},
          );
        }),
      );

      final file = await ApkDownloader(
        api,
        directory: () async => dir,
      ).download(releaseOf(bytes));

      expect(requests, 1);
      expect(file.readAsBytesSync(), bytes);
    });

    test('服务端不认 Range（回 200 整包）时整包覆盖写，不会拼出坏包', () async {
      final dir = await Directory.systemTemp.createTemp('stockloc_dl_range');
      addTearDown(() => dir.delete(recursive: true));
      final bytes = List<int>.generate(1000, (i) => i % 251);
      File('${dir.path}/stockloc-2.apk.part')
          .writeAsBytesSync(bytes.sublist(0, 400));

      var requests = 0;
      final api = ApiClient(
        baseUrl: base,
        token: 'TOK',
        client: MockClient((request) async {
          requests++;
          expect(request.headers['Range'], 'bytes=400-');
          return http.Response.bytes(
            bytes,
            200,
            headers: {'content-length': '${bytes.length}'},
          );
        }),
      );

      final file = await ApkDownloader(
        api,
        directory: () async => dir,
      ).download(releaseOf(bytes));

      expect(requests, 1);
      expect(file.readAsBytesSync(), bytes);
    });

    test('sha256 对不上：删掉包，抛 UpdateException', () async {
      final dir = await Directory.systemTemp.createTemp('stockloc_dl_sha');
      addTearDown(() => dir.delete(recursive: true));
      final bytes = List<int>.generate(512, (i) => i % 256);
      final api = ApiClient(
        baseUrl: base,
        token: 'TOK',
        client: MockClient(
          (_) async => http.Response.bytes(
            bytes,
            200,
            headers: {'content-length': '${bytes.length}'},
          ),
        ),
      );

      await expectLater(
        ApkDownloader(
          api,
          directory: () async => dir,
        ).download(releaseOf(bytes, sha: sha256Of([1, 2, 3]))),
        throwsA(isA<UpdateException>().having((e) => e.code, 'code', 'sha256')),
      );
      expect(File('${dir.path}/stockloc-2.apk').existsSync(), isFalse);
      expect(File('${dir.path}/stockloc-2.apk.part').existsSync(), isFalse);
    });

    test('下完长度和接口说的 size 不一致 → 保留 .part 等重试', () async {
      final dir = await Directory.systemTemp.createTemp('stockloc_dl_short');
      addTearDown(() => dir.delete(recursive: true));
      final bytes = List<int>.generate(300, (i) => i % 256);
      final release = AppRelease(
        hasUpdateMeta: true,
        versionName: '1.0.1',
        versionCode: 2,
        size: bytes.length + 100, // 接口说更大
        sha256: sha256Of(bytes),
        notes: '',
        publishedAt: '',
        downloadUrl: '/api/app/download/2',
      );
      final api = ApiClient(
        baseUrl: base,
        token: 'TOK',
        client: MockClient(
          (_) async => http.Response.bytes(
            bytes,
            200,
            headers: {'content-length': '${bytes.length}'},
          ),
        ),
      );

      await expectLater(
        ApkDownloader(api, directory: () async => dir).download(release),
        throwsA(
          isA<UpdateException>().having((e) => e.code, 'code', 'incomplete'),
        ),
      );
      expect(File('${dir.path}/stockloc-2.apk.part').existsSync(), isTrue);
    });
  });

  group('进度节流与速度', () {
    test('200ms 内多次回调只放行一次；到 200ms 或攒够 1MB 才再放行', () {
      var now = DateTime(2026, 1, 1, 12);
      final throttle = ProgressThrottle(clock: () => now);

      expect(throttle.shouldEmit(0), isTrue);
      for (var i = 1; i < 200; i++) {
        now = now.add(const Duration(milliseconds: 1));
        expect(throttle.shouldEmit(i * 1024), isFalse,
            reason: '第 $i 次回调离上次不到 200ms，也不到 1MB');
      }
      now = now.add(const Duration(milliseconds: 10));
      expect(throttle.shouldEmit(300 * 1024), isTrue);
    });

    test('字节数攒够 1MB 也放行（网速很快时界面不会几秒不动）', () {
      var now = DateTime(2026, 1, 1, 12);
      final throttle = ProgressThrottle(clock: () => now);
      expect(throttle.shouldEmit(0), isTrue);

      now = now.add(const Duration(milliseconds: 10));
      expect(throttle.shouldEmit(512 * 1024), isFalse);
      expect(throttle.shouldEmit(1024 * 1024), isTrue);
    });

    test('进度文案带实时速度（MB/s）', () {
      const progress = DownloadProgress(
        2 * 1024 * 1024,
        4 * 1024 * 1024,
        bytesPerSecond: 3.5 * 1024 * 1024,
      );
      expect(progress.text, contains('3.5 MB/s'));
      expect(progress.text, contains('50%'));
    });

    test('8KB 分片：下载回调被节流，不是每片一次（对照：不节流每片都回调）', () async {
      final dir = await Directory.systemTemp.createTemp('stockloc_throttle');
      addTearDown(() => dir.delete(recursive: true));

      const chunkSize = 8 * 1024;
      const chunkCount = 1024; // 8 MB
      final bytes =
          List<int>.generate(chunkSize * chunkCount, (i) => i % 256);
      final chunks = [
        for (var i = 0; i < chunkCount; i++)
          bytes.sublist(i * chunkSize, (i + 1) * chunkSize),
      ];
      final release = releaseOf(bytes);
      var now = DateTime(2026, 1, 1, 12);

      Future<List<DownloadProgress>> run(ProgressThrottle? throttle) async {
        final progress = <DownloadProgress>[];
        final api = ApiClient(
          baseUrl: base,
          token: 'TOK',
          client: _ChunkedClient(
            chunks,
            contentLength: bytes.length,
            onChunk: () => now = now.add(const Duration(milliseconds: 1)),
          ),
        );
        final file = await ApkDownloader(
          api,
          directory: () async => dir,
          throttle: throttle,
          clock: () => now,
        ).download(release, onProgress: progress.add);
        expect(file.readAsBytesSync(), bytes);
        return progress;
      }

      final throttled = await run(null);
      // 1024 个分片，按 200ms / 1MB 节流：放行次数远小于分片数
      expect(throttled.length, lessThan(100));
      expect(throttled.length, greaterThan(2));
      expect(throttled.last.received, bytes.length);
      expect(throttled.any((p) => p.bytesPerSecond != null), isTrue);

      final raw = await run(
        ProgressThrottle(
          interval: Duration.zero,
          byteStep: 1,
          clock: () => now,
        ),
      );
      // 对照组：每个分片都回调（就是「下载时整页重建上千次」的来源）
      expect(raw.length, greaterThan(chunkCount));
    });

    test('OTA 目录在 ApplicationSupport 下，不是会被系统清理的 cache', () async {
      final root = await Directory.systemTemp.createTemp('stockloc_paths');
      addTearDown(() => root.delete(recursive: true));
      final original = PathProviderPlatform.instance;
      PathProviderPlatform.instance = _FakePathProvider(
        support: '${root.path}/support',
        cache: '${root.path}/cache',
      );
      addTearDown(() => PathProviderPlatform.instance = original);

      final dir = await defaultUpdatesDirectory();
      expect(dir.path, '${root.path}/support/updates');
      expect(dir.path, isNot(contains('cache')));
      expect(dir.existsSync(), isTrue);
    });
  });
}
