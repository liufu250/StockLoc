/// 打印设置（打印机地址、份数、DPI、偏移、标签尺寸）保存在应用私有目录。
///
/// 不走 shared_preferences：这个工程已经依赖 path_provider，写一个小 JSON 就够，
/// 少一个平台插件。
library;

import 'dart:convert';
import 'dart:io';

import 'package:path_provider/path_provider.dart';

class LabelPrefs {
  LabelPrefs({
    this.address = '',
    this.printerName = '',
    this.dpi = 203,
    this.copies = 1,
    this.offsetX = 0,
    this.offsetY = 0,
    this.widthMm = 20,
    this.heightMm = 15,
    this.profile = 'balanced',
  });

  /// 上次用的打印机（BLE 设备地址 / iOS 的 UUID）。
  String address;
  String printerName;
  int dpi;
  int copies;

  /// 校准偏移（mm）：正数把内容往右下推。
  double offsetX;
  double offsetY;
  double widthMm;
  double heightMm;

  /// 蓝牙写入档位：conservative / balanced / fast。
  String profile;

  Map<String, dynamic> toJson() => {
        'address': address,
        'printer_name': printerName,
        'dpi': dpi,
        'copies': copies,
        'offset_x': offsetX,
        'offset_y': offsetY,
        'width_mm': widthMm,
        'height_mm': heightMm,
        'profile': profile,
      };

  factory LabelPrefs.fromJson(Map<String, dynamic> json) {
    double number(Object? value, double fallback) {
      if (value is num) return value.toDouble();
      return double.tryParse('${value ?? ''}') ?? fallback;
    }

    return LabelPrefs(
      address: (json['address'] ?? '').toString(),
      printerName: (json['printer_name'] ?? '').toString(),
      dpi: json['dpi'] is num ? (json['dpi'] as num).toInt() : 203,
      copies: json['copies'] is num ? (json['copies'] as num).toInt() : 1,
      offsetX: number(json['offset_x'], 0),
      offsetY: number(json['offset_y'], 0),
      widthMm: number(json['width_mm'], 20),
      heightMm: number(json['height_mm'], 15),
      profile: (json['profile'] ?? 'balanced').toString(),
    );
  }

  static File? _cache;

  static Future<File> _file() async {
    final cached = _cache;
    if (cached != null) return cached;
    final dir = await getApplicationSupportDirectory();
    return _cache = File('${dir.path}${Platform.pathSeparator}label_prefs.json');
  }

  /// 读设置；文件不存在或损坏就用默认值（不能让打印页打不开）。
  static Future<LabelPrefs> load() async {
    try {
      final file = await _file();
      if (!await file.exists()) return LabelPrefs();
      final text = await file.readAsString();
      if (text.trim().isEmpty) return LabelPrefs();
      return LabelPrefs.fromJson(jsonDecode(text) as Map<String, dynamic>);
    } catch (_) {
      return LabelPrefs();
    }
  }

  Future<void> save() async {
    try {
      final file = await _file();
      await file.parent.create(recursive: true);
      await file.writeAsString(jsonEncode(toJson()));
    } catch (_) {
      // 存不下不影响本次打印，只是下次要重新选
    }
  }
}
