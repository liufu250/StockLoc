// OTA 自更新：版本比较、接口路径与 401、download_url 拼接、sha256 校验、
// 下载（进度 / 断点续传 / 服务端不认 Range）。
import 'dart:convert';
import 'dart:io';

import 'package:crypto/crypto.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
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
        '${formatBytes(bytes.length)} / ${formatBytes(bytes.length)}（100%）',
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
}
