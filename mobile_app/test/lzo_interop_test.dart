/// 跨语言验收样本：Dart 侧生成位图 + 整包 payload，交给
/// `tool/lzo_check.py` 用 Python 的 `lzokay.decompress` 解回来逐字节比对。
///
/// `flutter test test/lzo_interop_test.dart` 会把样本写到 `build/lzo_interop/`：
///   <名字>.raster      原始单色位图（widthBytes × height 字节）
///   <名字>.payload     Dart 生成的汉印整包
///   <名字>.meta.json   位宽 / 行数 / 份数 / dpi
library;

import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/label/content.dart';
import 'package:stockloc_mobile/label/hanma.dart';
import 'package:stockloc_mobile/label/layout.dart';

/// 固定种子的伪随机，保证每次跑出来的样本一样。
Uint8List pseudoRandom(int length, int seed) {
  final out = Uint8List(length);
  var state = seed & 0xffffffff;
  for (var i = 0; i < length; i++) {
    state = (1664525 * state + 1013904223) & 0xffffffff;
    out[i] = (state >> 16) & 0xff;
  }
  return out;
}

void main() {
  testWidgets('导出 LZO / 整包互操作样本', (tester) async {
    final dir = Directory('build/lzo_interop');
    if (dir.existsSync()) dir.deleteSync(recursive: true);
    dir.createSync(recursive: true);

    Future<void> dump(
      String name,
      Uint8List raster,
      int widthBytes,
      int height,
      int copies,
      int dpi,
    ) async {
      final payload = buildHanmaPayload(
        raster: raster,
        widthBytes: widthBytes,
        height: height,
        copies: copies,
      );
      File('${dir.path}/$name.raster').writeAsBytesSync(raster);
      File('${dir.path}/$name.payload').writeAsBytesSync(payload);
      File('${dir.path}/$name.meta.json').writeAsStringSync(jsonEncode({
        'width_bytes': widthBytes,
        'height': height,
        'copies': copies,
        'dpi': dpi,
      }));
      expect(payload.length, greaterThanOrEqualTo(hanmaPrefix.length));
    }

    // 1) 全白：去尾白行后没有带，整包只有前缀
    await dump('white', Uint8List(20 * 120), 20, 120, 1, 203);

    // 2) 全黑
    await dump('black', Uint8List.fromList(List<int>.filled(20 * 120, 0xff)), 20, 120, 1, 203);

    // 3) 伪随机（最坏情况：完全没有可压缩性）
    await dump('random', pseudoRandom(20 * 100, 20261031), 20, 100, 1, 203);

    // 4) 真实标签位图（203 dpi，20×15mm）
    final label203 = (await tester.runAsync(
      () => renderLabel(
        const LabelContent(
          pn: '10K-0603',
          name: '贴片电阻',
          spec: '0603',
          voltage: '50V',
          lcsc: 'C25804',
          cellLabel: '2-13',
        ),
        const LabelOptions(),
      ),
    ))!;
    await dump('label203', label203.bits, label203.widthBytes, label203.height, 1, 203);

    // 5) 真实标签位图（300 dpi，中文 + 超宽料号 + 两份）
    final label300 = (await tester.runAsync(
      () => renderLabel(
        const LabelContent(
          pn: 'IC-STM32F103C8T6',
          name: '单片机',
          spec: 'LQFP-48',
          voltage: '3.3V',
          lcsc: 'C8313',
          cellLabel: '1-7',
        ),
        const LabelOptions(dpi: 300),
      ),
    ))!;
    await dump('label300', label300.bits, label300.widthBytes, label300.height, 2, 300);

    expect(
      dir.listSync().whereType<File>().where((f) => f.path.endsWith('.payload')).length,
      5,
    );
  });
}
