// 「拍照 → 数一数 → 手动加减 → 填入数量」整条链路：用假相机喂一张合成照片，
// 不碰真相机，也不联网。
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:image/image.dart' as img;
import 'package:image_picker_platform_interface/image_picker_platform_interface.dart';
import 'package:stockloc_mobile/pages/component_count_page.dart';
import 'package:stockloc_mobile/theme.dart';

/// 假相机：`ImagePicker.pickImage` 最终落在这个方法上。
class _FakeCamera extends ImagePickerPlatform {
  _FakeCamera(this.file);

  final XFile file;

  @override
  Future<XFile?> getImageFromSource({
    required ImageSource source,
    ImagePickerOptions options = const ImagePickerOptions(),
  }) async =>
      file;
}

/// 白纸 + 黑件，摆 [parts] 颗，互不接触。
Uint8List _photo({int parts = 8}) {
  const width = 320;
  const height = 240;
  final image = img.Image(width: width, height: height);
  img.fill(image, color: img.ColorRgb8(245, 245, 240));
  const columns = 4;
  final rows = (parts / columns).ceil();
  for (var i = 0; i < parts; i++) {
    final x = (i % columns) * (width / columns) + width / columns / 2;
    final y = (i ~/ columns) * (height / rows) + height / rows / 2;
    img.fillRect(
      image,
      x1: (x - 10).round(),
      y1: (y - 6).round(),
      x2: (x + 10).round(),
      y2: (y + 6).round(),
      color: img.ColorRgb8(40, 40, 44),
      radius: 2,
    );
  }
  return img.encodePng(image);
}

/// 数个数跑在后台 isolate：真等一会儿再 pump，别用 pumpAndSettle 猜。
Future<void> _settle(WidgetTester tester, {int rounds = 40}) async {
  for (var i = 0; i < rounds; i++) {
    await tester.runAsync(
      () => Future<void>.delayed(const Duration(milliseconds: 25)),
    );
    await tester.pump();
  }
}

void main() {
  testWidgets('拍照 → 数一数 → 手动 +1 → 填入数量，返回值带回调用方', (tester) async {
    final dir = Directory.systemTemp.createTempSync('count_flow');
    addTearDown(() => dir.deleteSync(recursive: true));
    final shot = File('${dir.path}/shot.png')
      ..writeAsBytesSync(_photo(parts: 8));

    final original = ImagePickerPlatform.instance;
    ImagePickerPlatform.instance = _FakeCamera(XFile(shot.path));
    addTearDown(() => ImagePickerPlatform.instance = original);

    int? filled;
    await tester.pumpWidget(
      MaterialApp(
        theme: buildAppTheme(),
        home: Builder(
          builder: (context) => Scaffold(
            body: Center(
              child: TextButton(
                onPressed: () async {
                  filled = await Navigator.of(context).push<int>(
                    MaterialPageRoute<int>(
                      builder: (_) => const ComponentCountPage(pn: '10K'),
                    ),
                  );
                },
                child: const Text('打开'),
              ),
            ),
          ),
        ),
      ),
    );

    await tester.tap(find.text('打开'));
    await tester.pumpAndSettle();
    expect(find.text('数个数 · 10K'), findsOneWidget);

    // 拍一张（假相机）
    await tester.tap(find.text('拍照'));
    await _settle(tester, rounds: 4);
    expect(find.text('数一数'), findsOneWidget);

    // 数一数
    await tester.tap(find.text('数一数'));
    await _settle(tester);
    // 结果卡在照片下面，先滚下去
    await tester.drag(find.byType(ListView), const Offset(0, -420));
    await tester.pump();
    expect(find.text('8'), findsOneWidget);
    expect(find.textContaining('自动 8 个'), findsOneWidget);
    expect(find.text('填入数量 · 8'), findsOneWidget);

    // 手动多算一个
    await tester.tap(find.byTooltip('多一个'));
    await tester.pump();
    expect(find.text('9'), findsOneWidget);
    expect(find.textContaining('手动 +1'), findsOneWidget);

    // 填入数量 → 页面把数字带回调用方
    await tester.tap(find.text('填入数量 · 9'));
    await tester.pumpAndSettle();
    expect(filled, 9);
    expect(find.text('打开'), findsOneWidget);
  });
}
