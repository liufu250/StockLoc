// 公网统一清单（手机端）：地址白名单、清单解析、两路更新取新、公网下载。
//
// 用一个假的 http.Client 拦请求，不联网；APK 内容只用几十字节。
import 'dart:convert';
import 'dart:io';

import 'package:crypto/crypto.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:stockloc_mobile/models.dart';
import 'package:stockloc_mobile/online_update.dart';
import 'package:stockloc_mobile/update.dart';

const String kApkUrl =
    'https://gitee.com/lfsm66/YuanJianCunChu/releases/download/v1.2.0/app-29.apk';

Map<String, dynamic> manifestOf({
  String url = kApkUrl,
  Object? size = 1234,
  String sha = _sha,
  Object? code = 29,
  String version = '1.2.1',
  String notes = '三端一起发',
}) =>
    {
      'version': '1.2.0',
      'notes': notes,
      'published_at': '2026-11-10T12:00:00+08:00',
      'platforms': {
        'android': {
          'version': version,
          'version_code': code,
          'kind': 'apk',
          'size': size,
          'sha256': sha,
          'url': url,
        },
      },
    };

const String _sha =
    '0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef';

http.Response jsonResponse(Object body, [int status = 200]) => http.Response(
      jsonEncode(body),
      status,
      headers: {'content-type': 'application/json; charset=utf-8'},
    );

void main() {
  group('checkReleaseUrl', () {
    test('接受本仓库的 Release 附件地址', () {
      expect(checkReleaseUrl(kApkUrl), kApkUrl);
      expect(checkReleaseUrl('  $kApkUrl  '), kApkUrl);
    });

    test('拒绝非 https / 别的域名 / 别的仓库 / 空地址', () {
      expect(checkReleaseUrl(''), '');
      expect(
        checkReleaseUrl('http://gitee.com/lfsm66/YuanJianCunChu/releases/download/v1/app-29.apk'),
        '',
      );
      expect(
        checkReleaseUrl('https://evil.example.com/lfsm66/YuanJianCunChu/releases/download/v1/app-29.apk'),
        '',
      );
      expect(
        checkReleaseUrl('https://gitee.com/other/repo/releases/download/v1/app-29.apk'),
        '',
      );
      // raw 上的文件不是 release 附件，不能当安装包
      expect(
        checkReleaseUrl('https://gitee.com/lfsm66/YuanJianCunChu/raw/main/app-29.apk'),
        '',
      );
    });
  });

  group('parseAndroidRelease', () {
    test('正常清单', () {
      final release = parseAndroidRelease(manifestOf())!;
      expect(release.hasUpdateMeta, isTrue);
      expect(release.versionName, '1.2.1');
      expect(release.versionCode, 29);
      expect(release.size, 1234);
      expect(release.sha256, _sha);
      expect(release.downloadUrl, kApkUrl);
      expect(release.notes, '三端一起发');
      expect(release.publishedAt, '2026-11-10T12:00:00+08:00');
    });

    test('没有 platforms.android → null（不猜别的地址）', () {
      expect(parseAndroidRelease({'version': '1.2.0'}), isNull);
      expect(
        parseAndroidRelease({
          'version': '1.2.0',
          'platforms': {
            'windows': {'url': kApkUrl},
          },
        }),
        isNull,
      );
    });

    test('字段不合法 → null', () {
      expect(parseAndroidRelease(manifestOf(sha: '')), isNull);
      expect(parseAndroidRelease(manifestOf(sha: 'abc')), isNull);
      expect(parseAndroidRelease(manifestOf(size: 0)), isNull);
      expect(parseAndroidRelease(manifestOf(code: 0)), isNull);
      expect(parseAndroidRelease(manifestOf(url: '/api/app/download/29')), isNull);
      expect(
        parseAndroidRelease(manifestOf(url: 'https://gitee.com/x/y/releases/download/v1/a.apk')),
        isNull,
      );
    });

    test('字符串数字也能读，缺 version 时退回顶层 version', () {
      final release = parseAndroidRelease(
        manifestOf(size: '2048', code: '30', version: ''),
      )!;
      expect(release.size, 2048);
      expect(release.versionCode, 30);
      expect(release.versionName, '1.2.0');
    });

    test('sha256 统一小写，方便和计算结果比', () {
      final release = parseAndroidRelease(manifestOf(sha: _sha.toUpperCase()))!;
      expect(release.sha256, _sha);
    });
  });

  group('fetchOnlineAndroidRelease', () {
    test('200 + 合法清单', () async {
      final client = MockClient((request) async {
        expect(request.url.toString(), kManifestUrl);
        return jsonResponse(manifestOf());
      });
      final release = await fetchOnlineAndroidRelease(client: client);
      expect(release, isNotNull);
      expect(release!.versionCode, 29);
    });

    test('清单里没有安卓包 → null（不是错误）', () async {
      final client = MockClient((_) async => jsonResponse({'version': '1.2.0'}));
      expect(await fetchOnlineAndroidRelease(client: client), isNull);
    });

    test('HTTP 404 / 坏 JSON / 超大响应都报错', () async {
      expect(
        () => fetchOnlineAndroidRelease(
          client: MockClient((_) async => http.Response('nope', 404)),
        ),
        throwsA(isA<UpdateException>()),
      );
      expect(
        () => fetchOnlineAndroidRelease(
          client: MockClient((_) async => http.Response('{', 200)),
        ),
        throwsA(isA<UpdateException>()),
      );
      expect(
        () => fetchOnlineAndroidRelease(
          client: MockClient(
            (_) async => http.Response('x' * (kManifestMaxBytes + 1), 200),
          ),
        ),
        throwsA(isA<UpdateException>()),
      );
    });

    test('清单地址必须是 https', () async {
      expect(
        () => fetchOnlineAndroidRelease(
          client: MockClient((_) async => jsonResponse(manifestOf())),
          manifestUrl: 'http://gitee.com/lfsm66/YuanJianCunChu/raw/main/update.json',
        ),
        throwsA(isA<UpdateException>()),
      );
    });
  });

  group('pickNewerRelease', () {
    AppRelease rel(int code) => AppRelease(
          hasUpdateMeta: true,
          versionName: '1.0.$code',
          versionCode: code,
          size: 10,
          sha256: _sha,
          notes: '',
          publishedAt: '',
          downloadUrl: '/api/app/download/$code',
        );

    test('取 versionCode 大的那个', () {
      expect(pickNewerRelease(rel(3), rel(4))!.versionCode, 4);
      expect(pickNewerRelease(rel(5), rel(4))!.versionCode, 5);
      expect(pickNewerRelease(null, rel(4))!.versionCode, 4);
      expect(pickNewerRelease(rel(4), null)!.versionCode, 4);
      expect(pickNewerRelease(null, null), isNull);
    });

    test('电脑端没发包时用公网那份', () {
      final empty = AppRelease(
        hasUpdateMeta: false,
        versionName: '',
        versionCode: 0,
        size: 0,
        sha256: '',
        notes: '',
        publishedAt: '',
        downloadUrl: '',
      );
      expect(pickNewerRelease(empty, rel(7))!.versionCode, 7);
      expect(pickNewerRelease(rel(7), empty)!.versionCode, 7);
    });
  });

  group('httpDownloadOpener', () {
    test('带 Range 续传，且不带配对 token', () async {
      late http.Request seen;
      final client = MockClient((request) async {
        seen = request;
        return http.Response.bytes(List.filled(8, 7), 206);
      });
      final response = await httpDownloadOpener(client)(kApkUrl, from: 16);
      expect(seen.headers['Range'], 'bytes=16-');
      expect(seen.headers.containsKey('Authorization'), isFalse);
      expect(response.statusCode, 206);
    });

    test('非 https 直接拒绝', () async {
      final client = MockClient((_) async => http.Response('', 200));
      expect(
        () => httpDownloadOpener(client)('http://gitee.com/a.apk'),
        throwsA(isA<UpdateException>()),
      );
    });

    test('5xx 报错、416 交给上层重下', () async {
      expect(
        () => httpDownloadOpener(
          MockClient((_) async => http.Response('boom', 500)),
        )(kApkUrl),
        throwsA(isA<UpdateException>()),
      );
      final response = await httpDownloadOpener(
        MockClient((_) async => http.Response('', 416)),
      )(kApkUrl);
      expect(response.statusCode, 416);
    });
  });

  group('公网包下载（走 opener，不依赖电脑端）', () {
    test('下载 + sha256 校验通过', () async {
      final bytes = List<int>.generate(4096, (index) => index % 251);
      final digest = sha256.convert(bytes).toString();
      final dir = Directory.systemTemp.createTempSync('stockloc_ota_');
      addTearDown(() {
        try {
          if (dir.existsSync()) dir.deleteSync(recursive: true);
        } on FileSystemException {
          // Windows 上句柄偶尔没释放，留给系统清理
        }
      });
      final release = AppRelease(
        hasUpdateMeta: true,
        versionName: '1.2.1',
        versionCode: 29,
        size: bytes.length,
        sha256: digest,
        notes: '',
        publishedAt: '',
        downloadUrl: kApkUrl,
      );
      final client = MockClient((request) async {
        expect(request.headers['Range'], isNull, reason: '首次下载不该带 Range');
        return http.Response.bytes(bytes, 200);
      });
      final file = await ApkDownloader(
        null,
        directory: () async => dir,
        opener: httpDownloadOpener(client),
      ).download(release);
      expect(file.lengthSync(), bytes.length);
      expect(await sha256OfFile(file), digest);
    });

    test('sha256 对不上要删掉半截包', () async {
      final dir = Directory.systemTemp.createTempSync('stockloc_ota_');
      addTearDown(() {
        try {
          if (dir.existsSync()) dir.deleteSync(recursive: true);
        } on FileSystemException {
          // 同上
        }
      });
      final release = AppRelease(
        hasUpdateMeta: true,
        versionName: '1.2.1',
        versionCode: 30,
        size: 4,
        sha256: _sha,
        notes: '',
        publishedAt: '',
        downloadUrl: kApkUrl,
      );
      final client = MockClient((_) async => http.Response.bytes([1, 2, 3, 4], 200));
      await expectLater(
        ApkDownloader(
          null,
          directory: () async => dir,
          opener: httpDownloadOpener(client),
        ).download(release),
        throwsA(isA<UpdateException>()),
      );
      expect(dir.listSync().whereType<File>(), isEmpty);
    });
  });
}
