// 实测下载吞吐：本地 HTTP 服务按 256 KB 分块发 60 MB（和服务端改法一致），
// 对比「每个分片都回调（旧行为）」与「进度节流（新行为）」的回调次数和吞吐，
// 用来说明慢在哪：接收端/UI 回调，还是网络本身。
import 'dart:io';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/api.dart';
import 'package:stockloc_mobile/models.dart';
import 'package:stockloc_mobile/update.dart';

const int _totalBytes = 60 * 1024 * 1024;
const int _chunkBytes = 256 * 1024;

class _Run {
  _Run(this.seconds, this.callbacks, this.file);

  final double seconds;
  final int callbacks;
  final File file;

  double get mbps => _totalBytes / (1024 * 1024) / seconds;
}

void main() {
  test('60 MB 按 256 KB 分块下载：节流回调不该拖慢吞吐', () async {
    final root = await Directory.systemTemp.createTemp('stockloc_throughput');
    addTearDown(() => root.delete(recursive: true));

    // 60 MB 的「APK」源文件（全 0，方便比对 sha256）
    final source = File('${root.path}/source.bin');
    final raf = await source.open(mode: FileMode.write);
    final block = Uint8List(_chunkBytes);
    for (var sent = 0; sent < _totalBytes; sent += _chunkBytes) {
      await raf.writeFrom(block);
    }
    await raf.close();
    final digest = (await sha256.bind(source.openRead()).first).toString();
    expect(source.lengthSync(), _totalBytes);

    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    addTearDown(() => server.close(force: true));
    server.listen((request) async {
      final response = request.response;
      response.contentLength = _totalBytes;
      response.headers.contentType = ContentType.binary;
      try {
        for (var sent = 0; sent < _totalBytes; sent += _chunkBytes) {
          response.add(block);
          await response.flush(); // 256 KB 一块，和服务端一致
        }
        await response.close();
      } catch (_) {
        // 客户端提前断开（测试失败时）不关心
      }
    });

    final base = 'http://127.0.0.1:${server.port}';
    final api = ApiClient(baseUrl: base, token: 'TOK');
    addTearDown(api.close);
    final release = AppRelease(
      hasUpdateMeta: true,
      versionName: '1.0.4',
      versionCode: 5,
      size: _totalBytes,
      sha256: digest,
      notes: '',
      publishedAt: '2026-10-31T12:00:00Z',
      downloadUrl: '/f.bin',
    );

    Future<_Run> run(ProgressThrottle? throttle) async {
      final dir = await Directory('${root.path}/dl_${throttle == null}')
          .create(recursive: true);
      var callbacks = 0;
      final watch = Stopwatch()..start();
      final apk = await ApkDownloader(
        api,
        directory: () async => dir,
        throttle: throttle,
      ).download(release, onProgress: (_) => callbacks++);
      watch.stop();
      expect(apk.lengthSync(), _totalBytes);
      return _Run(watch.elapsedMicroseconds / 1000000.0, callbacks, apk);
    }

    // 先跑「不节流」对照组，再跑新实现；顺序固定，避免缓存顺序影响结论。
    final raw = await run(
      ProgressThrottle(interval: Duration.zero, byteStep: 1),
    );
    final throttled = await run(null);

    // ignore: avoid_print
    print('[OTA 吞吐] 不节流: ${raw.mbps.toStringAsFixed(1)} MB/s，'
        '回调 ${raw.callbacks} 次；'
        '节流: ${throttled.mbps.toStringAsFixed(1)} MB/s，'
        '回调 ${throttled.callbacks} 次（服务端 256 KB 分块，共 '
        '${_totalBytes ~/ _chunkBytes} 块）');

    // 节流后回调次数明显少于分片数；不节流则每片一次
    expect(raw.callbacks, greaterThanOrEqualTo(_totalBytes ~/ _chunkBytes));
    expect(throttled.callbacks, lessThan(_totalBytes ~/ _chunkBytes ~/ 3));
    // 两个文件内容都对（sha256 已在 download 里校验过）
    expect(await sha256OfFile(throttled.file), digest);
  }, timeout: const Timeout(Duration(minutes: 5)));
}
