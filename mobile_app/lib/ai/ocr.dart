import 'dart:io';
import 'dart:typed_data';

import 'package:google_mlkit_text_recognition/google_mlkit_text_recognition.dart';
import 'package:path_provider/path_provider.dart';

/// 离线 OCR：对一格的裁剪图做文字识别，不联网。
///
/// 只在用户点「离线识别」时调用（ML Kit 初始化 + 识别都费电）。
abstract class CellOcr {
  Future<String> read(Uint8List pngBytes);
  Future<void> close();
}

/// Google ML Kit 文字识别（中文脚本，`TextRecognitionScript.chinese` 同时能认
/// 拉丁字母与数字，正好覆盖元件标签上的 `10K` / `100nF` / `SY8301`）。
class MlkitCellOcr implements CellOcr {
  TextRecognizer? _recognizer;

  TextRecognizer get _engine =>
      _recognizer ??= TextRecognizer(script: TextRecognitionScript.chinese);

  @override
  Future<String> read(Uint8List pngBytes) async {
    final dir = await getTemporaryDirectory();
    final file = File(
      '${dir.path}/ai_ocr_${DateTime.now().microsecondsSinceEpoch}.png',
    );
    await file.writeAsBytes(pngBytes, flush: true);
    try {
      final input = InputImage.fromFilePath(file.path);
      final result = await _engine.processImage(input);
      final lines = result.blocks
          .expand((block) => block.lines)
          .map((line) => line.text.trim())
          .where((text) => text.isNotEmpty);
      return lines.join('\n');
    } finally {
      try {
        await file.delete();
      } on FileSystemException {
        // 临时文件删不掉不影响识别结果
      }
    }
  }

  @override
  Future<void> close() async {
    await _recognizer?.close();
    _recognizer = null;
  }
}
