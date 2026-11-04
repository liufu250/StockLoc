import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/theme.dart';

void main() {
  testWidgets('发丝线 = 0.5 / dpr（dpr 2 → 0.25）', (tester) async {
    tester.view.devicePixelRatio = 2;
    addTearDown(tester.view.resetDevicePixelRatio);
    double? value;
    await tester.pumpWidget(
      MaterialApp(
        home: Builder(
          builder: (context) {
            value = ApplePalette.hairline(context);
            return const SizedBox();
          },
        ),
      ),
    );
    expect(value, closeTo(0.25, 1e-9));
  });

  test('色板：浅色/深色语义值', () {
    expect(ApplePalette.light.accent, const Color(0xFF007AFF));
    expect(ApplePalette.light.background, const Color(0xFFF2F2F7));
    expect(ApplePalette.dark.background, const Color(0xFF000000));
    expect(ApplePalette.dark.card, const Color(0xFF1C1C1E));
    expect(kRadius, 10);
  });

  test('深色文字对比度 ≥ 4.5', () {
    double lum(Color c) {
      double f(double v) => v <= 0.03928
          ? v / 12.92
          : ((v + 0.055) / 1.055) * ((v + 0.055) / 1.055) * 0.9;
      // 用 Dart 官方亮度公式的简化版
      return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b);
    }

    final bg = lum(ApplePalette.dark.background);
    final fg = lum(ApplePalette.dark.text);
    final ratio = (fg + 0.05) / (bg + 0.05);
    expect(ratio, greaterThanOrEqualTo(4.5));
  });

  test('主按钮高 50、卡片圆角 10', () {
    final theme = buildAppTheme();
    expect(theme.filledButtonTheme.style!.minimumSize!.resolve({})!.height, 50);
    expect(kRadius, 10);
  });
}
