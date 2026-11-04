import 'package:flutter/material.dart';

/// iOS（HIG）语义色板：全 App 只有这一处定义颜色。
///
/// 浅色/深色两套语义值，页面里只引用 `AppleColors.of(context).xxx`（或
/// `AppColors`——它现在就是指向这里的别名），不要再散落 Color(0x...)。
class ApplePalette {
  const ApplePalette({
    required this.brightness,
    required this.background,
    required this.card,
    required this.cardElevated,
    required this.separator,
    required this.fill,
    required this.text,
    required this.textSecondary,
    required this.textTertiary,
    required this.accent,
    required this.success,
    required this.warning,
    required this.danger,
    required this.onAccent,
  });

  final Brightness brightness;

  /// 分组表背景 / 卡片 / 浮起卡片
  final Color background;
  final Color card;
  final Color cardElevated;

  /// 0.5 逻辑像素发丝线
  final Color separator;

  /// `rgba(118,118,128,0.12)`：分段控件底槽、未选中 chip
  final Color fill;

  final Color text;
  final Color textSecondary;
  final Color textTertiary;

  final Color accent;
  final Color success;
  final Color warning;
  final Color danger;
  final Color onAccent;

  bool get isDark => brightness == Brightness.dark;

  /// 0.5 / devicePixelRatio —— 真正的「一个物理像素」发丝线
  static double hairline(BuildContext context) =>
      0.5 / MediaQuery.devicePixelRatioOf(context);

  static const ApplePalette light = ApplePalette(
    brightness: Brightness.light,
    background: Color(0xFFF2F2F7),
    card: Color(0xFFFFFFFF),
    cardElevated: Color(0xFFFFFFFF),
    separator: Color(0x4A3C3C43), // rgba(60,60,67,0.29)
    fill: Color(0x1F767680), // rgba(118,118,128,0.12)
    text: Color(0xFF000000),
    textSecondary: Color(0x993C3C43), // rgba(60,60,67,0.6)
    textTertiary: Color(0x4D3C3C43), // rgba(60,60,67,0.3)
    accent: Color(0xFF007AFF),
    success: Color(0xFF34C759),
    warning: Color(0xFFFF9500),
    danger: Color(0xFFFF3B30),
    onAccent: Color(0xFFFFFFFF),
  );

  static const ApplePalette dark = ApplePalette(
    brightness: Brightness.dark,
    background: Color(0xFF000000),
    card: Color(0xFF1C1C1E),
    cardElevated: Color(0xFF2C2C2E),
    separator: Color(0x99545458),
    fill: Color(0x2E767680),
    text: Color(0xFFFFFFFF),
    textSecondary: Color(0x99EBEBF5),
    textTertiary: Color(0x4DEBEBF5),
    accent: Color(0xFF0A84FF),
    success: Color(0xFF30D158),
    warning: Color(0xFFFF9F0A),
    danger: Color(0xFFFF453A),
    onAccent: Color(0xFFFFFFFF),
  );

  static ApplePalette of(BuildContext context) =>
      Theme.of(context).brightness == Brightness.dark ? dark : light;
}

/// iOS 字号（pt）：大标题/页标题/正文/次要/脚注/说明/分组小标题。
class AppleText {
  const AppleText._();

  static const double largeTitle = 34;
  static const double title = 17;
  static const double body = 17;
  static const double secondary = 15;
  static const double footnote = 13;
  static const double caption = 12;
  static const double sectionHeader = 13;

  /// 数值右对齐用等宽数字
  static const List<FontFeature> tabular = [FontFeature.tabularFigures()];
}

/// 画一条 0.5 物理像素的分隔线（左缩进由调用方给）。
class AppleHairline extends StatelessWidget {
  const AppleHairline({super.key, this.indent = 0});

  final double indent;

  @override
  Widget build(BuildContext context) {
    return Container(
      height: ApplePalette.hairline(context),
      margin: EdgeInsets.only(left: indent),
      color: ApplePalette.of(context).separator,
    );
  }
}
