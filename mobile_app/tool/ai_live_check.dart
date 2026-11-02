// 手动跑一次真实模型（不进 `flutter test` 的默认集合）：
//
//   $env:AI_LIVE_BASE_URL='https://.../v1'
//   $env:AI_LIVE_MODEL='...'
//   $env:AI_LIVE_KEY='...'
//   $env:AI_LIVE_IMAGE='D:\...\box.jpg'
//   $env:AI_LIVE_ROWS='7'; $env:AI_LIVE_COLS='4'
//   flutter test tool/ai_live_check.dart
//
// 输出只打格位识别结果，不打印 Key / 地址。
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/ai/client.dart';
import 'package:stockloc_mobile/ai/image_tools.dart';
import 'package:stockloc_mobile/ai/settings.dart';

void main() {
  final env = Platform.environment;
  final baseUrl = env['AI_LIVE_BASE_URL'] ?? '';
  final model = env['AI_LIVE_MODEL'] ?? '';
  final apiKey = env['AI_LIVE_KEY'] ?? '';
  final imagePath = env['AI_LIVE_IMAGE'] ?? '';
  final rows = int.tryParse(env['AI_LIVE_ROWS'] ?? '') ?? 0;
  final cols = int.tryParse(env['AI_LIVE_COLS'] ?? '') ?? 0;

  test('真实调用一次整图识图', () async {
    if (baseUrl.isEmpty ||
        model.isEmpty ||
        imagePath.isEmpty ||
        rows < 1 ||
        cols < 1) {
      stdout.writeln('缺少 AI_LIVE_* 环境变量，跳过。');
      return;
    }
    final raw = File(imagePath).readAsBytesSync();
    final prepared = compressImageBytes(raw);
    stdout.writeln(
      '图片：${prepared.width}x${prepared.height}，'
      '${(prepared.size / 1024).toStringAsFixed(0)} KB',
    );

    final client = AiClient(
      settings: AiSettings(baseUrl: baseUrl, model: model, apiKey: apiKey),
    );
    final analysis = await client.analyzePhoto(
      imageBytes: prepared.bytes,
      rows: rows,
      cols: cols,
      onStage: (message) => stdout.writeln('阶段：$message'),
    );

    stdout.writeln('--- 识别结果（${analysis.count}/${rows * cols} 格）---');
    for (final cell in analysis.sorted) {
      stdout.writeln(
        '${cell.row + 1}-${cell.col + 1}\t${cell.pn}\t${cell.raw}'
        '\t${cell.name}\t${cell.confidence}',
      );
    }
    stdout.writeln('confidence=${analysis.confidence}');
    expect(analysis.count, greaterThan(0));
  }, timeout: const Timeout(Duration(minutes: 5)));
}
