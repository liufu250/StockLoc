import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:image/image.dart' as img;
import 'package:stockloc_mobile/ai/image_tools.dart';

/// 有细节的图（纯色 JPEG 太小，压不出真实体积）。
Uint8List _noisyJpeg(int width, int height) {
  final image = img.Image(width: width, height: height);
  for (var y = 0; y < height; y++) {
    for (var x = 0; x < width; x++) {
      image.setPixelRgb(
        x,
        y,
        (x * 37 + y * 11) % 256,
        (x * 13 + y * 71) % 256,
        (x * 97 + y * 29) % 256,
      );
    }
  }
  return img.encodeJpg(image, quality: 95);
}

void main() {
  group('压缩', () {
    test('长边缩到 1600，保持比例，≤1.5MB', () {
      final source = _noisyJpeg(1700, 900);
      final result = compressImageBytes(source);
      expect(result.width, 1600);
      expect(result.height, 847);
      expect(result.size, lessThanOrEqualTo(kAiMaxBytes));
      expect(result.size, lessThan(source.length));
    });

    test('小图不放大', () {
      final source = _noisyJpeg(400, 300);
      final result = compressImageBytes(source);
      expect(result.width, 400);
      expect(result.height, 300);
    });

    test('体积超限时继续降质量/缩边长', () {
      final source = _noisyJpeg(800, 600);
      final result = compressImageBytes(source, maxBytes: 60 * 1024);
      expect(result.size, lessThanOrEqualTo(60 * 1024));
      expect(result.width <= 800, isTrue);
      expect(result.height <= 600, isTrue);
    });

    test('不是图片时抛 FormatException', () {
      expect(
        () => compressImageBytes(Uint8List.fromList([1, 2, 3, 4])),
        throwsFormatException,
      );
    });
  });

  group('按行列裁格', () {
    test('相对位置', () {
      final rect = cellRectFor(rows: 4, cols: 5, row: 1, col: 2);
      expect(rect.left, closeTo(0.4, 1e-9));
      expect(rect.top, closeTo(0.25, 1e-9));
      expect(rect.width, closeTo(0.2, 1e-9));
      expect(rect.height, closeTo(0.25, 1e-9));
    });

    test('越界抛 ArgumentError', () {
      expect(
        () => cellRectFor(rows: 4, cols: 5, row: 4, col: 0),
        throwsArgumentError,
      );
      expect(
        () => cellRectFor(rows: 0, cols: 5, row: 0, col: 0),
        throwsArgumentError,
      );
    });

    test('裁出来的像素尺寸对得上', () {
      final source = _noisyJpeg(400, 300);
      final png = cropCellPng(source, rows: 4, cols: 5, row: 1, col: 2);
      final decoded = img.decodePng(png)!;
      expect(decoded.width, 80);
      expect(decoded.height, 75);
    });

    test('裁图不改变原图', () {
      final source = _noisyJpeg(120, 90);
      final before = source.length;
      cropCellPng(source, rows: 3, cols: 3, row: 2, col: 2);
      expect(source.length, before);
    });
  });
}
