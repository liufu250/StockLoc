import 'package:flutter/material.dart';

import 'theme.dart';

/// 启动页：库位格子阵列 → 镜头推进右上角那格 → 化成一整片底色。
///
/// 时间线（总长 [kSplashDuration]）：
/// - 0–25%：logo 静止，先让人看清
/// - 25–83%：镜头朝右上角那格（选中格）推进：格子按矢量放大，
///           锚点滑到屏幕中心，最后整屏都是这一格的内部
/// - 83–100%：格子淡出 → 只剩一片底色
///
/// 缩放交给 painter 里的 canvas 变换，不是 Transform.scale：后者会把整个
/// widget 先光栅化再放大，倍数一大圆角就糊成团（踩过）。
///
/// **第一帧就是完整 logo**（不做淡入）：开机时渲染很忙、前几帧可能被丢掉，
/// 淡入的话第一帧永远是「一片白」，下一帧又直接跳到结尾——看起来就是
/// 「闪一下再放大」。静止段也给足 450ms，即使掉几帧也还看得到 logo。
///
/// 只在冷启动、`AppState.booting` 期间显示；放完回调 [SplashScreen.onDone]。
const Duration kSplashDuration = Duration(milliseconds: 1800);

class SplashScreen extends StatefulWidget {
  const SplashScreen({super.key, this.onDone});

  /// 动画播完（且首帧真的显示过一段）之后回调，由外层决定什么时候切页面。
  final VoidCallback? onDone;

  @override
  State<SplashScreen> createState() => _SplashScreenState();
}

class _SplashScreenState extends State<SplashScreen>
    with SingleTickerProviderStateMixin {
  late final AnimationController _play = AnimationController(
    vsync: this,
    duration: kSplashDuration,
  );

  /// 先让引擎真的画出几帧再起表。
  ///
  /// 冷启动时第一帧往往要等很久才出来；动画从那一刻开始计时，下一帧可能
  /// 已经是 1 秒后了——直接跳到结尾，看起来就是「闪一下再放大」（甚至压根
  /// 没看到 logo）。等画过 [_warmupFrames] 帧，这段时间里显示的都是静止的
  /// logo，保证「先看到 logo」这一步不会丢。
  static const int _warmupFrames = 3;
  int _drawn = 0;

  @override
  void initState() {
    super.initState();
    _waitFrames();
  }

  void _waitFrames() {
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      _drawn++;
      if (_drawn < _warmupFrames) {
        WidgetsBinding.instance.scheduleFrame();
        _waitFrames();
        return;
      }
      _play.forward().whenCompleteOrCancel(() {
        if (mounted) widget.onDone?.call();
      });
    });
  }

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
          return AnimatedBuilder(
            animation: _play,
            builder: (context, _) {
              final t = _play.value;

              // 前 450ms 静止（看清 logo），之后 1s 推镜头，最后 320ms 化进底色。
              final zoomT = Curves.easeInCubic
                  .transform(((t - 0.25) / 0.58).clamp(0.0, 1.0));
              final outT =
                  Curves.easeIn.transform(((t - 0.83) / 0.17).clamp(0.0, 1.0));

              final opacity = (1 - outT).clamp(0.0, 1.0);
              if (t >= 1) return const SizedBox.shrink();

              // 放大到「选中格的内部正好铺满屏幕」为止：再多蓝框会停在屏幕边上
              // 变成两条蓝带，再少就盖不满。
              final zoomMax = slotGridCoverZoom(box.biggest, base);
              final zoom = 1 + (zoomMax - 1) * zoomT;

              // 推进时其它格子先溶掉，蓝框再快一点：它们横穿屏幕时像蓝带。
              final restFade = (1 - zoomT) * (1 - zoomT);
              final frameFade = (1 - zoomT * 2.5).clamp(0.0, 1.0);

              return Center(
                child: SlotGridMark(
                  size: box.biggest,
                  base: base,
                  opacity: opacity,
                  zoom: zoom,
                  focusSlide: zoomT,
                  restFade: restFade,
                  frameFade: frameFade,
                  surface: sheet,
                ),
              );
            },
          );
        },
      ),
    );
  }
}

/// 右上角那格（选中格）在 3×3 格阵里的相对位置。
const Offset slotGridFocus = Offset(0.732, 0.268);

/// 选中格的白色内部边长占格阵边长的比例（格阵 66% / 3 列，扣掉一格蓝框）。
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
    this.restFade = 1,
    this.frameFade = 1,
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

  /// 选中格以外那些格子的不透明度（推进时先淡掉）。
  final double restFade;

  /// 选中格蓝框的不透明度（推进时先淡掉，别在屏幕边上留下蓝带）。
  final double frameFade;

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
          restFade: restFade,
          frameFade: frameFade,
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
    required this.restFade,
    required this.frameFade,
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

  /// 选中格以外那些格子的不透明度。
  final double restFade;

  /// 选中格蓝框的不透明度。
  final double frameFade;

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
    // 推进时其它格子和蓝框先溶掉：放大后它们的边会横穿屏幕，看起来像蓝带。
    final rest = restFade.clamp(0.0, 1.0);
    final frame = frameFade.clamp(0.0, 1.0);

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
                alpha: palette.accent.a * opacity * frame,
              ),
          );
        } else {
          final a = opacity * rest;
          canvas.drawRRect(
            box,
            Paint()
              ..color = (v == 1 ? filled : empty)
                  .withValues(alpha: (v == 1 ? filled : empty).a * a),
          );
          canvas.drawRRect(
            box,
            Paint()
              ..style = PaintingStyle.stroke
              ..strokeWidth = hair
              ..color = (v == 1 ? filledLine : emptyLine)
                  .withValues(alpha: (v == 1 ? filledLine : emptyLine).a * a),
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
      old.focusSlide != focusSlide ||
      old.restFade != restFade ||
      old.frameFade != frameFade;
}
