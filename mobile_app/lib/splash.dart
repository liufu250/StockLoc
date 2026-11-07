import 'package:flutter/material.dart';

import 'theme.dart';

/// 启动页：小 logo（库位格子阵列）→ **推进右上角那格** → 化成一整片底色 → 名字淡入。
///
/// 时间线（总长 [kSplashDuration]）：
/// - 0–24%：logo 淡入，0.92 → 1.0
/// - 24–74%：镜头朝右上角那格（选中格）推进：格子按矢量放大，
///           锚点从原位滑到屏幕中心，最后整屏都是这一格的白色内部
/// - 66–84%：格子淡出 → 只剩一片底色
/// - 78–100%：名字与副标题淡入，上移 6px
///
/// 缩放交给 painter 里的 canvas 变换，不是 Transform.scale：
/// 后者会把整个 widget 先光栅化再放大，倍数一大圆角就糊成团（1.1.14 踩过）。
///
/// 只在冷启动、`AppState.booting` 期间显示。
const Duration kSplashDuration = Duration(milliseconds: 1250);

class SplashScreen extends StatefulWidget {
  const SplashScreen({super.key});

  @override
  State<SplashScreen> createState() => _SplashScreenState();
}

class _SplashScreenState extends State<SplashScreen>
    with SingleTickerProviderStateMixin {
  late final AnimationController _play = AnimationController(
    vsync: this,
    duration: kSplashDuration,
  )..forward();

  @override
  void dispose() {
    _play.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final p = ApplePalette.of(context);
    // 整页底色：浅色 = 白，深色 = 卡片色。logo 没有圆角底板，
    // 所以第一帧就是同一片底，放大/淡出时不会露出接缝。
    final sheet = p.isDark ? p.card : Colors.white;
    return ColoredBox(
      color: sheet,
      child: LayoutBuilder(
        builder: (context, box) {
          const base = 118.0;
          return Stack(
            fit: StackFit.expand,
            children: [
              AnimatedBuilder(
                animation: _play,
                builder: (context, _) {
                  final t = _play.value;

                  final inT =
                      Curves.easeOutCubic.transform((t / 0.24).clamp(0.0, 1.0));
                  final zoomT = Curves.easeInCubic
                      .transform(((t - 0.24) / 0.50).clamp(0.0, 1.0));
                  final outT = Curves.easeIn
                      .transform(((t - 0.66) / 0.18).clamp(0.0, 1.0));

                  final opacity = (inT * (1 - outT)).clamp(0.0, 1.0);
                  if (outT >= 1) return const SizedBox.shrink();

                  // 放大到「选中格的白色内部正好铺满屏幕」为止：再多蓝框就会
                  // 停在屏幕边上变成两条蓝带，再少就盖不满。
                  final zoomMax = slotGridCoverZoom(box.biggest, base);

                  return SlotGridMark(
                    size: box.biggest,
                    base: base,
                    opacity: opacity,
                    zoom: (0.92 + 0.08 * inT) + (zoomMax - 0.92) * zoomT,
                    // 锚点从原位滑到画布中心
                    focusSlide: zoomT,
                    surface: sheet,
                  );
                },
              ),
              Center(
                child: AnimatedBuilder(
                  animation: _play,
                  builder: (context, _) {
                    final t = _play.value;
                    final textT = Curves.easeOutCubic
                        .transform(((t - 0.78) / 0.22).clamp(0.0, 1.0));
                    if (textT <= 0.001) return const SizedBox.shrink();
                    return Opacity(
                      opacity: textT,
                      child: Transform.translate(
                        offset: Offset(0, 6 * (1 - textT)),
                        child: Column(
                          mainAxisSize: MainAxisSize.min,
                          children: [
                            Text(
                              '库位管家',
                              style: TextStyle(
                                fontSize: 26,
                                fontWeight: FontWeight.w700,
                                letterSpacing: 1.2,
                                color: p.text,
                              ),
                            ),
                            const SizedBox(height: 6),
                            Text(
                              '元件库存 · 焊接辅助',
                              style: TextStyle(
                                fontSize: 12.5,
                                letterSpacing: 2.4,
                                color: p.textSecondary,
                              ),
                            ),
                          ],
                        ),
                      ),
                    );
                  },
                ),
              ),
            ],
          );
        },
      ),
    );
  }
}

/// 右上角那格（选中格）在 3×3 格阵里的相对位置。
const Offset slotGridFocus = Offset(0.732, 0.268);

/// 选中格的白色内部边长占格阵边长的比例（格阵 66% / 3 列，扣掉一格蓝框）。
///
/// 格阵边长 = 0.66s，格间距 = 0.055×0.66s，单格 ≈ 0.196s；
/// 蓝框线宽 0.026s（两侧各一半压进格内），剩下能看的白色内部 ≈ 0.144s。
const double slotGridInnerRatio = 0.144;

/// 要让「选中格内部」铺满 [screen]，需要放大多少倍。
///
/// 多给 6% 余量，保证蓝框刚好推出屏幕外，不会在边上留下一条蓝带。
double slotGridCoverZoom(Size screen, double base) =>
    (screen.longestSide / (base * slotGridInnerRatio)) * 1.06;

/// 库位格子阵列：3×3 个库位，有货的浅蓝、空着的白、右上角那格是「选中」蓝框。
///
/// 和「盒子」页的格子是同一套视觉；桌面图标 / Android 12 系统启动图也用这个图形
/// （`android/app/src/main/res/mipmap-*` 由同一份几何生成）。
class SlotGridMark extends StatelessWidget {
  const SlotGridMark({
    super.key,
    this.size = const Size(96, 96),
    this.base = 96,
    this.opacity = 1,
    this.zoom = 1,
    this.focusSlide = 0,
    this.surface,
  });

  /// 画布大小（启动页就是整屏，放大时不会被裁掉）。
  final Size size;

  /// 格阵的原始边长（缩放前）。
  final double base;

  /// 整体不透明度。
  final double opacity;

  /// 以选中格为中心放大：[zoom] = 1 是原样。
  final double zoom;

  /// 选中格从原位滑动到画布中心：0 = 原位，1 = 居中。
  final double focusSlide;

  /// 底板颜色（桌面图标用）。
  final Color? surface;

  @override
  Widget build(BuildContext context) {
    final p = ApplePalette.of(context);
    return SizedBox.fromSize(
      size: size,
      child: CustomPaint(
        painter: _SlotGridPainter(
          palette: p,
          surface: surface ?? (p.isDark ? p.card : Colors.white),
          base: base,
          opacity: opacity,
          zoom: zoom,
          focusSlide: focusSlide,
        ),
      ),
    );
  }
}

class _SlotGridPainter extends CustomPainter {
  _SlotGridPainter({
    required this.palette,
    required this.surface,
    required this.base,
    required this.opacity,
    required this.zoom,
    required this.focusSlide,
  });

  final ApplePalette palette;

  /// 底板颜色（桌面图标用）。
  final Color surface;

  /// 格阵原始边长。
  final double base;

  /// 整体不透明度。
  final double opacity;

  /// 以选中格为中心的放大倍数。
  final double zoom;

  /// 选中格滑向画布中心的进度 0..1。
  final double focusSlide;

  /// 行优先：1 = 有货的库位，0 = 空格位，2 = 选中（蓝框）。
  static const List<int> _layout = [
    1, 0, 2,
    0, 1, 1,
    1, 0, 1,
  ];

  @override
  void paint(Canvas canvas, Size size) {
    if (opacity <= 0.001) return;

    final s = base;
    final dark = palette.isDark;

    final filled = dark ? const Color(0xFF3A3A3C) : const Color(0xFFE7EEF9);
    final filledLine = dark ? const Color(0xFF545457) : const Color(0xFFD3DFF0);
    final empty = dark ? const Color(0xFF242426) : const Color(0xFFFFFFFF);
    final emptyLine = dark ? const Color(0xFF464649) : const Color(0xFFE6ECF4);

    Color fade(Color c) => c.withValues(alpha: c.a * opacity);

    canvas.save();

    // 格阵本来居中画在画布上；放大时以选中格为锚点，并把它滑到画布中心。
    final home = Offset(size.width / 2, size.height / 2);
    final f = Offset(
      home.dx + (slotGridFocus.dx - 0.5) * s,
      home.dy + (slotGridFocus.dy - 0.5) * s,
    );
    final center = Offset.lerp(f, home, focusSlide)!;

    canvas.translate(center.dx, center.dy);
    canvas.scale(zoom);
    canvas.translate(-f.dx, -f.dy);

    final side = s * 0.66;
    final ox = (s - side) / 2;
    final oy = (s - side) / 2;
    final gap = side * 0.055;
    final cell = (side - gap * 2) / 3;
    final radius = Radius.circular(cell * 0.16);
    final hair = s * 0.010;
    // 推进到格子里时，其它格子和蓝框要比格子内部更快溶掉：
    // 它们的边横穿屏幕时会看起来像一条蓝带，所以按三次方衰减。
    final rest = (1 - focusSlide).clamp(0.0, 1.0);
    final restFade = rest * rest * rest;
    final frameFade = (1 - focusSlide * 3).clamp(0.0, 1.0);

    for (var r = 0; r < 3; r++) {
      for (var c = 0; c < 3; c++) {
        final v = _layout[r * 3 + c];
        final box = RRect.fromRectAndRadius(
          Rect.fromLTWH(
            home.dx - s / 2 + ox + c * (cell + gap),
            home.dy - s / 2 + oy + r * (cell + gap),
            cell,
            cell,
          ),
          radius,
        );
        if (v == 2) {
          // 选中格：内部直接刷成底色，放大后就是「这格成了整屏」。
          canvas.drawRRect(box, Paint()..color = fade(surface));
          canvas.drawRRect(
            box,
            Paint()
              ..style = PaintingStyle.stroke
              ..strokeWidth = s * 0.026
              ..color = palette.accent.withValues(
                alpha: palette.accent.a * opacity * frameFade,
              ),
          );
        } else {
          final a = opacity * restFade;
          canvas.drawRRect(
            box,
            Paint()
              ..color = (v == 1 ? filled : empty).withValues(
                alpha: (v == 1 ? filled : empty).a * a,
              ),
          );
          canvas.drawRRect(
            box,
            Paint()
              ..style = PaintingStyle.stroke
              ..strokeWidth = hair
              ..color = (v == 1 ? filledLine : emptyLine).withValues(
                alpha: (v == 1 ? filledLine : emptyLine).a * a,
              ),
          );
        }
      }
    }

    canvas.restore();
  }

  @override
  bool shouldRepaint(covariant _SlotGridPainter old) =>
      old.palette.isDark != palette.isDark ||
      old.palette.accent != palette.accent ||
      old.surface != surface ||
      old.base != base ||
      old.opacity != opacity ||
      old.zoom != zoom ||
      old.focusSlide != focusSlide;
}
