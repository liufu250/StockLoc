// 本地「拍照数元件」的算法回归：合成照片（白底黑件 / 黑底亮件），不依赖相机。
import 'dart:math' as math;
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:image/image.dart' as img;
import 'package:stockloc_mobile/ai/component_count.dart';

const int _partW = 20;
const int _partH = 12;
const int _partArea = _partW * _partH;

int _clampInt(int value, int min, int max) =>
    value < min ? min : (value > max ? max : value);

/// 铺一版元件：网格 + 细小抖动，格间距留够，保证互不接触。
///
/// [pairs] 是「两颗挤在一起」的组数；[pairOverlap] 是这两颗重叠的像素数
/// （0 = 刚好贴住，`_partW ~/ 2` = 重叠一半）。
Uint8List _photo({
  int singles = 12,
  int pairs = 0,
  int pairOverlap = 0,
  bool darkParts = true,
  int width = 440,
  int height = 320,
  int seed = 3,
  bool specks = false,
}) {
  final image = img.Image(width: width, height: height);
  img.fill(
    image,
    color: darkParts ? img.ColorRgb8(245, 245, 240) : img.ColorRgb8(24, 24, 26),
  );
  final partColor = darkParts ? img.ColorRgb8(35, 35, 40) : img.ColorRgb8(235, 235, 230);
  final random = math.Random(seed);

  final columns = 6;
  final rows = math.max(1, ((singles + pairs * 2) / columns).ceil());
  final cellW = width / columns;
  final cellH = height / rows;

  var index = 0;
  int nextX() {
    final col = index % columns;
    index++;
    return (col * cellW + cellW / 2).round();
  }

  int nextY() {
    final row = (index - 1) ~/ columns;
    return (row * cellH + cellH / 2).round();
  }

  void part(int centerX, int centerY) {
    final x1 = _clampInt(centerX - _partW ~/ 2 + random.nextInt(5) - 2, 0, width - _partW);
    final y1 = _clampInt(centerY - _partH ~/ 2 + random.nextInt(5) - 2, 0, height - _partH);
    img.fillRect(
      image,
      x1: x1,
      y1: y1,
      x2: math.min(width - 1, x1 + _partW - 1),
      y2: math.min(height - 1, y1 + _partH - 1),
      color: partColor,
    );
  }

  for (var i = 0; i < singles; i++) {
    part(nextX(), nextY());
  }
  for (var i = 0; i < pairs; i++) {
    // 两颗并排挤在一起：贴住（或重叠一半）后并成一个，正是「挨着 / 重叠」的样子。
    final x = nextX();
    final y = nextY();
    final pairWidth = _partW * 2 - pairOverlap;
    final x1 = _clampInt(x - _partW + 1, 0, width - pairWidth);
    final y1 = _clampInt(y - _partH ~/ 2, 0, height - _partH);
    img.fillRect(
      image,
      x1: x1,
      y1: y1,
      x2: math.min(width - 1, x1 + pairWidth - 1),
      y2: math.min(height - 1, y1 + _partH - 1),
      color: partColor,
    );
  }

  if (specks) {
    // 丝印 / 灰尘：一堆 2×2 的小点，不该被当成元件。
    for (var i = 0; i < 80; i++) {
      final x = random.nextInt(width - 2);
      final y = random.nextInt(height - 2);
      img.fillRect(
        image,
        x1: x,
        y1: y,
        x2: x + 1,
        y2: y + 1,
        color: partColor,
      );
    }
  }

  return img.encodePng(image);
}

CountOutcome _count(Uint8List bytes) =>
    countComponents(CountRequest(bytes, includePhoto: false));

void main() {
  test('白底深色元件：数出来的个数和摆的个数一致', () {
    final outcome = _count(_photo(singles: 12));
    expect(outcome.count, 12);
    expect(outcome.blobs.length, 12);
    expect(outcome.typicalPx, closeTo(math.sqrt(_partArea), 2));
    // 白底深件：前景是暗的那一边。
    expect(outcome.brightParts, isFalse);
  });

  test('黑底亮色元件：不用切设置，自动按亮的那一边数', () {
    final outcome = _count(_photo(singles: 9, darkParts: false));
    expect(outcome.count, 9);
    expect(outcome.brightParts, isTrue);
  });

  test('丝印 / 灰尘小点不会被当成元件', () {
    final outcome = _count(_photo(singles: 12, specks: true));
    expect(outcome.count, 12);
  });

  test('个别几颗粘在一起：按面积折算，总数仍然对', () {
    final outcome = _count(_photo(singles: 6, pairs: 3));
    expect(outcome.count, 12);
    expect(outcome.merged, 3);
    // 3 个合并块 + 6 个单颗 = 9 处，其中 3 处各算 2 个。
    expect(outcome.blobs.length, 9);
    expect(outcome.blobs.where((blob) => blob.count == 2).length, 3);
  });

  test('两颗重叠一半：并集面积只有 1.5 颗，靠外框也能数出 2 颗', () {
    final outcome = _count(
      _photo(singles: 6, pairs: 3, pairOverlap: _partW ~/ 2),
    );
    expect(outcome.count, 12);
    expect(outcome.merged, 3);
    expect(outcome.blobs.where((blob) => blob.count == 2).length, 3);
  });

  test('叠成 2×2 的一坨（同一封装）：按外框数出 4 颗', () {
    const width = 440;
    const height = 320;
    final image = img.Image(width: width, height: height);
    img.fill(image, color: img.ColorRgb8(245, 245, 240));
    void put(int x, int y) {
      img.fillRect(
        image,
        x1: x,
        y1: y,
        x2: x + _partW - 1,
        y2: y + _partH - 1,
        color: img.ColorRgb8(35, 35, 40),
      );
    }

    // 6 颗单颗，给「一颗多大」当尺子。
    for (var i = 0; i < 6; i++) {
      put(30 + i * 66, 20);
    }
    // 2×2：横竖各重叠一半，并集 30×18（2.25 颗的面积，4 颗的外框）。
    put(60, 150);
    put(70, 150);
    put(60, 156);
    put(70, 156);

    final outcome = _count(img.encodePng(image));
    expect(outcome.count, 10);
    expect(outcome.blobs.where((blob) => blob.count == 4).length, 1);
  });

  test('横竖混着摆：竖着的也各算一颗，不会被拆开', () {
    const width = 440;
    const height = 320;
    final image = img.Image(width: width, height: height);
    img.fill(image, color: img.ColorRgb8(245, 245, 240));
    void put(int left, int top, {bool standing = false}) {
      final w = standing ? _partH : _partW;
      final h = standing ? _partW : _partH;
      img.fillRect(
        image,
        x1: left,
        y1: top,
        x2: left + w - 1,
        y2: top + h - 1,
        color: img.ColorRgb8(35, 35, 40),
      );
    }

    // 第一行 6 颗横躺，第三行 6 颗竖着
    for (var i = 0; i < 6; i++) {
      put(30 + i * 66, 40);
      put(30 + i * 66, 240, standing: true);
    }
    // 中间两组「竖着并排重叠一半」：并集 18×20，仍然该算 4 颗
    put(120, 140, standing: true);
    put(126, 140, standing: true);
    put(300, 140, standing: true);
    put(306, 140, standing: true);

    final outcome = _count(img.encodePng(image));
    expect(outcome.count, 16);
  });

  test('元件装在盒子里（盒子放在桌上）：先找容器内部，再在里面数', () {
    const width = 480;
    const height = 360;
    final image = img.Image(width: width, height: height);
    // 桌面：深色木纹
    img.fill(image, color: img.ColorRgb8(96, 66, 40));
    for (var y = 0; y < height; y += 14) {
      img.fillRect(
        image,
        x1: 0,
        y1: y,
        x2: width - 1,
        y2: y + 3,
        color: img.ColorRgb8(78, 52, 32),
      );
    }
    // 盒底面：浅色圆角矩形（离画面四边都留距离）
    img.fillRect(
      image,
      x1: 90,
      y1: 60,
      x2: 390,
      y2: 300,
      color: img.ColorRgb8(238, 234, 226),
      radius: 24,
    );
    // 盒子里 12 颗深色元件：6 横 6 竖
    void put(int left, int top, {bool standing = false}) {
      final w = standing ? 14 : 28;
      final h = standing ? 28 : 14;
      img.fillRect(
        image,
        x1: left,
        y1: top,
        x2: left + w - 1,
        y2: top + h - 1,
        color: img.ColorRgb8(58, 56, 60),
      );
    }

    for (var i = 0; i < 6; i++) {
      put(120 + i * 42, 110);
      put(120 + i * 42, 220, standing: true);
    }

    final outcome = _count(img.encodePng(image));
    expect(outcome.count, 12);
    expect(outcome.containerRefined, isTrue);
  });

  test('元件占了大半画面也不会把前景判反（边缘是背景就按背景算）', () {
    const width = 300;
    const height = 240;
    final image = img.Image(width: width, height: height);
    img.fill(image, color: img.ColorRgb8(245, 245, 240));
    for (var row = 0; row < 3; row++) {
      for (var col = 0; col < 4; col++) {
        final x = col * 75 + 37;
        final y = row * 80 + 42;
        img.fillRect(
          image,
          x1: x - 35,
          y1: y - 27,
          x2: x + 34,
          y2: y + 27,
          color: img.ColorRgb8(40, 40, 44),
        );
      }
    }
    // 12 个 70×55 的块占了画面 64%：按「少数派」会判反，按边缘判才对。
    final outcome = _count(img.encodePng(image));
    expect(outcome.count, 12);
    expect(outcome.brightParts, isFalse);
  });

  test('空画面：0 个 + 一句人话提示，不抛异常', () {
    final outcome = _count(_photo(singles: 0, pairs: 0));
    expect(outcome.count, 0);
    expect(outcome.blobs, isEmpty);
    expect(outcome.notes, isNotEmpty);
  });

  test('检测框贴着元件本身：宽高和摆的元件对得上（不是整张图、也不是一个点）', () {
    final outcome = countComponents(CountRequest(_photo(singles: 4)));
    expect(outcome.blobs, isNotEmpty);
    for (final blob in outcome.blobs) {
      final boxWidth = blob.halfWidth * 2 * outcome.width;
      final boxHeight = blob.halfHeight * 2 * outcome.width;
      expect(boxWidth, closeTo(_partW, 2));
      expect(boxHeight, closeTo(_partH, 2));
    }
  });

  test('读不出来的图：抛 CountException，message 给人看', () {
    expect(
      () => countComponents(CountRequest(Uint8List.fromList([1, 2, 3]))),
      throwsA(isA<CountException>()),
    );
  });

  test('带回摆正后的照片：JPEG 字节不为空，长宽和检测框都在 0..1', () {
    final outcome = countComponents(CountRequest(_photo(singles: 4)));
    expect(outcome.photo, isNotEmpty);
    expect(outcome.width, lessThanOrEqualTo(1000));
    for (final blob in outcome.blobs) {
      expect(blob.cx, inInclusiveRange(0, 1));
      expect(blob.cy, inInclusiveRange(0, 1));
      expect(blob.halfWidth, greaterThan(0));
      expect(blob.halfHeight, greaterThan(0));
      expect(blob.included, isTrue);
    }
  });
}
