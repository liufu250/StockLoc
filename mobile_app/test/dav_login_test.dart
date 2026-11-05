import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:stockloc_mobile/cloud/config.dart';
import 'package:stockloc_mobile/cloud/dav_client.dart';
import 'package:stockloc_mobile/cloud/library.dart';

void main() {
  group('内置地址与库标识', () {
    test('地址是内置的坚果云 WebDAV，默认库是 home', () {
      expect(kDavBase, 'https://dav.jianguoyun.com/dav/');
      expect(kDavDefaultLibrary, 'home');
      expect(kDavServiceLabel, '同步服务：坚果云 WebDAV（内置）');
    });

    test('库标识只接受小写字母/数字/-/_，1–32 位', () {
      expect(validateLibrary('home'), isNull);
      expect(validateLibrary(' Home '), isNull);
      expect(validateLibrary('a_b-c1'), isNull);
      expect(validateLibrary('a' * 32), isNull);
      expect(validateLibrary(''), isNotNull);
      expect(validateLibrary('a' * 33), isNotNull);
      expect(validateLibrary('Home'), isNull); // 统一小写后合法
      expect(validateLibrary('home/room'), isNotNull);
      expect(validateLibrary('库'), isNotNull);
      expect(validateLibrary('home.room'), isNotNull);
      expect(normalizeLibrary('  HOME '), 'home');
    });

    test('邮箱与应用密码的非空检查', () {
      expect(validateDavUsername('me@example.com'), isNull);
      expect(validateDavUsername(''), isNotNull);
      expect(validateDavUsername('me'), isNotNull);
      expect(validateDavPassword('app-pass'), isNull);
      expect(validateDavPassword(' '), isNotNull);
    });
  });

  group('ensureLibrary', () {
    test('PROPFIND 404 → MKCOL 逐级建库 → manifest PUT', () async {
      final calls = <String>[];
      final client = MockClient((request) async {
        final path = request.url.path;
        calls.add('${request.method} $path');
        if (request.method == 'PROPFIND' && path.endsWith('/stockloc/home/')) {
          return http.Response('', 404);
        }
        if (request.method == 'MKCOL') {
          return http.Response('', 201);
        }
        if (request.method == 'GET' && path.endsWith('/manifest.json')) {
          return http.Response('', 404);
        }
        if (request.method == 'PUT' && path.endsWith('/manifest.json')) {
          expect(request.headers['If-None-Match'], '*');
          expect(
            jsonDecode(utf8.decode(request.bodyBytes)),
            {'v': 1, 'devices': {}},
          );
          return http.Response('', 201);
        }
        return http.Response('unexpected', 500);
      });
      final dav = DavClient(
        baseUrl: 'https://dav.example.test/dav/',
        username: 'me@example.com',
        password: 'app-pass',
        client: client,
      );
      final info = await ensureLibrary(dav, 'home');
      expect(info.created, isTrue);
      expect(info.manifestCreated, isTrue);
      expect(info.library, 'home');
      expect(calls, [
        'PROPFIND /dav/stockloc/home/',
        'MKCOL /dav/stockloc/',
        'MKCOL /dav/stockloc/home/',
        'GET /dav/stockloc/home/manifest.json',
        'PUT /dav/stockloc/home/manifest.json',
      ]);
    });

    test('PROPFIND 409（坚果云父目录缺失）→ 仍然逐级建库', () async {
      final calls = <String>[];
      final client = MockClient((request) async {
        final path = request.url.path;
        calls.add('${request.method} $path');
        if (request.method == 'PROPFIND' && path.endsWith('/stockloc/home/')) {
          return http.Response(
            '<?xml version="1.0" encoding="UTF-8" standalone="no"?>'
            '<d:error xmlns:d="DAV:" xmlns:s="http://ns.jianguoyun.com">'
            '<s:exception>AncestorsNotFound</s:exception>'
            '<s:message>The ancestors of this location does not found</s:message>'
            '</d:error>',
            409,
          );
        }
        if (request.method == 'MKCOL') {
          return http.Response('', 201);
        }
        if (request.method == 'GET' && path.endsWith('/manifest.json')) {
          return http.Response('', 404);
        }
        if (request.method == 'PUT' && path.endsWith('/manifest.json')) {
          return http.Response('', 201);
        }
        return http.Response('unexpected', 500);
      });
      final dav = DavClient(
        baseUrl: 'https://dav.example.test/dav/',
        username: 'me@example.com',
        password: 'app-pass',
        client: client,
      );
      final info = await ensureLibrary(dav, 'home');
      expect(info.created, isTrue);
      expect(info.manifestCreated, isTrue);
      expect(calls, [
        'PROPFIND /dav/stockloc/home/',
        'MKCOL /dav/stockloc/',
        'MKCOL /dav/stockloc/home/',
        'GET /dav/stockloc/home/manifest.json',
        'PUT /dav/stockloc/home/manifest.json',
      ]);
    });

    test('库已存在、manifest 已被别的设备建好：不重复写', () async {
      var mkcol = 0;
      final client = MockClient((request) async {
        if (request.method == 'PROPFIND') {
          return http.Response(
            '<d:multistatus xmlns:d="DAV:"></d:multistatus>',
            207,
          );
        }
        if (request.method == 'MKCOL') {
          mkcol++;
          return http.Response('', 201);
        }
        if (request.method == 'GET') {
          return http.Response('{"v":1,"devices":{}}', 200);
        }
        if (request.method == 'PUT') {
          return http.Response('', 412);
        }
        return http.Response('', 500);
      });
      final dav = DavClient(
        baseUrl: 'https://dav.example.test/dav/',
        username: 'me@example.com',
        password: 'app-pass',
        client: client,
      );
      final info = await ensureLibrary(dav, 'home');
      expect(info.created, isFalse);
      expect(info.manifestCreated, isFalse);
      expect(mkcol, 0);
    });
  });

  group('错误映射', () {
    String friendly(DavException error) => davFriendly(error);

    test('401 / 403：账号或应用密码不对', () {
      expect(friendly(DavException('x', status: 401)), contains('应用密码'));
      expect(friendly(DavException('x', status: 403)), contains('应用密码'));
    });

    test('429：稍后重试', () {
      expect(friendly(DavException('x', status: 429)), contains('稍等'));
    });

    test('网络错误：连不上坚果云', () {
      expect(
        friendly(DavException('x', isNetwork: true)),
        contains('连不上坚果云'),
      );
    });

    test('MockClient 抛 SocketException 时 ensureLibrary 归为网络错误', () async {
      final dav = DavClient(
        baseUrl: 'https://dav.example.test/dav/',
        client: MockClient((_) async => throw const SocketException('down')),
      );
      await expectLater(
        ensureLibrary(dav, 'home'),
        throwsA(isA<DavException>()
            .having((error) => error.isNetwork, 'isNetwork', isTrue)),
      );
    });

    test('401 的 PROPFIND 原样抛出，由界面翻成中文', () async {
      final dav = DavClient(
        baseUrl: 'https://dav.example.test/dav/',
        client: MockClient((_) async => http.Response('nope', 401)),
      );
      await expectLater(
        ensureLibrary(dav, 'home'),
        throwsA(isA<DavException>()
            .having((error) => error.status, 'status', 401)),
      );
    });
  });
}
