import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/label/content.dart';
import 'package:stockloc_mobile/pages/label_print_page.dart';
import 'package:stockloc_mobile/theme.dart';

/// 打印页的冒烟测试：能打开、能排版预览、没选打印机时给中文提示。
///
/// 打印机相关操作（扫描/连接）不在测试里跑——那些要真蓝牙。
void main() {
  testWidgets('打印页：预览出图、没选打印机时给提示', (tester) async {
    tester.view.physicalSize = const Size(1080, 1920);
    tester.view.devicePixelRatio = 3;
    addTearDown(tester.view.reset);

    await tester.pumpWidget(
      MaterialApp(
        theme: buildAppTheme(),
        home: const LabelPrintPage(
          content: LabelContent(
            pn: '10K-0603',
            name: '贴片电阻',
            spec: '0603',
            voltage: '50V',
            lcsc: 'C25804',
            cellLabel: '13',
          ),
        ),
      ),
    );

    // 排版要用真实的图片光栅化，交给 runAsync
    for (var i = 0; i < 40; i++) {
      await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 20)));
      await tester.pump();
      if (find.text('160 × 120 点 · 203 dpi').evaluate().isNotEmpty) break;
    }
    expect(find.text('160 × 120 点 · 203 dpi'), findsOneWidget);
    expect(find.text('还没选打印机'), findsOneWidget);

    await tester.tap(find.text('打印 1 张'));
    await tester.pump();
    expect(find.textContaining('还没选打印机'), findsWidgets);
    expect(tester.takeException(), isNull);
  });
}
