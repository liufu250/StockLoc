import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/label/content.dart';
import 'package:stockloc_mobile/label/layout.dart';

/// 全白 RGBA 画布。
Uint8List whiteRgba(int width, int height) =>
    Uint8List(width * height * 4)..fillRange(0, width * height * 4, 255);

void blacken(Uint8List rgba, int width, int x, int y) {
  final index = (y * width + x) * 4;
  rgba[index] = 0;
  rgba[index + 1] = 0;
  rgba[index + 2] = 0;
}

void main() {
  group('尺寸换算', () {
    test('203 dpi 20×15mm → 160×120 点、每行 20 字节', () {
      const options = LabelOptions();
      expect(options.pixelWidth, 160);
      expect(options.pixelHeight, 120);
      expect(options.widthBytes, 20);
    });

    test('300 dpi 20×15mm → 236×177 点、每行 30 字节', () {
      const options = LabelOptions(dpi: 300);
      expect(options.pixelWidth, 236);
      expect(options.pixelHeight, 177);
      expect(options.widthBytes, 30);
    });

    test('最小 8 点，避免尺寸给 0 时出空图', () {
      const options = LabelOptions(widthMm: 0.1, heightMm: 0.1);
      expect(options.pixelWidth, 8);
      expect(options.pixelHeight, 8);
      expect(options.widthBytes, 1);
    });
  });

  group('RGBA → 单色位图', () {
    test('1=黑、高位在前', () {
      const width = 16;
      const height = 4;
      final rgba = whiteRgba(width, height);
      blacken(rgba, width, 1, 2);

      final raster = monoFromRgba(rgba, width, height, scale: 1);
      expect(raster.widthBytes, 2);
      expect(raster.isBlack(1, 2), isTrue);
      expect(raster.isBlack(0, 2), isFalse);
      expect(raster.isBlack(9, 2), isFalse);
      expect(raster.bits[2 * 2], 0x40);
      expect(raster.inkPixels, 1);
    });

    test('2×2 平均后 <128 记黑（和桌面端阈值一致）', () {
      // 4 个采样点里 1 个黑：平均 191.25 → 白
      final one = whiteRgba(2, 2);
      blacken(one, 2, 0, 0);
      expect(monoFromRgba(one, 1, 1, scale: 2).isBlack(0, 0), isFalse);

      // 一半黑：127.5 → 仍然是黑（<128）
      final half = whiteRgba(2, 2);
      blacken(half, 2, 0, 0);
      blacken(half, 2, 1, 0);
      expect(monoFromRgba(half, 1, 1, scale: 2).isBlack(0, 0), isTrue);

      // 3/4 黑：63.75 → 黑
      final most = whiteRgba(2, 2);
      blacken(most, 2, 0, 0);
      blacken(most, 2, 1, 0);
      blacken(most, 2, 0, 1);
      expect(monoFromRgba(most, 1, 1, scale: 2).isBlack(0, 0), isTrue);
    });

    test('默认 4×4 平均：16 个采样点里 7 个黑仍是白，8 个黑才记黑', () {
      final seven = whiteRgba(4, 4);
      for (var i = 0; i < 7; i++) {
        blacken(seven, 4, i, 0);
      }
      // 7/16 黑 → 平均 143.4 → 白
      expect(monoFromRgba(seven, 1, 1).isBlack(0, 0), isFalse);

      final eight = whiteRgba(4, 4);
      for (var i = 0; i < 8; i++) {
        blacken(eight, 4, i, 0);
      }
      // 8/16 黑 → 平均 127.5 → 黑
      expect(monoFromRgba(eight, 1, 1).isBlack(0, 0), isTrue);
    });

    test('灰度阈值 128', () {
      final dark = Uint8List(4)
        ..[0] = 100
        ..[1] = 100
        ..[2] = 100
        ..[3] = 255;
      final light = Uint8List(4)
        ..[0] = 200
        ..[1] = 200
        ..[2] = 200
        ..[3] = 255;
      expect(monoFromRgba(dark, 1, 1, scale: 1).isBlack(0, 0), isTrue);
      expect(monoFromRgba(light, 1, 1, scale: 1).isBlack(0, 0), isFalse);
    });
  });

  group('实际排版', () {
    const content = LabelContent(
      pn: '10K-0603',
      name: '贴片电阻',
      spec: '0603',
      voltage: '50V',
      lcsc: 'C25804',
      cellLabel: '2-13',
    );

    testWidgets('203 dpi 排出来有墨迹，尺寸和参数一致', (tester) async {
      final raster = (await tester.runAsync(
        () => renderLabel(content, const LabelOptions()),
      ))!;
      expect(raster.width, 160);
      expect(raster.height, 120);
      expect(raster.widthBytes, 20);
      expect(raster.bits.length, 20 * 120);
      expect(raster.inkPixels, greaterThan(200));
    });

    testWidgets('校准偏移把内容推出画面就变全白', (tester) async {
      final raster = (await tester.runAsync(
        () => renderLabel(content, const LabelOptions(offsetXMm: 30)),
      ))!;
      expect(raster.inkPixels, 0);
    });

    testWidgets('300 dpi 也能排，行宽 30 字节', (tester) async {
      final raster = (await tester.runAsync(
        () => renderLabel(content, const LabelOptions(dpi: 300)),
      ))!;
      expect(raster.width, 236);
      expect(raster.height, 177);
      expect(raster.widthBytes, 30);
      expect(raster.inkPixels, greaterThan(200));
    });

    testWidgets('空格位（料号为空）印破折号但仍然有内容', (tester) async {
      final raster = (await tester.runAsync(
        () => renderLabel(
          const LabelContent(pn: '', cellLabel: '1-1'),
          const LabelOptions(),
        ),
      ))!;
      expect(raster.inkPixels, greaterThan(50));
    });
  });
}
