/// 本地「拍照数元件」：整条链路都在手机里跑，不联网、也不调视觉模型。
///
/// 算法是经典图像分割，不依赖封装规格表 —— 所以 0402 到 SOP / QFN 都能数，
/// 只是因为「一个元件在照片里占多大」是当场量出来的，不是写死的：
/// 1. 按 EXIF 摆正、缩到长边 1000px（速度和精度的折中，0402 也还剩几个像素）；
/// 2. 亮度直方图求 Otsu 阈值，前景取「不同于画面四边（背景）的那一边」：
///    白纸黑件、黑垫亮件都不用切换设置；
/// 3. 8 邻域连通域标号，用**按面积加权的中位数 + 整数倍拟合**估出一颗的面积，
///    再用「面积接近它的那批连通域」量出一颗的外框（宽 × 高）；
/// 4. 比一颗小很多的当噪点丢掉；大的是粘连 / 重叠，按「外框能塞下几颗」结合
///    面积折算 —— 同一张照片是同一种封装时最准（界面里也这么要求）；
/// 5. 只把位置（归一化坐标）交回界面，框由 Flutter 画 ——
///    用户点一下就能去掉误判的框，不用重新算图。
///
/// 已知边界（界面里也要说清）：
/// · 要求「同一张照片里的元件是同一种封装、大小一致」，混装 0402 和 SOP 会估错；
/// · 重叠超过一半就只剩「外框 + 面积」两条线索：三颗叠成一排只能看出两颗，
///   完全叠在一起的两颗没有任何线索能发现，只能摊开拍；
/// · 白瓷电容放在白纸上对比度不够时，Otsu 会把背景也当成前景，数量会偏大。
library;

import 'dart:math' as math;
import 'dart:typed_data';

import 'package:flutter/foundation.dart' show compute;
import 'package:image/image.dart' as img;

/// 读图 / 分割失败时抛这个，`message` 直接给人看。
class CountException implements Exception {
  const CountException(this.message);

  final String message;

  @override
  String toString() => message;
}

/// 一次识别请求。字段都是简单类型，可以整包丢进 isolate。
class CountRequest {
  const CountRequest(
    this.bytes, {
    this.minSizeRatio = 0.35,
    this.longEdge = 1000,
    this.maxSplit = 40,
    this.includePhoto = true,
  });

  /// 原始照片（JPEG / PNG 都行）。
  final Uint8List bytes;

  /// 比「典型元件面积 × 这个系数」还小的连通域当噪点丢掉。
  /// 调大 = 少算（更保守），调小 = 多算（更容易把丝印、灰尘算进来）。
  final double minSizeRatio;

  /// 工作分辨率的长边。越小越快，越大对小封装越友好。
  final int longEdge;

  /// 一个连通域最多折算成几个（防止背景、手掌被折算成几百个）。
  final int maxSplit;

  /// 是否带回摆正 + 缩放后的照片（界面要拿它当底图画圈）。测试里关掉省时间。
  final bool includePhoto;
}

/// 照片里一处「算作元件」的位置，坐标都归一化到 0..1。
class CountBlob {
  CountBlob({
    required this.cx,
    required this.cy,
    required this.halfWidth,
    required this.halfHeight,
    required this.count,
  });

  /// 中心点：`cx` 是宽度的比例，`cy` 是高度的比例。
  final double cx;
  final double cy;

  /// 检测框的半宽 / 半高，**都归一化到宽度**（按宽度的比例算，
  /// 画图时统一乘图片宽度，长宽比才不会变形）。
  final double halfWidth;
  final double halfHeight;

  /// 这一处算几个：粘在一起的会大于 1。
  final int count;

  /// 界面上可以点掉；点掉的不计入总数。
  bool included = true;
}

/// 识别结果。
class CountOutcome {
  const CountOutcome({
    required this.count,
    required this.blobs,
    required this.photo,
    required this.width,
    required this.height,
    required this.typicalPx,
    required this.brightParts,
    required this.merged,
    required this.containerRefined,
    required this.notes,
    required this.elapsed,
  });

  /// 自动数出来的个数（不含用户在界面上手动加减的部分）。
  final int count;

  final List<CountBlob> blobs;

  /// 摆正 + 缩放后的照片（JPEG）。`includePhoto: false` 时是空数组。
  final Uint8List photo;

  final int width;
  final int height;

  /// 估算的「一个元件」等效直径，工作分辨率下的像素。
  final double typicalPx;

  /// 前景比背景亮（黑垫上放元件）还是暗（白纸上放元件）。
  final bool brightParts;

  /// 有几处是粘在一起按面积折算的。
  final int merged;

  /// 是不是走了「盒子/袋子内部再分一次」这条路（元件装在容器里拍的）。
  final bool containerRefined;

  /// 给人看的提示（太小 / 太挤 / 有粘连……），可以空。
  final List<String> notes;

  final Duration elapsed;

  /// 高 / 宽，界面拿它算 AspectRatio。
  double get aspect => height == 0 ? 1 : height / width;
}

/// 在主 isolate 外跑，界面上不会卡。
Future<CountOutcome> countComponentsAsync(CountRequest request) =>
    compute(countComponents, request);

/// 同步版：测试直接调；界面请用 [countComponentsAsync]。
CountOutcome countComponents(CountRequest request) {
  final watch = Stopwatch()..start();

  final decoded = img.decodeImage(request.bytes);
  if (decoded == null || decoded.width < 8 || decoded.height < 8) {
    throw const CountException('这张图读不出来（或者太小了），重拍一张试试。');
  }

  // EXIF 里带旋转的照片：先摆正，否则界面上的圈会和元件对不上。
  var work = img.bakeOrientation(decoded);
  final longEdge = math.max(work.width, work.height);
  if (longEdge > request.longEdge) {
    final scale = request.longEdge / longEdge;
    work = img.copyResize(
      work,
      width: math.max(1, (work.width * scale).round()),
      height: math.max(1, (work.height * scale).round()),
      interpolation: img.Interpolation.average,
    );
  }

  final width = work.width;
  final height = work.height;
  final total = width * height;

  final luminance = Uint8List(total);
  var at = 0;
  for (final pixel in work) {
    luminance[at++] =
        math.min(255, math.max(0, pixel.luminance.round()));
  }

  final histogram = List<int>.filled(256, 0);
  for (final value in luminance) {
    histogram[value]++;
  }
  final threshold = _otsu(histogram, total);

  var dark = 0;
  for (var value = 0; value <= threshold; value++) {
    dark += histogram[value];
  }

  // 背景一定贴着画面四条边，元件一般不会绕着拍一圈 —— 用边缘亮度判前景比
  // 「少数派」稳：拍得很满时，元件反而可能占多数。
  final darkRatio = dark / total;
  final borderMedian = _borderMedian(luminance, width, height);
  var brightParts = borderMedian <= threshold;
  if ((borderMedian - threshold).abs() <= 12) {
    // 边缘正好卡在阈值上（背景和元件颜色接近、或者满画面都是元件）：
    // 这时候退回「少数派」兜底。
    brightParts = darkRatio > 0.5;
  }

  final foreground = Uint8List(total);
  for (var i = 0; i < total; i++) {
    final isDark = luminance[i] <= threshold;
    foreground[i] = (brightParts ? !isDark : isDark) ? 1 : 0;
  }

  final labelled = _label(foreground, width, height);
  // 「元件装在盒子里」的拍法：整片盒底会连成一大块，按背景被丢掉 → 数出 0。
  // 这种时候在那一块内部再分一次，容器里的少数派才是元件。
  final refined = _refineContainer(labelled, luminance, width, height);
  final spots = refined ?? labelled.spots;
  final containerRefined = refined != null;

  if (spots.isEmpty) {
    return CountOutcome(
      count: 0,
      blobs: const [],
      photo: request.includePhoto ? img.encodeJpg(work, quality: 80) : Uint8List(0),
      width: width,
      height: height,
      typicalPx: 0,
      brightParts: brightParts,
      merged: 0,
      containerRefined: false,
      notes: const [
        '画面里没找到和背景明显不同的成片元件。\n'
            '换一个反差大的底（白纸 / 黑防静电垫），把元件摊开再拍。',
      ],
      elapsed: watch.elapsed,
    );
  }

  final typical = _estimateUnitArea(spots);
  // 同一张照片基本是同一种封装，长宽是固定的：用单颗的中位外框当尺子，
  // 粘连 / 重叠的一坨按「外框能塞下几颗」来数，比只看面积准得多。
  final unit = _unitBox(spots, typical);

  final minArea = math.max(6.0, typical * request.minSizeRatio);
  final maxArea = total * 0.2; // 超过画面的 20% 基本是背景 / 手 / 桌面
  final blobs = <CountBlob>[];
  var count = 0;
  var merged = 0;
  var foregroundArea = 0;
  for (final spot in spots) {
    foregroundArea += spot.area;
    if (spot.area < minArea || spot.area > maxArea) continue;
    var pieces = 1;
    if (typical > 0) {
      final ratio = spot.area / typical;
      final byArea = ratio.round();
      // 元件横着竖着都可能：两种朝向各按外框塞一遍，取和面积（下界）最接近的那个。
      var byBox = 1;
      if (!unit.isEmpty) {
        final boxWidth = spot.halfWidth * 2;
        final boxHeight = spot.halfHeight * 2;
        final lying = _gridCount(boxWidth, boxHeight, unit.longSide, unit.shortSide);
        final standing =
            _gridCount(boxWidth, boxHeight, unit.shortSide, unit.longSide);
        // 按长宽比认朝向：元件横躺还是竖着，看这一坨的外框像哪一种。
        final unitAspect = math.log(unit.longSide / unit.shortSide);
        final boxAspect = math.log(boxWidth / boxHeight);
        byBox = (boxAspect - unitAspect).abs() <= (boxAspect + unitAspect).abs()
            ? lying
            : standing;
      }
      // 外框大了一截 **且** 面积也有富余才拆：单颗被摆成 45° 时外框会变大，
      // 但面积不变，不能因此拆成两颗。
      if ((byBox >= 2 && ratio >= 1.3) || ratio >= 1.8) {
        var estimate = math.max(byArea, byBox);
        // 遮挡能藏掉一部分面积，但藏不了太多：给个上界，别让网格拟合离谱。
        final cap = ratio.ceil() + 1;
        if (estimate > cap) estimate = cap;
        if (estimate > request.maxSplit) estimate = request.maxSplit;
        if (estimate > 1) {
          pieces = estimate;
          merged++;
        }
      }
    }
    count += pieces;
    blobs.add(CountBlob(
      cx: spot.cx / width,
      cy: spot.cy / height,
      halfWidth: spot.halfWidth / width,
      halfHeight: spot.halfHeight / width,
      count: pieces,
    ));
  }

  final typicalPx = typical > 0 ? math.sqrt(typical) : 0.0;
  final coverage = foregroundArea / total;
  final notes = <String>[
    if (count == 0)
      '这些连通域的尺寸都对不上「元件」的典型大小，可能拍得太远或者背景太花。',
    if (typicalPx > 0 && typicalPx < 8)
      '元件在照片里只有约 ${typicalPx.round()} 像素宽，偏小；'
          '凑近一点（或用主摄微距）再拍会更准。',
    if (coverage > 0.5)
      '画面里有 ${(coverage * 100).round()}% 的像素被当成了元件，摊得太挤，'
          '容易粘成一团；分两三次拍更稳。',
    if (merged > 0)
      '有 $merged 处元件挨着或重叠，是按「外框能塞下几颗」折算的（照片上标 ×N）；'
          '叠得越多越不准，点框可以去掉/加回。',
    if (brightParts && !containerRefined)
      '这张是「暗底亮件」，已经按亮的那一边数，换背景不用改设置。',
    if (containerRefined)
      '这张像是「元件装在盒子/袋子里」拍的：先找到容器内部那一片，再在它里面数。',
    if (count > 0 && typicalPx >= 8)
      '自动判读只按「这一堆大小差不多」来估，混装不同封装时要自己核对。',
  ];

  return CountOutcome(
    count: count,
    blobs: blobs,
    photo: request.includePhoto ? img.encodeJpg(work, quality: 80) : Uint8List(0),
    width: width,
    height: height,
    typicalPx: typicalPx,
    brightParts: brightParts,
    merged: merged,
    containerRefined: containerRefined,
    notes: notes,
    elapsed: watch.elapsed,
  );
}

/// 一处连通域。
class _Spot {
  _Spot({
    required this.label,
    required this.area,
    required this.cx,
    required this.cy,
    required this.minX,
    required this.minY,
    required this.maxX,
    required this.maxY,
  });

  /// 这次标号里的编号（1 起），用来从 `_Labelled.labels` 里认回像素。
  final int label;

  final int area;
  final double cx;
  final double cy;

  /// 外接框（像素，含端点）。
  final int minX;
  final int minY;
  final int maxX;
  final int maxY;

  double get halfWidth => (maxX - minX + 1) / 2;
  double get halfHeight => (maxY - minY + 1) / 2;

  int get boxWidth => maxX - minX + 1;
  int get boxHeight => maxY - minY + 1;

  /// 贴着画面四边的多半是背景（桌面、纸边），不是装在容器里的那一块。
  bool touchesBorder(int width, int height) =>
      minX <= 0 || minY <= 0 || maxX >= width - 1 || maxY >= height - 1;
}

/// 一次标号的结果：连通域统计 + 逐像素编号。
class _Labelled {
  const _Labelled(this.spots, this.labels);

  final List<_Spot> spots;
  final Int32List labels;
}

/// 8 邻域连通域标号（迭代式，不用递归，大图也不会爆栈）。
_Labelled _label(Uint8List foreground, int width, int height) {
  final labels = Int32List(width * height);
  final spots = <_Spot>[];
  final stack = <int>[];
  var next = 0;

  for (var start = 0; start < foreground.length; start++) {
    if (foreground[start] == 0 || labels[start] != 0) continue;
    next++;
    labels[start] = next;
    stack.add(start);
    var area = 0;
    var sumX = 0;
    var sumY = 0;
    var minX = width;
    var minY = height;
    var maxX = 0;
    var maxY = 0;
    while (stack.isNotEmpty) {
      final index = stack.removeLast();
      final x = index % width;
      final y = index ~/ width;
      area++;
      sumX += x;
      sumY += y;
      if (x < minX) minX = x;
      if (x > maxX) maxX = x;
      if (y < minY) minY = y;
      if (y > maxY) maxY = y;
      for (var dy = -1; dy <= 1; dy++) {
        final ny = y + dy;
        if (ny < 0 || ny >= height) continue;
        final rowBase = ny * width;
        for (var dx = -1; dx <= 1; dx++) {
          if (dx == 0 && dy == 0) continue;
          final nx = x + dx;
          if (nx < 0 || nx >= width) continue;
          final other = rowBase + nx;
          if (foreground[other] == 0 || labels[other] != 0) continue;
          labels[other] = next;
          stack.add(other);
        }
      }
    }
    // 单像素噪点不进候选，省得干扰后面的估值。
    if (area < 4) continue;
    spots.add(_Spot(
      label: next,
      area: area,
      cx: sumX / area,
      cy: sumY / area,
      minX: minX,
      minY: minY,
      maxX: maxX,
      maxY: maxY,
    ));
  }
  return _Labelled(spots, labels);
}

/// 大区域内部再分一次（元件装在盒子 / 袋子 / 托盘里拍的）。
///
/// 容器底面会连成一整块，按 `maxArea` 当背景丢掉，结果整张照片数出 0。
/// 这里挑出最大的一块**不贴边**的区域当容器内部，把坐在这块上的元件（它们
/// 本身是「洞」）一起圈进来，再在里面求一次 Otsu：容器底是多数派，元件是
/// 少数派 —— 横着竖着都一视同仁。
///
/// 返回 null 表示没必要（没有这种大块，或者里面没分出新东西）。
List<_Spot>? _refineContainer(
  _Labelled labelled,
  Uint8List luminance,
  int width,
  int height,
) {
  final total = width * height;
  _Spot? container;
  for (final spot in labelled.spots) {
    if (spot.area < total * 0.12) continue;
    if (spot.touchesBorder(width, height)) continue;
    if (container == null || spot.area > container.area) container = spot;
  }
  if (container == null) return null;

  // 只有「明显比画面里别的东西大一大截」的那块才当容器：一颗料不会占这么大。
  final others = [
    for (final spot in labelled.spots)
      if (!identical(spot, container)) spot,
  ];
  if (others.isNotEmpty) {
    final largest = others.map((spot) => spot.area).reduce(math.max);
    if (container.area < largest * 4) return null;
  }

  // 外接框内：容器像素 + 它内部的洞（元件坐在底面上，相对底面就是洞）。
  final boxWidth = container.boxWidth;
  final boxHeight = container.boxHeight;
  final solid = Uint8List(boxWidth * boxHeight);
  for (var y = 0; y < boxHeight; y++) {
    final row = (container.minY + y) * width + container.minX;
    for (var x = 0; x < boxWidth; x++) {
      if (labelled.labels[row + x] == container.label) {
        solid[y * boxWidth + x] = 1;
      }
    }
  }
  // 从外接框四边灌一遍，灌不到的地方就是「内部」。
  final outside = Uint8List(boxWidth * boxHeight);
  final stack = <int>[];
  void seed(int x, int y) {
    final index = y * boxWidth + x;
    if (solid[index] == 1 || outside[index] == 1) return;
    outside[index] = 1;
    stack.add(index);
  }

  for (var x = 0; x < boxWidth; x++) {
    seed(x, 0);
    seed(x, boxHeight - 1);
  }
  for (var y = 0; y < boxHeight; y++) {
    seed(0, y);
    seed(boxWidth - 1, y);
  }
  while (stack.isNotEmpty) {
    final index = stack.removeLast();
    final x = index % boxWidth;
    final y = index ~/ boxWidth;
    if (x > 0) seed(x - 1, y);
    if (x < boxWidth - 1) seed(x + 1, y);
    if (y > 0) seed(x, y - 1);
    if (y < boxHeight - 1) seed(x, y + 1);
  }

  bool isInside(int x, int y) {
    final index = y * boxWidth + x;
    return solid[index] == 1 || outside[index] == 0;
  }

  final histogram = List<int>.filled(256, 0);
  var inside = 0;
  for (var y = 0; y < boxHeight; y++) {
    final row = (container.minY + y) * width + container.minX;
    for (var x = 0; x < boxWidth; x++) {
      if (!isInside(x, y)) continue;
      histogram[luminance[row + x]]++;
      inside++;
    }
  }
  if (inside * 4 < total) return null; // 这一块连画面 1/4 都不到，不值得折腾

  final threshold = _otsu(histogram, inside);
  var dark = 0;
  for (var value = 0; value <= threshold; value++) {
    dark += histogram[value];
  }
  final brightInside = dark * 2 > inside; // 少数派是亮的

  final mask = Uint8List(total);
  var found = 0;
  for (var y = 0; y < boxHeight; y++) {
    final row = (container.minY + y) * width + container.minX;
    for (var x = 0; x < boxWidth; x++) {
      if (!isInside(x, y)) continue;
      final isDark = luminance[row + x] <= threshold;
      if (brightInside ? !isDark : isDark) {
        mask[row + x] = 1;
        found++;
      }
    }
  }
  // 里面几乎找不到不一样的东西：别硬分，保持原样。
  if (found < inside * 0.02) return null;

  final inner = _label(mask, width, height);
  // 容器里总该有几颗；只分出 1~2 块多半是把某个大件自己的明暗分开了。
  if (inner.spots.length < 3) return null;

  return [
    for (final spot in labelled.spots)
      if (!identical(spot, container)) spot,
    ...inner.spots,
  ];
}

/// 画面四边一圈亮度的中位数：什么颜色压在边上，那多半就是背景。
int _borderMedian(Uint8List luminance, int width, int height) {
  final histogram = List<int>.filled(256, 0);
  var count = 0;
  void add(int x, int y) {
    histogram[luminance[y * width + x]]++;
    count++;
  }

  for (var x = 0; x < width; x++) {
    add(x, 0);
    if (height > 1) add(x, height - 1);
  }
  for (var y = 1; y < height - 1; y++) {
    add(0, y);
    if (width > 1) add(width - 1, y);
  }
  if (count == 0) return 255;
  var acc = 0;
  for (var value = 0; value < 256; value++) {
    acc += histogram[value];
    if (acc * 2 >= count) return value;
  }
  return 255;
}

/// 按面积加权的中位数：返回「一半前景像素落在比它小的连通域里」的那个面积。
double _weightedMedianArea(List<_Spot> spots) {
  if (spots.isEmpty) return 0;
  final sorted = [...spots]..sort((a, b) => a.area.compareTo(b.area));
  var total = 0;
  for (final spot in sorted) {
    total += spot.area;
  }
  var acc = 0;
  for (final spot in sorted) {
    acc += spot.area;
    if (acc * 2 >= total) return spot.area.toDouble();
  }
  return sorted.last.area.toDouble();
}

/// 单颗元件的外框（像素）：只记长边和短边，不带朝向。
///
/// 元件被随手一扔就是任意方向，所以拆粘连时两种朝向各算一次，
/// 取和面积最接近的那个解释（见 `_gridCount`）。
class _UnitBox {
  const _UnitBox(this.longSide, this.shortSide);

  final double longSide;
  final double shortSide;

  bool get isEmpty => longSide <= 0 || shortSide <= 0;
}

/// 「一颗」占的外框：面积接近典型值的那批连通域，取长边 / 短边的中位数。
///
/// 同一种封装的元件尺寸是固定的，量出这个尺子以后，粘连的一坨就能按
/// 「横着塞几颗 × 竖着塞几颗」来数 —— 比只看面积更抗重叠：
/// 两颗并排重叠一半，并集面积只有 1.5 颗，但外框宽正好是 2 颗。
_UnitBox _unitBox(List<_Spot> spots, double typical) {
  if (typical <= 0) return const _UnitBox(0, 0);
  final singles = spots
      .where((spot) => spot.area >= typical * 0.75 && spot.area <= typical * 1.3)
      .toList(growable: false);
  if (singles.length < 2) return const _UnitBox(0, 0);
  final longs = [
    for (final spot in singles)
      math.max(spot.halfWidth, spot.halfHeight) * 2,
  ]..sort();
  final shorts = [
    for (final spot in singles)
      math.min(spot.halfWidth, spot.halfHeight) * 2,
  ]..sort();
  return _UnitBox(
    longs[longs.length ~/ 2],
    shorts[shorts.length ~/ 2],
  );
}

/// 一个外框按「元件长边朝这个方向」能塞下几颗。
int _gridCount(double width, double height, double unitLong, double unitShort) {
  final columns = math.max(1, (width / unitLong).round());
  final rows = math.max(1, (height / unitShort).round());
  return columns * rows;
}

/// 估「一个元件」的面积（工作分辨率下的像素数）。
///
/// 只靠一张照片，最可靠的线索是**尺寸的众数**：同一封装每颗的边长是一样的，
/// 合并/重叠只会让连通域变大、把尺寸往大的一侧摊开，不会在单颗尺寸上堆出
/// 一个新的峰。所以：
/// 1. 先把灰尘 / 丝印（比中位数小一大截的）剔掉；
/// 2. 对 sqrt(面积)（也就是等效边长）做直方图，3 格平滑后取最高的一格 ——
///    单颗元件会在这里扎堆，粘成一片的那些尺寸散在更大的 bin 上；
/// 3. 落在这格附近的实际尺寸取中位数，平方回面积。
///
/// 比「整数倍拟合」稳：密堆时连通域面积是连续变化的（1.3 颗、1.7 颗都有），
/// 整数倍根本拟合不上，会退化成一个小单位把每颗都数成两个。
double _estimateUnitArea(List<_Spot> spots) {
  if (spots.isEmpty) return 0;
  final median = _weightedMedianArea(spots);
  if (median <= 0) return 0;
  final floor = math.max(6.0, median * 0.15);
  final sizes = <double>[
    for (final spot in spots)
      if (spot.area >= floor) math.sqrt(spot.area.toDouble()),
  ];
  if (sizes.isEmpty) return median;
  if (sizes.length == 1) return sizes.first * sizes.first;

  var min = sizes.first;
  var max = sizes.first;
  for (final size in sizes) {
    if (size < min) min = size;
    if (size > max) max = size;
  }
  if (max - min < 1) return sizes.first * sizes.first;

  const bins = 24;
  final width = (max - min) / bins;
  final histogram = List<int>.filled(bins, 0);
  for (final size in sizes) {
    var index = ((size - min) / width).floor();
    if (index >= bins) index = bins - 1;
    if (index < 0) index = 0;
    histogram[index]++;
  }

  var bestBin = 0;
  var bestValue = -1.0;
  for (var index = 0; index < bins; index++) {
    final left = index > 0 ? histogram[index - 1] : 0;
    final right = index < bins - 1 ? histogram[index + 1] : 0;
    final value = left * 0.5 + histogram[index] + right * 0.5;
    if (value > bestValue) {
      bestValue = value;
      bestBin = index;
    }
  }

  final center = min + (bestBin + 0.5) * width;
  final near = <double>[
    for (final size in sizes)
      if ((size - center).abs() <= width * 1.5) size,
  ]..sort();
  final size = near.isEmpty ? center : near[near.length ~/ 2];
  return size * size;
}

/// 大津法（Otsu）：返回暗部（<= 阈值）的最后一个灰度值。
int _otsu(List<int> histogram, int total) {
  var sum = 0.0;
  for (var value = 0; value < 256; value++) {
    sum += value * histogram[value];
  }
  var sumBack = 0.0;
  var weightBack = 0;
  var best = -1.0;
  var threshold = 127;
  for (var value = 0; value < 256; value++) {
    weightBack += histogram[value];
    if (weightBack == 0) continue;
    final weightFore = total - weightBack;
    if (weightFore == 0) break;
    sumBack += value * histogram[value];
    final meanBack = sumBack / weightBack;
    final meanFore = (sum - sumBack) / weightFore;
    final delta = meanBack - meanFore;
    final between = weightBack * weightFore * delta * delta;
    if (between > best) {
      best = between;
      threshold = value;
    }
  }
  return threshold;
}
