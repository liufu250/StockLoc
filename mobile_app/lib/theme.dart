import 'package:flutter/cupertino.dart' show CupertinoPageTransitionsBuilder;
import 'package:flutter/material.dart';

import 'theme/apple.dart';

export 'theme/apple.dart';

/// 旧名字保留，值**跟着当前主题**（浅色/深色）。
///
/// 历史页面里散着 200+ 处 `AppColors.xxx`；它们以前是写死的浅色常量，深色模式
/// 下就成了「浅色卡片 + 黑字 / 深色底 + 深灰字」。这里改成 getter：`StockLocApp`
/// 每次构建先 `AppColors.use(当前色板)`，系统深浅色一变整棵树重建，取到的就是新值。
///
/// 新代码仍请用 `ApplePalette.of(context).xxx`（不依赖全局状态，能局部覆盖主题）。
class AppColors {
  static ApplePalette _p = ApplePalette.light;

  /// 由 `StockLocApp.build` 在构建前调用，不要在其他地方改。
  static void use(ApplePalette palette) => _p = palette;

  static ApplePalette get palette => _p;

  static Color get bg => _p.background;
  static Color get card => _p.card;
  static Color get line => _p.separator;
  static Color get lineSoft => _p.fill;
  static Color get text => _p.text;
  static Color get muted => _p.textSecondary;
  static Color get placeholder => _p.textTertiary;
  static Color get accent => _p.accent;
  static Color get accentSoft => _p.accent.withValues(alpha: 0.12);
  static Color get accentLine => _p.accent.withValues(alpha: 0.24);

  /// 浅色下用深一点的橙保证白底对比度；深色下用色板里的亮橙。
  static Color get warn =>
      _p.isDark ? _p.warning : const Color(0xFFB25000);
  static Color get warnBg =>
      _p.isDark ? _p.warning.withValues(alpha: 0.16) : const Color(0xFFFFF4E5);
  static Color get danger => _p.danger;
  static Color get ok => _p.success;
  static Color get block =>
      _p.isDark ? const Color(0xFF3A3A3C) : const Color(0xFFC7C7CC);

  /// 空格位底色
  static Color get empty => _p.isDark ? _p.cardElevated : _p.background;
}

const double kRadius = 10;
const double kRadiusSmall = 8;

ThemeData buildAppTheme({Brightness brightness = Brightness.light}) {
  final p = brightness == Brightness.dark
      ? ApplePalette.dark
      : ApplePalette.light;
  final scheme = ColorScheme.fromSeed(
    brightness: brightness,
    seedColor: p.accent,
    primary: p.accent,
    surface: p.card,
    error: p.danger,
  );
  final base = ThemeData(useMaterial3: true, colorScheme: scheme);
  return base.copyWith(
    scaffoldBackgroundColor: p.background,
    canvasColor: p.background,
    dividerColor: p.separator,
    dividerTheme: DividerThemeData(
      color: p.separator,
      thickness: 0.5,
      space: 0.5,
    ),
    splashFactory: InkSparkle.splashFactory,
    pageTransitionsTheme: const PageTransitionsTheme(
      builders: {
        TargetPlatform.android: CupertinoPageTransitionsBuilder(),
        TargetPlatform.iOS: CupertinoPageTransitionsBuilder(),
        TargetPlatform.windows: CupertinoPageTransitionsBuilder(),
        TargetPlatform.macOS: CupertinoPageTransitionsBuilder(),
        TargetPlatform.linux: CupertinoPageTransitionsBuilder(),
      },
    ),
    textTheme: base.textTheme.apply(
      fontFamily: null,
      bodyColor: p.text,
      displayColor: p.text,
    ).copyWith(
      displayLarge: TextStyle(
        fontSize: AppleText.largeTitle,
        fontWeight: FontWeight.w700,
        color: p.text,
        letterSpacing: 0.37,
      ),
      titleMedium: TextStyle(
        fontSize: AppleText.title,
        fontWeight: FontWeight.w600,
        color: p.text,
      ),
      bodyLarge: TextStyle(fontSize: AppleText.body, color: p.text),
      bodyMedium: TextStyle(fontSize: AppleText.secondary, color: p.text),
      bodySmall: TextStyle(
        fontSize: AppleText.footnote,
        color: p.textSecondary,
      ),
      labelSmall: TextStyle(
        fontSize: AppleText.caption,
        color: p.textSecondary,
      ),
    ),
    inputDecorationTheme: InputDecorationTheme(
      filled: true,
      fillColor: p.isDark ? p.card : Colors.white,
      isDense: true,
      hintStyle: TextStyle(fontSize: AppleText.secondary, color: p.textTertiary),
      prefixIconColor: p.textTertiary,
      contentPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 11),
      border: OutlineInputBorder(
        borderRadius: BorderRadius.circular(10),
        borderSide: BorderSide(color: p.separator, width: 0.5),
      ),
      enabledBorder: OutlineInputBorder(
        borderRadius: BorderRadius.circular(10),
        borderSide: BorderSide(color: p.separator, width: 0.5),
      ),
      focusedBorder: OutlineInputBorder(
        borderRadius: BorderRadius.circular(10),
        borderSide: BorderSide(color: p.accent, width: 1.4),
      ),
    ),
    filledButtonTheme: FilledButtonThemeData(
      style: FilledButton.styleFrom(
        backgroundColor: p.accent,
        foregroundColor: p.onAccent,
        minimumSize: const Size(0, 50),
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
        textStyle: const TextStyle(fontSize: 17, fontWeight: FontWeight.w600),
      ),
    ),
    outlinedButtonTheme: OutlinedButtonThemeData(
      style: OutlinedButton.styleFrom(
        foregroundColor: p.accent,
        backgroundColor: p.fill,
        minimumSize: const Size(0, 50),
        side: BorderSide.none,
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
        textStyle: const TextStyle(fontSize: 17, fontWeight: FontWeight.w600),
      ),
    ),
    textButtonTheme: TextButtonThemeData(
      style: TextButton.styleFrom(
        foregroundColor: p.accent,
        textStyle: const TextStyle(fontSize: 15),
      ),
    ),
    // iOS 确认弹窗：圆角 14、磨砂底
    dialogTheme: DialogThemeData(
      backgroundColor: p.card,
      surfaceTintColor: Colors.transparent,
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14)),
      titleTextStyle: TextStyle(
        fontSize: AppleText.title,
        fontWeight: FontWeight.w600,
        color: p.text,
      ),
      contentTextStyle: TextStyle(fontSize: AppleText.footnote, color: p.text),
    ),
    bottomSheetTheme: BottomSheetThemeData(
      backgroundColor: p.card,
      surfaceTintColor: Colors.transparent,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(16)),
      ),
    ),
    appBarTheme: AppBarTheme(
      backgroundColor: p.background,
      surfaceTintColor: Colors.transparent,
      foregroundColor: p.text,
      elevation: 0,
    ),
    // 手感：列表统一 BouncingScrollPhysics（iOS 回弹）
    listTileTheme: ListTileThemeData(
      iconColor: p.accent,
      textColor: p.text,
      minVerticalPadding: 12,
    ),
    switchTheme: SwitchThemeData(
      thumbColor: WidgetStateProperty.resolveWith(
        (states) => states.contains(WidgetState.selected)
            ? Colors.white
            : Colors.white,
      ),
      trackColor: WidgetStateProperty.resolveWith(
        (states) => states.contains(WidgetState.selected) ? p.success : p.fill,
      ),
    ),
    checkboxTheme: CheckboxThemeData(
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(6)),
      side: BorderSide(color: p.separator, width: 1),
      fillColor: WidgetStateProperty.resolveWith(
        (states) => states.contains(WidgetState.selected) ? p.accent : null,
      ),
    ),
  );
}
