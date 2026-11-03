// 「从电脑取导出文件」的链路：流式下载 / 空闲超时 / 断点续传 / 进度 / 文件名 / 阶段文案。
//
// 这里是 19 MB HTML 在手机上打不开的那条路径的单测：下载不整包缓冲，
// 进度单调递增，超时只看「多久没收到数据」，错误文案带阶段名。
import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:sqflite_common_ffi/sqflite_ffi.dart';
import 'package:stockloc_mobile/api.dart';
import 'package:stockloc_mobile/data/local_database.dart';
import 'package:stockloc_mobile/weld/weld_source.dart';
import 'package:stockloc_mobile/weld/weld_store.dart';

import 'weld_fixtures.dart';

List<int> _filler(int length, [int byte = 0x61]) =>
    List<int>.filled(length, byte);

/// 假 client：把 [chunks] 分块吐出来；[onChunk] 在每块之后 await（用来造卡住）。
class _FakeClient extends http.BaseClient {
  _FakeClient({
    required this.status,
    required this.chunks,
    this.onChunk,
  });

  final int status;
  final List<List<int>> chunks;
  final Future<void> Function(int index)? onChunk;
  final List<http.BaseRequest> requests = [];

  int get sentBytes => chunks.fold(0, (sum, chunk) => sum + chunk.length);

  @override
  Future<http.StreamedResponse> send(http.BaseRequest request) async {
    requests.add(request);
    final controller = StreamController<List<int>>();
    () async {
      try {
        for (var i = 0; i < chunks.length; i++) {
          controller.add(chunks[i]);
          await onChunk?.call(i);
        }
      } catch (error) {
        controller.addError(error);
      }
      await controller.close();
    }();
    return http.StreamedResponse(
      controller.stream,
      status,
      contentLength: sentBytes,
      request: request,
    );
  }
}

/// 服务端错误体（很小，和电脑端一个格式）。
_FakeClient _errorClient(int status) => _FakeClient(
      status: status,
      chunks: [
        utf8.encode(jsonEncode({
          'error': {'code': 'http_$status', 'message': '电脑说不行'},
        })),
      ],
    );

ApiClient _api(http.Client client) =>
    ApiClient(baseUrl: 'http://pc.local:8760', token: 'TOK', client: client);

void main() {
  late Directory root;

  setUp(() async {
    sqfliteFfiInit();
    databaseFactory = databaseFactoryFfi;
    root = await Directory.systemTemp.createTemp('weld_pc_fetch');
  });

  tearDown(() async {
    if (root.existsSync()) await root.delete(recursive: true);
  });

  group('流式下载', () {
    test('分块落盘：内容正确、进度单调递增、不留 .part', () async {
      final chunks = [
        _filler(300 * 1024, 0x41),
        _filler(300 * 1024, 0x42),
        _filler(10, 0x43),
      ];
      final client = _FakeClient(status: 200, chunks: chunks);
      final target = File('${root.path}/weld/download-board.html');
      final progress = <WeldDownloadProgress>[];

      final file = await downloadPcExport(
        _api(client),
        'InteractiveBOM_PCB1_2026-10-30.html',
        target,
        expectedSize: client.sentBytes,
        onProgress: progress.add,
      );

      expect(file.path, target.path);
      expect(await file.readAsBytes(), chunks.expand((c) => c).toList());
      expect(File('${target.path}.part').existsSync(), isFalse);

      expect(progress.first.received, 0);
      expect(progress.last.received, client.sentBytes);
      expect(progress.last.total, client.sentBytes);
      for (var i = 1; i < progress.length; i++) {
        expect(
          progress[i].received,
          greaterThanOrEqualTo(progress[i - 1].received),
          reason: '进度必须单调递增',
        );
      }
      expect(progress.last.text, endsWith('%'));

      // 请求本身：带 token，路径编码过，没有 Range
      final request = client.requests.single;
      expect(request.url.path, '/api/weld/exports/InteractiveBOM_PCB1_2026-10-30.html');
      expect(request.headers['Authorization'], 'Bearer TOK');
      expect(request.headers.containsKey('Range'), isFalse);
    });

    test('空闲超时：中途卡住 100ms 就失败，文案带已收字节，.part 留着续传', () async {
      final client = _FakeClient(
        status: 200,
        chunks: [
          _filler(300 * 1024),
          _filler(512 * 1024),
          _filler(1234),
        ],
        onChunk: (index) async {
          if (index == 0) await Future<void>.delayed(const Duration(seconds: 2));
        },
      );
      final target = File('${root.path}/timeout.html');

      await expectLater(
        downloadPcExport(
          _api(client),
          'board.html',
          target,
          expectedSize: 1024 * 1024,
          idleTimeout: const Duration(milliseconds: 100),
        ),
        throwsA(
          isA<WeldStageError>()
              .having((e) => e.stage, 'stage', '下载')
              .having((e) => e.message, 'message', contains('没收到数据'))
              .having((e) => e.userMessage, 'userMessage', contains('已收 300 KB')),
        ),
      );
      // 已经写下去的那一块留在 .part 里，下次带 Range 接着下
      expect(File('${target.path}.part').lengthSync(), 300 * 1024);
      expect(target.existsSync(), isFalse);
    });

    test('断点续传：带 Range 接着写，拼出来的文件完整', () async {
      final prefix = _filler(1000, 0x30);
      final rest = [
        _filler(300 * 1024, 0x31),
        _filler(700, 0x32),
      ];
      final target = File('${root.path}/resume.html');
      await target.parent.create(recursive: true);
      final part = File('${target.path}.part');
      await part.writeAsBytes(prefix);

      final client = _FakeClient(status: 206, chunks: rest);
      final progress = <WeldDownloadProgress>[];
      final file = await downloadPcExport(
        _api(client),
        'board.html',
        target,
        expectedSize: prefix.length + client.sentBytes,
        onProgress: progress.add,
      );

      expect(client.requests.single.headers['Range'], 'bytes=1000-');
      expect(
        await file.readAsBytes(),
        [...prefix, ...rest.expand((chunk) => chunk)],
      );
      expect(progress.first.received, 1000, reason: '续传从已有的字节数开始报');
      expect(progress.last.received, prefix.length + client.sentBytes);
    });

    test('服务端忽略 Range 回 200：从头覆盖写，不拼接', () async {
      final target = File('${root.path}/override.html');
      await target.parent.create(recursive: true);
      await File('${target.path}.part').writeAsBytes(_filler(1000, 0x30));

      final fresh = _filler(2000, 0x39);
      final client = _FakeClient(status: 200, chunks: [fresh]);
      final file = await downloadPcExport(
        _api(client),
        'board.html',
        target,
        expectedSize: fresh.length,
      );

      expect(client.requests.single.headers['Range'], 'bytes=1000-');
      expect(await file.readAsBytes(), fresh);
    });

    test('下载不完整：报「下载失败」并把已收/应有字节都说清楚', () async {
      final client = _FakeClient(status: 200, chunks: [_filler(2048)]);
      final target = File('${root.path}/short.html');

      await expectLater(
        downloadPcExport(
          _api(client),
          'board.html',
          target,
          expectedSize: 4096,
        ),
        throwsA(
          isA<WeldStageError>()
              .having((e) => e.stage, 'stage', '下载')
              .having((e) => e.userMessage, 'userMessage', contains('不完整'))
              .having((e) => e.userMessage, 'userMessage', contains('2 KB / 4 KB')),
        ),
      );
      expect(File('${target.path}.part').lengthSync(), 2048, reason: '留着下次续传');
    });
  });

  group('错误按阶段说清楚', () {
    test('下载 404：带阶段名和 HTTP 状态', () async {
      final target = File('${root.path}/missing.html');
      await expectLater(
        downloadPcExport(_api(_errorClient(404)), 'board.html', target),
        throwsA(
          isA<WeldStageError>()
              .having((e) => e.stage, 'stage', '下载')
              .having((e) => e.userMessage, 'userMessage', contains('HTTP 404')),
        ),
      );
    });

    test('取列表 500：不是「打不开这份 HTML」，而是「取列表失败」', () async {
      await expectLater(
        listPcExports(_api(_errorClient(500))),
        throwsA(
          isA<WeldStageError>()
              .having((e) => e.stage, 'stage', '取列表')
              .having((e) => e.userMessage, 'userMessage', startsWith('取列表失败：')),
        ),
      );
    });

    test('取列表 404：仍然提示改走文件选择器', () async {
      await expectLater(
        listPcExports(_api(_errorClient(404))),
        throwsA(
          isA<WeldStageError>().having(
            (e) => e.userMessage,
            'userMessage',
            contains('从本机文件导入'),
          ),
        ),
      );
    });

    test('保存失败：目录建不出来时说「保存失败」', () async {
      // 把一个普通文件当成目录用，建目录必然失败
      final blocked = File('${root.path}/blocked')..writeAsStringSync('x');
      final target = File('${blocked.path}/weld/board.html');
      await expectLater(
        downloadPcExport(_api(_errorClient(200)), 'board.html', target),
        throwsA(
          isA<WeldStageError>()
              .having((e) => e.stage, 'stage', '保存')
              .having((e) => e.userMessage, 'userMessage', startsWith('保存失败：')),
        ),
      );
    });
  });

  group('下载文件名', () {
    test('只留 [A-Za-z0-9._-]，带 8 位 hash，长度可控', () {
      final jlc = weldDownloadFileName('InteractiveBOM_PCB1_2026-10-30.html');
      expect(RegExp(r'^[A-Za-z0-9._-]+\.html$').hasMatch(jlc), isTrue);
      expect(jlc, startsWith('download-'));
      expect(jlc, endsWith('.html'));
      expect(jlc.length, lessThanOrEqualTo(60));
      // 同一份文件 → 同一个名字（续传认得出同一个 .part）
      expect(jlc, weldDownloadFileName('InteractiveBOM_PCB1_2026-10-30.html'));

      final chinese = weldDownloadFileName('主板 焊接/导出（最终版）.html');
      expect(RegExp(r'^download-[A-Za-z0-9._-]+\.html$').hasMatch(chinese), isTrue);
      expect(chinese.contains('主'), isFalse);
      expect(RegExp(r'-([0-9a-f]{8})\.html$').hasMatch(chinese), isTrue);

      final long =
          weldDownloadFileName('${'A' * 200}.html');
      expect(long.length, lessThanOrEqualTo(60));
    });
  });

  group('打开 HTML（WeldDesk）', () {
    late LocalDatabase db;
    late WeldDesk desk;

    setUp(() async {
      db = await LocalDatabase.openInMemory();
      desk = WeldDesk(db: db, storageDir: Directory('${root.path}/weld'));
    });

    tearDown(() async {
      desk.dispose();
      await db.close();
    });

    test('正常文件：解析、复制到应用目录、返回 true', () async {
      final source = File('${root.path}/board.html')
        ..writeAsStringSync(
          jlcHtml(
            designators: [
              {'des': 'R1', 'lc_code': 'C1', 'ft_name': 'R0603', 'cm': '10K'},
              {'des': 'R2', 'lc_code': 'C1', 'ft_name': 'R0603', 'cm': '10K'},
            ],
            comps: {
              'C1': {'value': '10K', 'Manufacturer Part': 'WAF1002'},
            },
          ),
        );

      final ok = await desk.openHtml(source.path);
      expect(ok, isTrue, reason: desk.error);
      expect(desk.error, isNull);
      expect(desk.board!.total, 1);
      expect(desk.htmlPath, isNotNull);
      expect(File(desk.htmlPath!).existsSync(), isTrue);
      expect(File(desk.htmlPath!).lengthSync(), source.lengthSync());
    });

    test('不是焊接 HTML：文案以「解析失败：」开头', () async {
      final source = File('${root.path}/other.html')
        ..writeAsStringSync('<html><body>hello</body></html>');
      final ok = await desk.openHtml(source.path);
      expect(ok, isFalse);
      expect(desk.error, startsWith('解析失败：'));
    });

    test('文件不存在：文案以「打开失败：」开头', () async {
      final ok = await desk.openHtml('${root.path}/nope.html');
      expect(ok, isFalse);
      expect(desk.error, startsWith('打开失败：'));
    });

    test('空文件：解析阶段就说清楚', () async {
      final source = File('${root.path}/empty.html')..writeAsBytesSync(const []);
      final ok = await desk.openHtml(source.path);
      expect(ok, isFalse);
      expect(desk.error, startsWith('解析失败：'));
    });
  });
}
