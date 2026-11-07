import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/splash.dart';
import 'package:stockloc_mobile/theme.dart';

Widget _host(Brightness brightness, {VoidCallback? onDone}) => MaterialApp(
      theme: buildAppTheme(brightness: brightness),
      home: SplashScreen(onDone: onDone),
    );

/// 启动页会先空转几帧等引擎热起来，测试里手动推过去。
Future<void> _warmUp(WidgetTester tester) async {
  for (var i = 0; i < 3; i++) {
    await tester.pump(const Duration(milliseconds: 16));
  }
}

void main() {
  testWidgets('启动页：先看到库位格子，放完才回调 onDone', (tester) async {
    var done = false;
    await tester.pumpWidget(_host(Brightness.light, onDone: () => done = true));

    // 第一帧就是库位格子阵列（不是转圈、也不是白屏）
    expect(find.byType(SlotGridMark), findsOneWidget);

    await _warmUp(tester);
    expect(done, isFalse);

    // 放大过程中还在，且不会提前切页面
    await tester.pump(const Duration(milliseconds: 800));
    expect(find.byType(SlotGridMark), findsOneWidget);
    expect(done, isFalse);

    // 放完才回调，页面由外层切
    await tester.pump(kSplashDuration + const Duration(milliseconds: 100));
    expect(done, isTrue);
    expect(find.byType(SlotGridMark), findsNothing);

    await tester.pumpAndSettle();
  });

  testWidgets('启动页：深色模式用卡片色底，不刺眼', (tester) async {
    await tester.pumpWidget(_host(Brightness.dark));
    expect(find.byType(SlotGridMark), findsOneWidget);

    final box = tester.widget<ColoredBox>(
      find
          .descendant(
            of: find.byType(SplashScreen),
            matching: find.byType(ColoredBox),
          )
          .first,
    );
    expect(box.color, ApplePalette.dark.card);
    expect(ApplePalette.dark.card, isNot(Colors.white));

    await _warmUp(tester);
    await tester.pump(kSplashDuration + const Duration(milliseconds: 100));
    await tester.pumpAndSettle();
  });
}
