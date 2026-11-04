import 'package:flutter/cupertino.dart' show CupertinoPageTransitionsBuilder;
import 'package:flutter/material.dart';

import 'theme/apple.dart';

export 'theme/apple.dart';

/// 旧名字保留，值全部指向 iOS 语义色板（浅色）。
///
/// 新代码请用 `ApplePalette.of(context).xxx`，深色模式才跟着变。
class AppColors {
  static const bg = Color(0xFFF2F2F7);
  static const card = Color(0xFFFFFFFF);
  static const line = Color(0x4A3C3C43);
  static const lineSoft = Color(0x1F767680);
  static const text = Color(0xFF000000);
  static const muted = Color(0x993C3C43);
  static const placeholder = Color(0x4D3C3C43);
  static const accent = Color(0xFF007AFF);
  static const accentSoft = Color(0x1F007AFF);
  static const accentLine = Color(0x3D007AFF);
  static const warn = Color(0xFFB25000);
  static const warnBg = Color(0xFFFFF4E5);
  static const danger = Color(0xFFFF3B30);
  static const ok = Color(0xFF34C759);
  static const block = Color(0xFFC7C7CC);

  /// 空格位底色
  static const empty = Color(0xFFF2F2F7);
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
