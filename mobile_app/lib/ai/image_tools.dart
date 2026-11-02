import 'dart:math' as math;

import 'package:flutter/foundation.dart';
import 'package:image/image.dart' as img;

/// 发给视觉模型的图片上限：长边 ≤ 1600px、编码后 ≤ 1.5MB。
/// 桌面端整图也会缩到 1280/1440，手机先压到 1600 再交给客户端。
const int kAiMaxSide = 1600;
const int kAiMaxBytes = 1536 * 1024; // 1.5MB
const int kAiJpegQuality = 85;

class PreparedImage {
  const PreparedImage({
    required this.bytes,
    required this.width,
    required this.height,
  });

  final Uint8List bytes;
  final int width;
  final int height;

  int get size => bytes.length;
}

/// 同步压缩（纯 Dart，`package:image`）：等比缩到长边 ≤ [maxSide]，
/// 再逐级降 JPEG 质量直到 ≤ [maxBytes]。测试直接调这个函数。
PreparedImage compressImageBytes(
  Uint8List input, {
  int maxSide = kAiMaxSide,
  int maxBytes = kAiMaxBytes,
  int quality = kAiJpegQuality,
}) {
  final decoded = img.decodeImage(input);
  if (decoded == null) {
    throw const FormatException('这个文件不是可识别的图片');
  }
  var image = img.bakeOrientation(decoded);
  final longSide = math.max(image.width, image.height);
  if (longSide > maxSide) {
    final scale = maxSide / longSide;
    image = img.copyResize(
      image,
      width: math.max(1, (image.width * scale).round()),
      height: math.max(1, (image.height * scale).round()),
      interpolation: img.Interpolation.linear,
    );
  }

  var level = quality;
  var bytes = img.encodeJpg(image, quality: level);
  while (bytes.length > maxBytes && level > 45) {
    level = math.max(45, level - 10);
    bytes = img.encodeJpg(image, quality: level);
  }
  // 质量已经很低还超：继续缩边长（最多缩到 320），保证一定发得出去。
  while (bytes.length > maxBytes &&
      math.max(image.width, image.height) > 320) {
    image = img.copyResize(
      image,
      width: math.max(1, (image.width * 0.8).round()),
      height: math.max(1, (image.height * 0.8).round()),
      interpolation: img.Interpolation.linear,
    );
    bytes = img.encodeJpg(image, quality: 70);
  }
  return PreparedImage(bytes: bytes, width: image.width, height: image.height);
}

/// 一格在整张照片里的相对位置（0~1），按均匀行列网格算。
/// 手机端不做透视校正：用户拍照时把盒子放正即可。
class CellRect {
  const CellRect({
    required this.left,
    required this.top,
    required this.width,
    required this.height,
  });

  final double left;
  final double top;
  final double width;
  final double height;

  @override
  String toString() => 'CellRect($left,$top,$width,$height)';
}

CellRect cellRectFor({
  required int rows,
  required int cols,
  required int row,
  required int col,
}) {
  if (rows < 1 || cols < 1) {
    throw ArgumentError('行列数必须 ≥ 1（$rows × $cols）');
  }
  if (row < 0 || row >= rows || col < 0 || col >= cols) {
    throw ArgumentError('格位越界：$row,$col（$rows × $cols）');
  }
  return CellRect(
    left: col / cols,
    top: row / rows,
    width: 1 / cols,
    height: 1 / rows,
  );
}

/// 按行列从原图裁一格，返回 PNG（给离线 OCR 和放大预览）。
Uint8List cropCellPng(
  Uint8List source, {
  required int rows,
  required int cols,
  required int row,
  required int col,
  int maxSide = 1000,
}) {
  final decoded = img.decodeImage(source);
  if (decoded == null) {
    throw const FormatException('这个文件不是可识别的图片');
  }
  final rect = cellRectFor(rows: rows, cols: cols, row: row, col: col);
  final left = (rect.left * decoded.width).round();
  final top = (rect.top * decoded.height).round();
  final rectWidth = math.max(1, (rect.width * decoded.width).round());
  final rectHeight = math.max(1, (rect.height * decoded.height).round());
  final x = math.max(0, math.min(left, decoded.width - 1));
  final y = math.max(0, math.min(top, decoded.height - 1));
  final w = math.max(1, math.min(rectWidth, decoded.width - x));
  final h = math.max(1, math.min(rectHeight, decoded.height - y));
  var cropped = img.copyCrop(decoded, x: x, y: y, width: w, height: h);
  if (math.max(cropped.width, cropped.height) > maxSide) {
    final scale = maxSide / math.max(cropped.width, cropped.height);
    cropped = img.copyResize(
      cropped,
      width: math.max(1, (cropped.width * scale).round()),
      height: math.max(1, (cropped.height * scale).round()),
      interpolation: img.Interpolation.linear,
    );
  }
  return img.encodePng(cropped);
}

PreparedImage _compressEntry(Uint8List bytes) => compressImageBytes(bytes);

/// 页面里用：放到后台 isolate，压缩几 MB 的照片时不卡界面。
Future<PreparedImage> compressImage(Uint8List bytes) =>
    compute(_compressEntry, bytes);

typedef _CropRequest = ({
  Uint8List bytes,
  int rows,
  int cols,
  int row,
  int col,
});

Uint8List _cropEntry(_CropRequest request) => cropCellPng(
      request.bytes,
      rows: request.rows,
      cols: request.cols,
      row: request.row,
      col: request.col,
    );

Future<Uint8List> cropCell(Uint8List source, {
  required int rows,
  required int cols,
  required int row,
  required int col,
}) =>
    compute(_cropEntry, (
      bytes: source,
      rows: rows,
      cols: cols,
      row: row,
      col: col,
    ));
