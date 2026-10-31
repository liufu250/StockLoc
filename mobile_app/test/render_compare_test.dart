/// 和桌面端 `render_mono` 的同字体对比样本。
///
/// 桌面端用 Microsoft YaHei UI / SimHei；测试引擎里默认字体是 FlutterTest（所有字形都是方块），
/// 所以这里手动加载系统里的 SimHei，让两边用同一套字形，
/// 剩下的差异才真正来自排版/抗锯齿实现。`tool/lzo_check.py --render-compare` 会读它。
library;

import 'dart:convert';
import 'dart:io';

import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/label/content.dart';
import 'package:stockloc_mobile/label/layout.dart';

/// 和 Python 侧 `Slot(row=1, col=2, cols=10)` 算出来的格位号一致。
const LabelContent compareContent = LabelContent(
  pn: '10K-0603',
  name: '贴片电阻',
  spec: '0603',
  voltage: '50V',
  lcsc: 'C25804',
  cellLabel: '13',
);

void main() {
  testWidgets('同字体渲染样本（SimHei）', (tester) async {
    final font = File(r'C:\Windows\Fonts\simhei.ttf');
    if (!font.existsSync()) {
      // 没有这个字体就不产出样本，Python 那边会提示
      return;
    }
    final bytes = font.readAsBytesSync();
    final loader = FontLoader('LabelCheck')
      ..addFont(Future<ByteData>.value(ByteData.sublistView(bytes)));
    await tester.runAsync(loader.load);

    final raster = (await tester.runAsync(
      () => renderLabel(compareContent, const LabelOptions(fontFamily: 'LabelCheck')),
    ))!;

    final dir = Directory('build/render_compare')..createSync(recursive: true);
    File('${dir.path}/dart.raster').writeAsBytesSync(raster.bits);
    File('${dir.path}/dart.meta.json').writeAsStringSync(jsonEncode({
      'width_bytes': raster.widthBytes,
      'height': raster.height,
      'font': 'SimHei',
      'dpi': 203,
    }));
    expect(raster.inkPixels, greaterThan(200));
  });
}
