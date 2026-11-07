/// 拍照/相册选图：统一压到长边 1600、JPEG 85（image_picker 原生缩放）。
///
/// 视觉模型的 token 和上传时间都和边长成正比；桌面端也是先压到 1280~1440。
library;

import 'dart:typed_data';

import 'package:image_picker/image_picker.dart';

Future<Uint8List?> pickPhoto({bool gallery = false}) async {
  final picker = ImagePicker();
  final file = await picker.pickImage(
    source: gallery ? ImageSource.gallery : ImageSource.camera,
    maxWidth: 1600,
    maxHeight: 1600,
    imageQuality: 85,
  );
  if (file == null) return null;
  return file.readAsBytes();
}
