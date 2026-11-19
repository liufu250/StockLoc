/// 标签排版：按桌面端 `stockloc/ui/label.py` 的规则画到单色位图。
///
/// 桌面端是 Qt 的 `render_mono`：先按 4 倍超采样用 QPainter 画，再把 4×4 像素
/// 平均出灰度、阈值 128 转成 1bit（1=黑、0=白，汉印协议要的方向）。
/// 这里用 Flutter 的 Canvas / TextPainter 复刻同一套排版几何，字体走系统字体，
/// 所以中文也能画，不用内置字体包。
library;

import 'dart:async';
import 'dart:math' as math;
import 'dart:typed_data';
import 'dart:ui' as ui;

import 'package:flutter/painting.dart';

import 'content.dart';

/// 打印参数（尺寸 / 分辨率 / 校准偏移）。
class LabelOptions {
  const LabelOptions({
    this.widthMm = 20,
    this.heightMm = 15,
    this.dpi = 203,
    this.offsetXMm = 0,
    this.offsetYMm = 0,
    this.fontFamily,
  });

  final double widthMm;
  final double heightMm;
  final int dpi;
  final double offsetXMm;
  final double offsetYMm;

  /// 留空就是系统字体（Android/iOS/桌面各自的中文字体）。
  /// 只有自检脚本要和桌面端 `render_mono` 用同一字体对比时才指定。
  final String? fontFamily;

  /// 和桌面端一致：`round(mm / 25.4 * dpi)`，最小 8 点。
  int get pixelWidth => math.max(8, (widthMm / 25.4 * dpi).round());
  int get pixelHeight => math.max(8, (heightMm / 25.4 * dpi).round());
  int get widthBytes => (pixelWidth + 7) ~/ 8;
}

/// 单色位图：每行 [widthBytes] 字节，高位在前，1=黑。
class LabelRaster {
  const LabelRaster({
    required this.bits,
    required this.width,
    required this.height,
    required this.widthBytes,
  });

  final Uint8List bits;
  final int width;
  final int height;
  final int widthBytes;

  bool isBlack(int x, int y) => bits[y * widthBytes + (x >> 3)] & (0x80 >> (x & 7)) != 0;

  /// 黑点总数，自检用（空白标签为 0）。
  int get inkPixels {
    var count = 0;
    for (var y = 0; y < height; y++) {
      for (var x = 0; x < width; x++) {
        if (isBlack(x, y)) count++;
      }
    }
    return count;
  }
}

/// 超采样倍数，和桌面端 `PRINT_SUPERSAMPLE = 4` 一致。
///
/// 2×2 只有 5 级平均灰度，1bit 化后斜线/中文笔画仍有台阶；
/// 4×4 有 17 级，边缘位置精确到 1/4 点，打印出来更平顺。
const int kSupersample = 4;

/// RGBA 像素 → 1bit 单色位图（[scale]×[scale] 平均灰度 < 128 记黑）。
///
/// 单独拆出来是为了能脱离引擎单测；[scale] 是超采样倍数。
LabelRaster monoFromRgba(Uint8List rgba, int width, int height, {int scale = kSupersample}) {
  final widthBytes = (width + 7) ~/ 8;
  final bits = Uint8List(widthBytes * height);
  final area = scale * scale;
  for (var y = 0; y < height; y++) {
    for (var x = 0; x < width; x++) {
      var total = 0;
      for (var dy = 0; dy < scale; dy++) {
        for (var dx = 0; dx < scale; dx++) {
          final sx = x * scale + dx;
          final sy = y * scale + dy;
          if (sx >= width * scale || sy >= height * scale) continue;
          final index = (sy * width * scale + sx) * 4;
          // Qt 的 qGray： (r*11 + g*16 + b*5) / 32
          total += (rgba[index] * 11 + rgba[index + 1] * 16 + rgba[index + 2] * 5) >> 5;
        }
      }
      if (total / area < 128) {
        bits[y * widthBytes + (x >> 3)] |= 0x80 >> (x & 7);
      }
    }
  }
  return LabelRaster(bits: bits, width: width, height: height, widthBytes: widthBytes);
}

/// 按 [options] 渲染一张标签；返回可直接送打印机的单色位图。
Future<LabelRaster> renderLabel(LabelContent content, LabelOptions options) async {
  final width = options.pixelWidth;
  final height = options.pixelHeight;
  const scale = kSupersample;

  final recorder = ui.PictureRecorder();
  final canvas = ui.Canvas(recorder);
  canvas.scale(scale.toDouble());
  canvas.drawRect(
    ui.Rect.fromLTWH(0, 0, width.toDouble(), height.toDouble()),
    ui.Paint()..color = const ui.Color(0xFFFFFFFF),
  );

  // 校准偏移：正数把内容往右下推。
  canvas.translate(
    options.offsetXMm / 25.4 * options.dpi,
    options.offsetYMm / 25.4 * options.dpi,
  );
  _drawLabel(canvas, ui.Size(width.toDouble(), height.toDouble()), content, _Fonts(options.fontFamily));

  final picture = recorder.endRecording();
  final image = await picture.toImage(width * scale, height * scale);
  picture.dispose();
  try {
    final data = await image.toByteData(format: ui.ImageByteFormat.rawRgba);
    if (data == null) throw StateError('标签位图转换失败');
    return monoFromRgba(
      data.buffer.asUint8List(data.offsetInBytes, data.lengthInBytes),
      width,
      height,
      scale: scale,
    );
  } finally {
    image.dispose();
  }
}

/// 预览用：把单色位图还原成 1:1 的 ui.Image（黑/白两色，放大看不糊）。
Future<ui.Image> previewImage(LabelRaster raster) {
  final rgba = Uint8List(raster.width * raster.height * 4);
  for (var y = 0; y < raster.height; y++) {
    for (var x = 0; x < raster.width; x++) {
      final level = raster.isBlack(x, y) ? 0 : 255;
      final index = (y * raster.width + x) * 4;
      rgba[index] = level;
      rgba[index + 1] = level;
      rgba[index + 2] = level;
      rgba[index + 3] = 255;
    }
  }
  final completer = Completer<ui.Image>();
  ui.decodeImageFromPixels(
    rgba,
    raster.width,
    raster.height,
    ui.PixelFormat.rgba8888,
    completer.complete,
  );
  return completer.future;
}

const ui.Color _black = ui.Color(0xFF000000);

/// 一个字号下的文本度量与绘制（按字体族复用）。
///
/// 桌面端用 QFontMetricsF；这里用 TextPainter，接口一一对应：
/// `horizontalAdvance` → [width]，`height()` → [lineHeight]。
class _Fonts {
  const _Fonts(this.family);

  final String? family;

  TextStyle _style(double size, {bool bold = false}) => TextStyle(
        fontFamily: family,
        fontSize: size < 1 ? 1 : size,
        fontWeight: bold ? FontWeight.w700 : FontWeight.w400,
        color: _black,
      );

  TextPainter _measure(String text, double size, {bool bold = false}) {
    return TextPainter(
      text: TextSpan(text: text, style: _style(size, bold: bold)),
      textDirection: TextDirection.ltr,
      maxLines: 1,
    )..layout();
  }

  double width(String text, double size, {bool bold = false}) {
    final painter = _measure(text, size, bold: bold);
    final value = painter.width;
    painter.dispose();
    return value;
  }

  double lineHeight(double size) {
    final painter = _measure('Hg', size);
    final value = painter.height;
    painter.dispose();
    return value;
  }

  void draw(
    ui.Canvas canvas,
    String text,
    double size,
    ui.Rect rect, {
    bool bold = false,
    _HAlign align = _HAlign.center,
  }) {
    if (text.isEmpty) return;
    final painter = _measure(text, size, bold: bold);
    final dx = switch (align) {
      _HAlign.left => rect.left,
      _HAlign.center => rect.left + (rect.width - painter.width) / 2,
      _HAlign.right => rect.right - painter.width,
    };
    final dy = rect.top + (rect.height - painter.height) / 2;
    painter.paint(canvas, ui.Offset(dx, dy));
    painter.dispose();
  }

  /// 把文本从大往小试，直到放得进 [width]。
  double fitFont(String text, double width, double maxSize, double minSize, {bool bold = true}) {
    return fitSize(
      text: text,
      width: width,
      maxSize: _pixelSize(maxSize),
      minSize: _pixelSize(minSize),
      measure: (value, size) => this.width(value, size, bold: bold),
    );
  }

  /// 从大往小找能放进 width×height 的折行方案。
  (double, List<String>) fitWrapped(
    String text,
    double width,
    double height,
    double maxSize,
    double minSize,
  ) {
    var size = maxSize < 1 ? 1.0 : maxSize;
    final floor = minSize < 1 ? 1.0 : minSize;
    if (size < floor) size = floor;
    while (true) {
      final pixel = _pixelSize(size);
      final lines = wrapText(text, width, (value) => this.width(value, pixel, bold: true));
      final total = lineHeight(pixel) * 1.02 * lines.length;
      if (total <= height || size <= floor) return (pixel, lines);
      size = math.max(floor, size * 0.93);
    }
  }
}

/// 字号取整：桌面端 `QFont.setPixelSize(int(size))` 是截断，这里保持一致。
double _pixelSize(double size) => size < 1 ? 1 : size.floorToDouble();

enum _HAlign { left, center, right }


/// 和 `draw_label` 相同的纵向分配：料号 / 规格行 / 立创编号 / 格位+角标。
void _drawLabel(ui.Canvas canvas, ui.Size size, LabelContent content, _Fonts fonts) {
  final w = size.width;
  final h = size.height;
  final padX = w * 0.05;
  final padY = h * 0.055;
  final left = padX;
  final innerW = w - padX * 2;
  final innerH = h - padY * 2;

  final pnText = content.printedPn;
  final specLine = content.specLine;
  final lines = specLine.isEmpty ? const <String>[] : [specLine];
  final lcsc = content.lcsc.trim();
  final tag = content.tag;

  final locH = innerH * 0.16;
  final lcscH = lcsc.isEmpty ? 0.0 : innerH * 0.12;
  var lineH = innerH * 0.17;
  var specH = lineH * lines.length;
  final maxSpecH = innerH - locH - lcscH - innerH * 0.34;
  if (specH > maxSpecH && lines.isNotEmpty) {
    lineH = maxSpecH / lines.length;
    specH = lineH * lines.length;
  }
  final pnH = innerH - locH - lcscH - specH;

  // ---- 料号大字 ----
  final pnRect = ui.Rect.fromLTWH(left, padY, innerW, pnH);
  final (pnSize, pnLines) = fonts.fitWrapped(pnText, innerW, pnH, pnH * 1.1, h * 0.10);
  final pnLineH = math.max(1.0, fonts.lineHeight(pnSize) * 1.02);
  var pnY = pnRect.top + math.max(0.0, (pnH - pnLineH * pnLines.length) / 2);
  canvas.save();
  canvas.clipRect(pnRect);
  for (final line in pnLines) {
    fonts.draw(canvas, line, pnSize, ui.Rect.fromLTWH(left, pnY, innerW, pnLineH), bold: true);
    pnY += pnLineH;
  }
  canvas.restore();

  // ---- 规格行（封装 + 耐压）----
  var y = padY + pnH;
  for (final line in lines) {
    final rect = ui.Rect.fromLTWH(left, y, innerW, lineH);
    final size = fonts.fitFont(line, innerW, lineH * 0.84, h * 0.09);
    fonts.draw(canvas, line, size, rect, bold: true);
    y += lineH;
  }

  // ---- 立创编号 ----
  if (lcsc.isNotEmpty) {
    final rect = ui.Rect.fromLTWH(left, y, innerW, lcscH);
    final text = '立创 $lcsc';
    final size = fonts.fitFont(text, innerW, lcscH * 0.85, h * 0.08);
    fonts.draw(canvas, text, size, rect, bold: true);
  }

  // ---- 格位 + 右下角分类角标 ----
  final bottom = ui.Rect.fromLTWH(left, h - padY - locH, innerW, locH);
  final locSize = _pixelSize(math.min(h * 0.15, locH * 0.9));
  fonts.draw(canvas, content.cellLabel, locSize, bottom, bold: true, align: _HAlign.left);

  if (content.showTag) {
    final size = fonts.fitFont(tag, innerW * 0.58, h * 0.115, h * 0.085);
    fonts.draw(canvas, tag, size, bottom, bold: true, align: _HAlign.right);
  }
}
