/// 扫描附近的 BLE 打印机，并把 BLE 异常翻译成中文提示。
library;

import 'dart:async';

import 'package:flutter_blue_plus/flutter_blue_plus.dart';

/// 扫描到的一台设备。
class PrinterCandidate {
  const PrinterCandidate({required this.id, required this.name, required this.rssi});

  /// 系统里的设备地址（Android 是 MAC，iOS 是 UUID）。
  final String id;
  final String name;
  final int rssi;
}

/// 附近有名字的 BLE 设备，按信号强度排序（和桌面端 `scan_ble` 一样）。
Future<List<PrinterCandidate>> scanPrinters({
  Duration timeout = const Duration(seconds: 6),
}) async {
  await _ensureAdapterOn();
  final found = <String, PrinterCandidate>{};
  final subscription = FlutterBluePlus.scanResults.listen((results) {
    for (final result in results) {
      final name = result.device.platformName.isNotEmpty
          ? result.device.platformName
          : result.advertisementData.advName;
      if (name.isEmpty) continue;
      final id = result.device.remoteId.str;
      found[id] = PrinterCandidate(id: id, name: name, rssi: result.rssi);
    }
  });
  try {
    await FlutterBluePlus.startScan(timeout: timeout);
    await Future<void>.delayed(timeout);
  } finally {
    await subscription.cancel();
    try {
      await FlutterBluePlus.stopScan();
    } catch (_) {
      // 扫描已经自己结束了
    }
  }
  final list = found.values.toList()..sort((a, b) => b.rssi.compareTo(a.rssi));
  return list;
}

Future<void> _ensureAdapterOn() async {
  if (!await FlutterBluePlus.isSupported) {
    throw StateError('这台设备不支持蓝牙 BLE。');
  }
  try {
    final state = await FlutterBluePlus.adapterState
        .where((value) => value != BluetoothAdapterState.unknown)
        .first
        .timeout(const Duration(seconds: 3));
    if (state != BluetoothAdapterState.on) {
      throw StateError('蓝牙没打开，请先在系统设置里打开蓝牙。');
    }
  } on TimeoutException {
    // 拿不到状态就继续试扫描，真不行 startScan 会报错
  }
}

/// 把 BLE 异常翻成人话；认不出的原样返回。
String friendlyBleError(Object error) {
  if (error is StateError) return error.message.toString();
  if (error is TimeoutException) return '蓝牙操作超时（打印机没回应，检查电源和距离）。';
  final text = error.toString();
  final lower = text.toLowerCase();
  if (lower.contains('permission') || lower.contains('denied')) {
    return '缺少蓝牙权限：请在系统设置里允许本应用的「附近的设备 / 蓝牙」权限后重试。';
  }
  if (lower.contains('off') && lower.contains('adapter')) {
    return '蓝牙没打开，请先在系统设置里打开蓝牙。';
  }
  if (lower.contains('timeout')) {
    return '连接超时（打印机没反应，检查电源、距离，或手机上的「汉码」是不是还连着）。';
  }
  if (lower.contains('not found') || lower.contains('device with address')) {
    return '找不到打印机（没开机、不在广播范围，或被别的手机连着）。';
  }
  return text;
}
