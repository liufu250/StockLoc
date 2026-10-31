import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/label/hanma.dart';

/// 一条解析出来的 `GS v 0` 带。
class _Band {
  _Band(this.widthBytes, this.rows, this.lzo);
  final int widthBytes;
  final int rows;
  final Uint8List lzo;
}

List<_Band> _parseBands(Uint8List payload) {
  final bands = <_Band>[];
  var index = hanmaPrefix.length;
  while (index + 4 <= payload.length &&
      payload[index] == 0x1d &&
      payload[index + 1] == 0x76 &&
      payload[index + 2] == 0x30 &&
      payload[index + 3] == 0x30) {
    final data = ByteData.sublistView(payload, index + 4, index + 12);
    final widthBytes = data.getUint16(0, Endian.little);
    final rows = data.getUint16(2, Endian.little);
    final size = data.getUint32(4, Endian.little);
    bands.add(
      _Band(
        widthBytes,
        rows,
        Uint8List.sublistView(payload, index + 12, index + 12 + size),
      ),
    );
    index += 12 + size;
  }
  return bands;
}

Uint8List rasterOf(List<List<int>> rows) =>
    Uint8List.fromList([for (final row in rows) ...row]);

void main() {
  group('LZO 字面量流', () {
    test('短游程是一个头字节 + 数据 + 结束标记', () {
      final data = Uint8List.fromList(List<int>.generate(200, (i) => i & 0xff));
      final packed = lzo1xStore(data);
      expect(packed.length, data.length + 4);
      expect(packed.first, 17 + 200);
      expect(packed.sublist(1, 201), data);
      expect(packed.sublist(201), lzoEndMarker);
    });

    test('长游程用 0x00 头（每 255 一段）', () {
      final data = Uint8List(300); // 300 = 18 + 255 + 27
      final packed = lzo1xStore(data);
      expect(packed.sublist(0, 3), [0, 0, 27]);
      expect(packed.length, 3 + 300 + 3);
      expect(packed.sublist(packed.length - 3), lzoEndMarker);
    });

    test('游程长度边界：238 / 239 / 273 / 274', () {
      for (final size in [1, 3, 4, 18, 19, 238, 239, 273, 274, 528]) {
        final data = Uint8List(size);
        final packed = lzo1xStore(data);
        expect(packed.length, greaterThan(size));
        expect(packed.sublist(packed.length - 3), lzoEndMarker,
            reason: 'size=$size 必须带结束标记');
        // 头之后、结束标记之前正好是原始字节
        expect(packed.sublist(packed.length - size - 3, packed.length - 3), data);
      }
    });

    test('空数据不给流', () {
      expect(lzo1xStore(Uint8List(0)), isEmpty);
    });
  });

  group('分带', () {
    test('每 10 行一条，底部全白行去掉', () {
      // 20 行里前 13 行有黑点，底部 7 行全白
      final rows = <List<int>>[
        for (var y = 0; y < 13; y++) List<int>.filled(3, 0xC0),
        for (var y = 0; y < 7; y++) List<int>.filled(3, 0x00),
      ];
      final bands = hanmaBands(rasterOf(rows), 3, 20);
      expect(bands.length, 2);
      expect(bands[0].rows, 10);
      expect(bands[1].rows, 3);
      expect(bands[0].raw.length, 10 * 3);
      expect(bands[1].raw.length, 3 * 3);
    });

    test('全白位图没有带', () {
      final bands = hanmaBands(Uint8List(20 * 20), 20, 20);
      expect(bands, isEmpty);
    });

    test('最后一行有黑点时不裁掉', () {
      final rows = <List<int>>[
        for (var y = 0; y < 19; y++) List<int>.filled(1, 0x00),
        [0x01],
      ];
      final bands = hanmaBands(rasterOf(rows), 1, 20);
      expect(bands.length, 2);
      expect(bands[1].rows, 10);
    });
  });

  group('整包结构', () {
    test('前缀 / 头字段 / 结尾和桌面端一致', () {
      final raster = Uint8List.fromList(List<int>.generate(20 * 12, (i) => i % 2 == 0 ? 0x3c : 0x00));
      final payload = buildHanmaPayload(raster: raster, widthBytes: 20, height: 12);

      expect(payload.sublist(0, hanmaPrefix.length), hanmaPrefix);
      expect(payload.sublist(payload.length - 2), hanmaFooter);

      final bands = _parseBands(payload);
      expect(bands.length, 2);
      expect(bands[0].widthBytes, 20);
      expect(bands[0].rows, 10);
      expect(bands[1].rows, 2);
      expect(payload.length, hanmaPrefix.length + (12 + bands[0].lzo.length) + (12 + bands[1].lzo.length) + 2);
    });

    test('空白位图只有前缀，没有结尾（桌面端行为）', () {
      final payload = buildHanmaPayload(
        raster: Uint8List(20 * 10),
        widthBytes: 20,
        height: 10,
      );
      expect(payload, hanmaPrefix);
    });

    test('copies 复制整包', () {
      final raster = Uint8List.fromList(List<int>.filled(20 * 10, 0xff));
      final single = buildHanmaPayload(raster: raster, widthBytes: 20, height: 10);
      final doubled = buildHanmaPayload(raster: raster, widthBytes: 20, height: 10, copies: 2);
      expect(doubled.length, single.length * 2);
      expect(doubled.sublist(0, single.length), single);
      expect(doubled.sublist(single.length), single);
      // copies < 1 当一张
      final zero = buildHanmaPayload(raster: raster, widthBytes: 20, height: 10, copies: 0);
      expect(zero, single);
    });

    test('位宽不是 8 的倍数时行尾补白（widthBytes 决定）', () {
      // 160 点 → 20 字节；这里用 20 点 → 3 字节
      final raster = Uint8List.fromList([for (var y = 0; y < 10; y++) ...[0xff, 0xff, 0xff]]);
      final payload = buildHanmaPayload(raster: raster, widthBytes: 3, height: 10);
      final bands = _parseBands(payload);
      expect(bands.single.widthBytes, 3);
      expect(bands.single.rows, 10);
    });
  });
}
