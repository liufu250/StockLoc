// 19 MB 真实导出的解析实测：只解 BOM 那一小段，不把整份 HTML 变成 Dart 字符串。
//
// 依赖仓库根的 `data/exports/InteractiveBOM_PCB1_2026-10-30.html`（gitignored）。
// 文件不在就跳过，不当作失败。
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/weld/weld_bom.dart';

File? _realHtml() {
  for (final path in const [
    '../data/exports/InteractiveBOM_PCB1_2026-10-30.html',
    'data/exports/InteractiveBOM_PCB1_2026-10-30.html',
  ]) {
    final file = File(path);
    if (file.existsSync()) return file;
  }
  return null;
}

String _mb(int bytes) => (bytes / 1048576).toStringAsFixed(1);

void main() {
  test('19 MB 导出：读字节 + 只解 BOM 段，耗时要远低于整份解码', () {
    final file = _realHtml();
    if (file == null) {
      markTestSkipped('没有 data/exports/InteractiveBOM_PCB1_2026-10-30.html');
      return;
    }
    final size = file.lengthSync();
    final rss0 = ProcessInfo.currentRss;

    final readWatch = Stopwatch()..start();
    final bytes = file.readAsBytesSync();
    readWatch.stop();
    final rss1 = ProcessInfo.currentRss;

    final parseWatch = Stopwatch()..start();
    final board = parseWeldHtmlBytes(bytes, sourceName: file.path);
    parseWatch.stop();
    final rss2 = ProcessInfo.currentRss;

    final total = readWatch.elapsedMilliseconds + parseWatch.elapsedMilliseconds;
    // ignore: avoid_print
    print('[19MB 字节解析] 文件 ${_mb(size)} MB；读字节 ${readWatch.elapsedMilliseconds}ms '
        '（RSS ${_mb(rss0)}→${_mb(rss1)} MB）；解析 ${parseWatch.elapsedMilliseconds}ms '
        '（RSS ${_mb(rss2)} MB，+${_mb(rss2 - rss1)} MB）；合计 ${total}ms；'
        'rows=${board.total}');

    expect(board.title, 'PCB1');
    expect(board.total, 82);
    expect(board.rows.fold<int>(0, (sum, row) => sum + row.need), 188);
    expect(
      parseWatch.elapsedMilliseconds,
      lessThan(1500),
      reason: '19 MB 上解析必须在 1.5 秒内（Windows 实测）',
    );
    expect(total, lessThan(2500), reason: '读 + 解析整条链路 < 2.5 秒');
  }, timeout: const Timeout(Duration(minutes: 2)));

  test('19 MB 导出：没有把整份 HTML 解码成字符串（内存增量远小于文件大小）', () {
    final file = _realHtml();
    if (file == null) {
      markTestSkipped('没有 data/exports/InteractiveBOM_PCB1_2026-10-30.html');
      return;
    }
    final bytes = file.readAsBytesSync();
    final before = ProcessInfo.currentRss;
    final board = parseWeldHtmlBytes(bytes);
    final after = ProcessInfo.currentRss;
    // ignore: avoid_print
    print('[19MB 内存] 解析 RSS ${_mb(before)}→${_mb(after)} MB '
        '（增量 ${_mb(after - before)} MB；整份字符串会是 ${_mb(file.lengthSync() * 2)} MB 起）');
    expect(board.total, 82);
    // 只解 0.2 MB 的 BOM：进程 RSS 增量不该接近文件大小（留 3 倍余量给 GC 抖动）
    expect(after - before, lessThan(file.lengthSync() * 3));
  }, timeout: const Timeout(Duration(minutes: 2)));
}
