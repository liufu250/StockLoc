import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/splash.dart';
import 'package:stockloc_mobile/theme.dart';

Widget _host(Brightness brightness) => MaterialApp(
      theme: buildAppTheme(brightness: brightness),
      home: const SplashScreen(),
    );

void main() {
  testWidgets('启动页：先格子阵列，后名字淡入', (tester) async {
    await tester.pumpWidget(_host(Brightness.light));

    // 第一帧就有 logo，而且是库位格子（不是转圈/白屏）
    expect(find.byType(SlotGridMark), findsOneWidget);
    expect(find.text('库位管家'), findsNothing);

    // 放大阶段：logo 还在，名字还没出
    await tester.pump(const Duration(milliseconds: 600));
    expect(find.byType(SlotGridMark), findsOneWidget);
    expect(find.text('库位管家'), findsNothing);

    // 放大交给底色之后名字淡入
    await tester.pump(const Duration(milliseconds: 700));
    expect(find.byType(SlotGridMark), findsNothing);
    expect(find.text('库位管家'), findsOneWidget);
    expect(find.text('元件库存 · 焊接辅助'), findsOneWidget);

    await tester.pumpAndSettle();
  });

  testWidgets('启动页：深色模式用深色底，不报错', (tester) async {
    await tester.pumpWidget(_host(Brightness.dark));
    expect(find.byType(SlotGridMark), findsOneWidget);
    await tester.pump(const Duration(milliseconds: 1500));

    final box = tester.widget<ColoredBox>(
      find.descendant(
        of: find.byType(SplashScreen),
        matching: find.byType(ColoredBox),
      ).first,
    );
    // 深色下放大铺满的是卡片色（不是纯白，否则刺眼）
    expect(box.color, ApplePalette.dark.card);
    expect(ApplePalette.dark.card, isNot(Colors.white));

    await tester.pumpAndSettle();
  });
}
